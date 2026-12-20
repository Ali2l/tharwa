"""Interactive Brokers broker implementation using ibapi.

Implements the Broker protocol by wrapping IBKR's synchronous EClient/EWrapper
in a background thread and bridging to asyncio via Events and Queues.

Requires ibapi (pip install ibapi) and TWS or IB Gateway running locally.

Port conventions:
  7496 - TWS live trading
  7497 - TWS paper trading
  4001 - IB Gateway live
  4002 - IB Gateway paper (default)
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator

from mrmrktkt.data.base import Quote
from mrmrktkt.execution.base import (
    AccountInfo,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
    PositionInfo,
)
from mrmrktkt.strategy.signals import Action, Instrument

logger = logging.getLogger(__name__)

# Default timeout for any IBKR request (seconds)
_DEFAULT_TIMEOUT = 10.0

# Timeout after first partial fill before treating as complete (seconds)
_PARTIAL_FILL_TIMEOUT = 60.0

# ibapi tick types relevant for streaming quotes
_TICK_BID = 1
_TICK_ASK = 2
_TICK_LAST = 4
_TICK_VOLUME = 8
_TICK_BID_SIZE = 0
_TICK_ASK_SIZE = 3


def _ibapi_available() -> bool:
    """Return True if ibapi is installed."""
    try:
        import ibapi  # noqa: F401
        return True
    except ImportError:
        return False


def _map_order_type(order_type: OrderType) -> str:
    """Map internal OrderType to ibapi order type string."""
    mapping = {
        OrderType.MARKET: "MKT",
        OrderType.LIMIT: "LMT",
        OrderType.STOP: "STP",
        OrderType.STOP_LIMIT: "STP LMT",
    }
    return mapping[order_type]


def _map_action(action: Action) -> str:
    """Map internal Action to ibapi BUY/SELL string."""
    return "BUY" if action == Action.BUY else "SELL"


def _map_status(ib_status: str) -> OrderStatus:
    """Map IBKR order status string to internal OrderStatus."""
    status_map: dict[str, OrderStatus] = {
        "PendingSubmit": OrderStatus.PENDING,
        "PendingCancel": OrderStatus.PENDING,
        "PreSubmitted": OrderStatus.SUBMITTED,
        "Submitted": OrderStatus.SUBMITTED,
        "Filled": OrderStatus.FILLED,
        "PartiallyFilled": OrderStatus.PARTIALLY_FILLED,
        "Cancelled": OrderStatus.CANCELLED,
        "Inactive": OrderStatus.CANCELLED,
        "ApiCancelled": OrderStatus.CANCELLED,
    }
    return status_map.get(ib_status, OrderStatus.REJECTED)


def _build_contract(symbol: str, instrument: Instrument) -> Any:
    """Build an ibapi Contract object for the given symbol and instrument."""
    from ibapi.contract import Contract

    contract = Contract()
    contract.symbol = symbol
    contract.exchange = "SMART"
    contract.currency = "USD"

    if instrument == Instrument.STOCK:
        contract.secType = "STK"
    elif instrument in (Instrument.CALL, Instrument.PUT):
        # Options require additional fields (expiry, strike, right)
        # filled in by callers that have the full context
        contract.secType = "OPT"
    else:
        # Default to stock for spreads/other; caller should override
        contract.secType = "STK"

    return contract


@dataclass
class _PendingRequest:
    """Tracks state for an in-flight IBKR request."""
    event: asyncio.Event
    result: Any = None
    error: str | None = None


@dataclass
class _OrderState:
    """Tracks state of a live IBKR order."""
    ibkr_id: int
    status: OrderStatus = OrderStatus.PENDING
    filled_quantity: float = 0
    filled_price: float = 0.0
    message: str = ""


@dataclass
class _QuoteState:
    """Accumulated quote data for a symbol being streamed."""
    symbol: str
    bid: float = 0.0
    ask: float = 0.0
    last: float = 0.0
    volume: int = 0


class IBKRWrapper:
    """EWrapper implementation that captures IBKR callbacks.

    All callbacks are called from the ibapi reader thread.  We use
    ``loop.call_soon_threadsafe`` to set asyncio Events and push data
    into asyncio Queues from the ibapi thread safely.
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        broker_ref: IBKRBroker | None = None,
    ) -> None:
        self._loop = loop
        self._broker_ref = broker_ref

        # nextValidId
        self._next_order_id: int = 0
        self._connected_event: asyncio.Event = asyncio.Event()

        # accountSummary accumulation
        self._account_fields: dict[str, str] = {}
        self._account_event: asyncio.Event | None = None
        self._account_id: str = ""

        # positions accumulation
        self._positions_buffer: list[PositionInfo] = []
        self._positions_event: asyncio.Event | None = None

        # order status tracking: ibkr_order_id -> _OrderState
        self._order_states: dict[int, _OrderState] = {}
        self._order_events: dict[int, asyncio.Event] = {}

        # Partial fill accumulation: order_id -> expected total quantity
        self._expected_quantities: dict[int, int] = {}
        # Track partial-fill timeout handles: order_id -> TimerHandle
        self._partial_fill_timers: dict[int, asyncio.TimerHandle] = {}

        # market data: req_id -> _QuoteState
        self._quote_states: dict[int, _QuoteState] = {}
        self._quote_queues: dict[int, asyncio.Queue[Quote]] = {}

        # req_id -> symbol (for market data)
        self._reqid_to_symbol: dict[int, str] = {}

        # error accumulation
        self._error_log: list[str] = []

    # ------------------------------------------------------------------ #
    # EWrapper callbacks (called from ibapi reader thread)
    # ------------------------------------------------------------------ #

    def connectAck(self) -> None:  # noqa: N802
        logger.debug("IBKR connectAck received")

    def nextValidId(self, orderId: int) -> None:  # noqa: N802
        """Called once on successful connection with the next usable order ID."""
        self._next_order_id = orderId
        logger.info("IBKR connected. Next valid order ID: %d", orderId)
        self._loop.call_soon_threadsafe(self._connected_event.set)

    def error(  # noqa: N802
        self,
        reqId: int,
        errorCode: int,
        errorString: str,
        advancedOrderRejectJson: str = "",
    ) -> None:
        """Called on errors and informational messages."""
        # Codes 2100-2199 are informational/warnings, not real errors
        if 2100 <= errorCode <= 2199:
            logger.debug("IBKR info [%d]: %s", errorCode, errorString)
            return
        # Code 502 = cannot connect
        if errorCode == 502:
            logger.error("IBKR cannot connect: %s", errorString)
            return

        msg = f"IBKR error reqId={reqId} code={errorCode}: {errorString}"
        logger.warning(msg)
        self._error_log.append(msg)

        # Signal order failure
        if reqId in self._order_events:
            state = self._order_states.get(reqId)
            if state:
                state.status = OrderStatus.REJECTED
                state.message = errorString
            self._loop.call_soon_threadsafe(
                self._order_events[reqId].set
            )

    def accountSummary(  # noqa: N802
        self,
        reqId: int,
        account: str,
        tag: str,
        value: str,
        currency: str,
    ) -> None:
        """Called for each account summary field."""
        self._account_id = account
        self._account_fields[tag] = value

    def accountSummaryEnd(self, reqId: int) -> None:  # noqa: N802
        """Called when all account summary data has been delivered."""
        if self._account_event:
            self._loop.call_soon_threadsafe(self._account_event.set)

    def position(  # noqa: N802
        self,
        account: str,
        contract: Any,
        pos: float,
        avgCost: float,  # noqa: N803
    ) -> None:
        """Called for each position in the account."""
        instrument = Instrument.STOCK
        if hasattr(contract, "secType"):
            if contract.secType == "OPT":
                # Determine call or put from contract.right
                right = getattr(contract, "right", "C")
                instrument = Instrument.CALL if right == "C" else Instrument.PUT

        quantity = int(pos)
        market_value = quantity * avgCost  # approximation; no live price here
        self._positions_buffer.append(
            PositionInfo(
                symbol=contract.symbol,
                instrument=instrument,
                quantity=quantity,
                avg_cost=avgCost,
                market_value=market_value,
                unrealized_pnl=0.0,
            )
        )

    def positionEnd(self) -> None:  # noqa: N802
        """Called after all positions have been delivered."""
        if self._positions_event:
            self._loop.call_soon_threadsafe(self._positions_event.set)

    def orderStatus(  # noqa: N802
        self,
        orderId: int,  # noqa: N803
        status: str,
        filled: float,
        remaining: float,
        avgFillPrice: float,  # noqa: N803
        permId: int,
        parentId: int,
        lastFillPrice: float,  # noqa: N803
        clientId: int,
        whyHeld: str,  # noqa: N803
        mktCapPrice: float,  # noqa: N803
    ) -> None:
        """Called when order status changes."""
        state = self._order_states.get(orderId)
        if state is None:
            state = _OrderState(ibkr_id=orderId)
            self._order_states[orderId] = state

        state.status = _map_status(status)
        state.filled_quantity = int(filled)
        state.filled_price = avgFillPrice if avgFillPrice > 0 else lastFillPrice

        logger.debug(
            "Order %d status: %s filled=%.0f @ %.4f",
            orderId, status, filled, state.filled_price,
        )

        # Signal when order reaches a terminal or submitted state.
        # PARTIALLY_FILLED is NOT terminal — we accumulate partials and
        # only fire the event when the full quantity is filled, or when a
        # timeout expires after the first partial fill.
        terminal = {
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED,
            OrderStatus.SUBMITTED,
        }

        if orderId in self._order_events:
            if state.status in terminal:
                # Cancel any pending partial-fill timeout
                timer = self._partial_fill_timers.pop(orderId, None)
                if timer is not None:
                    timer.cancel()
                self._loop.call_soon_threadsafe(
                    self._order_events[orderId].set
                )
            elif state.status == OrderStatus.PARTIALLY_FILLED:
                # Check if accumulated fill meets expected quantity
                expected = self._expected_quantities.get(orderId, 0)
                if expected > 0 and state.filled_quantity >= expected:
                    # Full quantity filled via partials — treat as complete
                    state.status = OrderStatus.FILLED
                    timer = self._partial_fill_timers.pop(orderId, None)
                    if timer is not None:
                        timer.cancel()
                    self._loop.call_soon_threadsafe(
                        self._order_events[orderId].set
                    )
                elif orderId not in self._partial_fill_timers:
                    # Start a timeout — if not fully filled within the
                    # timeout window, signal anyway so callers aren't stuck
                    def _partial_timeout(oid: int = orderId) -> None:
                        self._partial_fill_timers.pop(oid, None)
                        if oid in self._order_events:
                            logger.warning(
                                "Partial fill timeout for order %d "
                                "(filled %d of %d). Signalling completion.",
                                oid,
                                self._order_states.get(
                                    oid, _OrderState(ibkr_id=oid)
                                ).filled_quantity,
                                self._expected_quantities.get(oid, 0),
                            )
                            self._order_events[oid].set()

                    handle = self._loop.call_later(
                        _PARTIAL_FILL_TIMEOUT, _partial_timeout
                    )
                    self._partial_fill_timers[orderId] = handle

    def openOrder(  # noqa: N802
        self,
        orderId: int,  # noqa: N803
        contract: Any,
        order: Any,
        orderState: Any,  # noqa: N803
    ) -> None:
        """Called when an open order is received."""
        logger.debug("openOrder %d: %s", orderId, orderState.status)

    def execDetails(  # noqa: N802
        self,
        reqId: int,
        contract: Any,
        execution: Any,
    ) -> None:
        """Called on each execution/fill."""
        logger.info(
            "Execution: %s %s qty=%d @ %.4f",
            execution.side, contract.symbol,
            execution.shares, execution.price,
        )

    def tickPrice(  # noqa: N802
        self,
        reqId: int,
        tickType: int,  # noqa: N803
        price: float,
        attrib: Any,
    ) -> None:
        """Called when a price tick is received for a market data subscription."""
        state = self._quote_states.get(reqId)
        if state is None:
            return

        if tickType == _TICK_BID:
            state.bid = price
        elif tickType == _TICK_ASK:
            state.ask = price
        elif tickType == _TICK_LAST:
            state.last = price

        self._emit_quote(reqId, state)

    def tickSize(  # noqa: N802
        self,
        reqId: int,
        tickType: int,  # noqa: N803
        size: int,
    ) -> None:
        """Called when a size tick is received."""
        state = self._quote_states.get(reqId)
        if state is None:
            return

        if tickType == _TICK_VOLUME:
            state.volume = size
            self._emit_quote(reqId, state)

    def _emit_quote(self, req_id: int, state: _QuoteState) -> None:
        """Push a Quote into the queue for this req_id."""
        q = self._quote_queues.get(req_id)
        if q is None:
            return

        # Only emit if we have at least a bid or ask
        if state.bid <= 0 and state.ask <= 0 and state.last <= 0:
            return

        quote = Quote(
            symbol=state.symbol,
            bid=state.bid,
            ask=state.ask,
            last=state.last if state.last > 0 else (state.bid + state.ask) / 2,
            volume=state.volume,
            timestamp=datetime.now(timezone.utc),
        )

        # Non-blocking put; drop if queue is full
        self._loop.call_soon_threadsafe(
            self._try_put_queue, q, quote
        )

    @staticmethod
    def _try_put_queue(q: asyncio.Queue[Quote], quote: Quote) -> None:
        """Put quote in queue without blocking (called from asyncio thread)."""
        try:
            q.put_nowait(quote)
        except asyncio.QueueFull:
            # Drop oldest, put newest
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                q.put_nowait(quote)
            except asyncio.QueueFull:
                pass

    def connectionClosed(self) -> None:  # noqa: N802
        logger.warning("IBKR connection closed unexpectedly")
        self._loop.call_soon_threadsafe(self._connected_event.clear)
        # Trigger reconnection on the IBKRBroker
        if self._broker_ref is not None:
            self._loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(
                    self._broker_ref._on_connection_lost()  # type: ignore[union-attr]
                )
            )

    # ------------------------------------------------------------------ #
    # Stubs for unused EWrapper callbacks (ibapi requires them)
    # ------------------------------------------------------------------ #

    def tickString(self, reqId, tickType, value): pass  # noqa: N802
    def tickGeneric(self, reqId, tickType, value): pass  # noqa: N802
    def tickOptionComputation(self, *args): pass  # noqa: N802
    def updateAccountValue(self, *args): pass  # noqa: N802
    def updatePortfolio(self, *args): pass  # noqa: N802
    def updateAccountTime(self, *args): pass  # noqa: N802
    def accountDownloadEnd(self, *args): pass  # noqa: N802
    def contractDetails(self, *args): pass  # noqa: N802
    def contractDetailsEnd(self, *args): pass  # noqa: N802
    def bondContractDetails(self, *args): pass  # noqa: N802
    def orderBound(self, *args): pass  # noqa: N802
    def openOrderEnd(self): pass  # noqa: N802
    def commissionReport(self, *args): pass  # noqa: N802
    def currentTime(self, *args): pass  # noqa: N802
    def fundamentalData(self, *args): pass  # noqa: N802
    def historicalData(self, *args): pass  # noqa: N802
    def historicalDataUpdate(self, *args): pass  # noqa: N802
    def historicalDataEnd(self, *args): pass  # noqa: N802
    def marketDataType(self, *args): pass  # noqa: N802
    def realtimeBar(self, *args): pass  # noqa: N802
    def scannerParameters(self, *args): pass  # noqa: N802
    def scannerData(self, *args): pass  # noqa: N802
    def scannerDataEnd(self, *args): pass  # noqa: N802
    def receiveFA(self, *args): pass  # noqa: N802
    def managedAccounts(self, *args): pass  # noqa: N802
    def displayGroupList(self, *args): pass  # noqa: N802
    def displayGroupUpdated(self, *args): pass  # noqa: N802
    def verifyMessageAPI(self, *args): pass  # noqa: N802
    def verifyCompleted(self, *args): pass  # noqa: N802
    def verifyAndAuthMessageAPI(self, *args): pass  # noqa: N802
    def verifyAndAuthCompleted(self, *args): pass  # noqa: N802
    def tickReqParams(self, *args): pass  # noqa: N802
    def tickSnapshotEnd(self, *args): pass  # noqa: N802
    def symbolSamples(self, *args): pass  # noqa: N802
    def mktDepthExchanges(self, *args): pass  # noqa: N802
    def updateMktDepth(self, *args): pass  # noqa: N802
    def updateMktDepthL2(self, *args): pass  # noqa: N802
    def tickNews(self, *args): pass  # noqa: N802
    def cryptoAggTrades(self, *args): pass  # noqa: N802
    def headTimestamp(self, *args): pass  # noqa: N802
    def histogramData(self, *args): pass  # noqa: N802
    def newsProviders(self, *args): pass  # noqa: N802
    def newsArticle(self, *args): pass  # noqa: N802
    def historicalNews(self, *args): pass  # noqa: N802
    def historicalNewsEnd(self, *args): pass  # noqa: N802
    def pnl(self, *args): pass  # noqa: N802
    def pnlSingle(self, *args): pass  # noqa: N802
    def historicalTicks(self, *args): pass  # noqa: N802
    def historicalTicksBidAsk(self, *args): pass  # noqa: N802
    def historicalTicksLast(self, *args): pass  # noqa: N802
    def tickByTickAllLast(self, *args): pass  # noqa: N802
    def tickByTickBidAsk(self, *args): pass  # noqa: N802
    def tickByTickMidPoint(self, *args): pass  # noqa: N802
    def orderCancelled(self, *args): pass  # noqa: N802
    def completedOrder(self, *args): pass  # noqa: N802
    def completedOrdersEnd(self, *args): pass  # noqa: N802
    def replaceFAEnd(self, *args): pass  # noqa: N802
    def wshMetaData(self, *args): pass  # noqa: N802
    def wshEventData(self, *args): pass  # noqa: N802
    def historicalSchedule(self, *args): pass  # noqa: N802
    def userInfo(self, *args): pass  # noqa: N802
    def softDollarTiers(self, *args): pass  # noqa: N802
    def familyCodes(self, *args): pass  # noqa: N802
    def smartComponents(self, *args): pass  # noqa: N802
    def newsProviderData(self, *args): pass  # noqa: N802


class IBKRBroker:
    """Interactive Brokers broker implementing the Broker protocol.

    Bridges ibapi's synchronous callback model to asyncio by running the
    ibapi message loop in a daemon background thread and using asyncio Events
    and Queues to synchronise callbacks back to async callers.

    Args:
        host: TWS/IB Gateway hostname (default "127.0.0.1").
        port: Connection port.  Common values:
              4002 = IB Gateway paper (default)
              4001 = IB Gateway live
              7497 = TWS paper
              7496 = TWS live
        client_id: Unique client identifier (1-32).

    Usage::

        broker = IBKRBroker()
        await broker.connect()
        account = await broker.get_account()
        result = await broker.place_order(order)
        await broker.disconnect()
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 4002,
        client_id: int = 1,
    ) -> None:
        if not _ibapi_available():
            raise ImportError(
                "ibapi is not installed. Run: pip install ibapi"
            )

        self._host = host
        self._port = port
        self._client_id = client_id
        self._connected = False

        # Set up asyncio loop reference (grabbed at construction time;
        # will be refreshed at connect() to handle deferred construction)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wrapper: IBKRWrapper | None = None
        self._client: Any = None  # ibapi EClient
        self._thread: threading.Thread | None = None

        # Counter for req IDs used in data subscriptions
        self._req_id_counter: int = 1000
        self._req_id_lock = threading.Lock()

        # Active streaming subscriptions: reqId -> (symbol, queue)
        # Used to re-subscribe after reconnection so that existing
        # stream_prices() callers keep yielding from the same queue.
        self._active_subscriptions: dict[int, tuple[str, asyncio.Queue]] = {}

        # Map our string order IDs back to IBKR integer order IDs
        self._order_id_map: dict[str, int] = {}  # str_id -> ibkr_int_id
        self._ibkr_to_str: dict[int, str] = {}    # ibkr_int_id -> str_id

        # Track original symbol and instrument for each order (for modify_order)
        self._order_details: dict[int, tuple[str, Instrument]] = {}  # ibkr_id -> (symbol, instrument)

        # Reconnection settings
        self._max_reconnect_attempts = 10
        self._base_reconnect_delay = 2.0  # seconds
        self._max_reconnect_delay = 300.0  # 5 minutes max
        self._reconnect_attempts = 0
        self._reconnecting = False
        self._reconnect_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ #
    # Protocol implementation
    # ------------------------------------------------------------------ #

    async def connect(self) -> None:
        """Connect to TWS/IB Gateway and wait for nextValidId confirmation."""
        from ibapi.client import EClient

        self._loop = asyncio.get_event_loop()
        self._wrapper = IBKRWrapper(self._loop, broker_ref=self)

        # EClient takes the wrapper as its first arg (mixin pattern)
        self._client = EClient(self._wrapper)

        logger.info(
            "Connecting to IBKR %s:%d client_id=%d",
            self._host, self._port, self._client_id,
        )

        self._client.connect(self._host, self._port, self._client_id)

        # Start the ibapi message loop in a background daemon thread
        self._thread = threading.Thread(
            target=self._client.run,
            daemon=True,
            name="ibkr-msg-loop",
        )
        self._thread.start()

        # Wait for nextValidId (signals successful connection)
        try:
            await asyncio.wait_for(
                self._wrapper._connected_event.wait(),
                timeout=_DEFAULT_TIMEOUT,
            )
        except asyncio.TimeoutError:
            self._client.disconnect()
            raise ConnectionError(
                f"IBKR connection timed out after {_DEFAULT_TIMEOUT}s. "
                "Is TWS/IB Gateway running and API access enabled?"
            )

        self._connected = True
        logger.info("IBKR broker connected successfully")

    async def disconnect(self) -> None:
        """Disconnect from TWS/IB Gateway and stop the message thread."""
        # Cancel any pending reconnection first
        if self._reconnect_task is not None and not self._reconnect_task.done():
            self._reconnect_task.cancel()
            try:
                await self._reconnect_task
            except asyncio.CancelledError:
                pass
            self._reconnect_task = None
        self._reconnecting = False

        if self._client:
            self._client.disconnect()
        self._connected = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        logger.info("IBKR broker disconnected")

    async def get_account(self) -> AccountInfo:
        """Request and return account summary from IBKR."""
        await self._ensure_connected()
        wrapper = self._wrapper
        assert wrapper is not None

        # Reset accumulation state
        wrapper._account_fields = {}
        event = asyncio.Event()
        wrapper._account_event = event

        req_id = self._next_req_id()
        # Request the fields we care about
        tags = (
            "BuyingPower,NetLiquidation,TotalCashValue,"
            "UnrealizedPnL,RealizedPnL"
        )
        self._client.reqAccountSummary(req_id, "All", tags)

        try:
            await asyncio.wait_for(event.wait(), timeout=_DEFAULT_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning("get_account timed out")
            raise TimeoutError("IBKR account summary request timed out")
        finally:
            self._client.cancelAccountSummary(req_id)
            wrapper._account_event = None

        fields = wrapper._account_fields
        return AccountInfo(
            account_id=wrapper._account_id or "IBKR",
            buying_power=float(fields.get("BuyingPower", 0.0)),
            net_liquidation=float(fields.get("NetLiquidation", 0.0)),
            cash_balance=float(fields.get("TotalCashValue", 0.0)),
            unrealized_pnl=float(fields.get("UnrealizedPnL", 0.0)),
            realized_pnl=float(fields.get("RealizedPnL", 0.0)),
        )

    async def get_positions(self) -> list[PositionInfo]:
        """Request and return all open positions from IBKR."""
        await self._ensure_connected()
        wrapper = self._wrapper
        assert wrapper is not None

        # Reset accumulation state
        wrapper._positions_buffer = []
        event = asyncio.Event()
        wrapper._positions_event = event

        self._client.reqPositions()

        try:
            await asyncio.wait_for(event.wait(), timeout=_DEFAULT_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning("get_positions timed out")
            raise TimeoutError("IBKR positions request timed out")
        finally:
            self._client.cancelPositions()
            wrapper._positions_event = None

        return list(wrapper._positions_buffer)

    async def place_order(self, order: Order) -> OrderResult:
        """Place an order (market, limit, stop, or bracket with SL/TP)."""
        await self._ensure_connected()
        wrapper = self._wrapper
        assert wrapper is not None

        has_bracket = order.stop_loss is not None or order.take_profit is not None

        if has_bracket:
            return await self._place_bracket_order(order)
        return await self._place_single_order(order)

    async def cancel_order(self, order_id: str) -> None:
        """Cancel a live order by our string order ID."""
        await self._ensure_connected()
        ibkr_id = self._order_id_map.get(order_id)
        if ibkr_id is None:
            logger.warning("cancel_order: unknown order_id %s", order_id)
            return

        from ibapi.order_cancel import OrderCancel
        try:
            cancel = OrderCancel()
            self._client.cancelOrder(ibkr_id, cancel)
        except Exception:
            # Older ibapi versions don't have OrderCancel
            self._client.cancelOrder(ibkr_id, "")
        logger.info("Cancelled IBKR order %d (str=%s)", ibkr_id, order_id)

    async def modify_order(self, order_id: str, changes: dict) -> OrderResult:
        """Modify an existing order by re-submitting with changed fields.

        IBKR modifies orders by calling placeOrder again with the same
        order ID but updated fields.
        """
        await self._ensure_connected()
        ibkr_id = self._order_id_map.get(order_id)
        if ibkr_id is None:
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message=f"Unknown order ID: {order_id}",
            )

        wrapper = self._wrapper
        assert wrapper is not None

        # Build a fresh ibapi Order with the updated fields
        from ibapi.order import Order as IBOrder

        ib_order = IBOrder()
        ib_order.orderId = ibkr_id
        # Preserve original action/type — caller must include in changes if
        # they want to change them (unlikely for a modify)
        if "action" in changes:
            ib_order.action = _map_action(changes["action"])
        if "quantity" in changes:
            ib_order.totalQuantity = changes["quantity"]
        if "order_type" in changes:
            ib_order.orderType = _map_order_type(changes["order_type"])
        if "limit_price" in changes:
            ib_order.lmtPrice = changes["limit_price"]
        if "stop_price" in changes:
            ib_order.auxPrice = changes["stop_price"]

        # Look up the original symbol and instrument from when the order
        # was placed, falling back to changes dict only if not found
        stored = self._order_details.get(ibkr_id)
        if stored is not None:
            symbol, instrument = stored
        else:
            symbol = changes.get("symbol", "")
            instrument = changes.get("instrument", Instrument.STOCK)
            if not symbol:
                logger.warning(
                    "modify_order: no stored details for order %d and no "
                    "symbol in changes — contract will have empty symbol",
                    ibkr_id,
                )
        contract = _build_contract(symbol, instrument)

        event = asyncio.Event()
        wrapper._order_events[ibkr_id] = event
        wrapper._order_states[ibkr_id] = _OrderState(ibkr_id=ibkr_id)

        self._client.placeOrder(ibkr_id, contract, ib_order)

        try:
            await asyncio.wait_for(event.wait(), timeout=_DEFAULT_TIMEOUT)
        except asyncio.TimeoutError:
            pass
        finally:
            wrapper._order_events.pop(ibkr_id, None)

        state = wrapper._order_states.get(ibkr_id, _OrderState(ibkr_id=ibkr_id))
        return OrderResult(
            order_id=order_id,
            status=state.status,
            filled_quantity=state.filled_quantity,
            filled_price=state.filled_price,
            message=state.message or "Order modified",
        )

    async def stream_prices(self, symbols: list[str]) -> AsyncIterator[Quote]:
        """Subscribe to real-time market data and yield Quote objects.

        Subscribes to all symbols and yields quotes as they arrive.
        Cancel the enclosing task to stop streaming.
        """
        await self._ensure_connected()
        wrapper = self._wrapper
        assert wrapper is not None

        req_ids: list[int] = []
        queue: asyncio.Queue[Quote] = asyncio.Queue(maxsize=500)

        for symbol in symbols:
            req_id = self._next_req_id()
            req_ids.append(req_id)

            # Register state before subscribing
            wrapper._quote_states[req_id] = _QuoteState(symbol=symbol)
            wrapper._quote_queues[req_id] = queue
            wrapper._reqid_to_symbol[req_id] = symbol

            # Track active subscription so _reconnect_loop can re-subscribe
            self._active_subscriptions[req_id] = (symbol, queue)

            contract = _build_contract(symbol, Instrument.STOCK)
            # Empty genericTickList = default ticks; snapshot=False for streaming
            self._client.reqMktData(
                req_id, contract, "", False, False, []
            )
            logger.info("Subscribed to market data for %s (req_id=%d)", symbol, req_id)

        try:
            while True:
                quote = await queue.get()
                yield quote
        finally:
            # Clean up subscriptions on cancellation or return
            for req_id in req_ids:
                try:
                    self._client.cancelMktData(req_id)
                except Exception:
                    pass  # client may be dead after reconnect
                self._active_subscriptions.pop(req_id, None)
                wrapper._quote_states.pop(req_id, None)
                wrapper._quote_queues.pop(req_id, None)
                wrapper._reqid_to_symbol.pop(req_id, None)
            logger.info("Unsubscribed market data for %s", symbols)

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    async def _ensure_connected(self) -> None:
        """Wait for connection if reconnecting, raise if no hope."""
        if self._connected:
            return
        if self._reconnecting:
            # Wait up to 60 seconds for reconnection to complete
            logger.info("Waiting for IBKR reconnection...")
            for _ in range(60):
                await asyncio.sleep(1.0)
                if self._connected:
                    return
            raise RuntimeError("IBKR reconnection timed out after 60 seconds")
        raise RuntimeError("IBKRBroker is not connected. Call connect() first.")

    async def _on_connection_lost(self) -> None:
        """Called when connection drops. Initiates reconnection."""
        if self._reconnecting:
            return  # Already reconnecting
        self._connected = False
        logger.warning("Connection lost to IBKR. Starting reconnection...")
        self._reconnect_task = asyncio.create_task(self._reconnect_loop())

    async def _reconnect_loop(self) -> None:
        """Attempt to reconnect with exponential backoff."""
        self._reconnecting = True
        self._reconnect_attempts = 0
        while self._reconnect_attempts < self._max_reconnect_attempts:
            delay = min(
                self._base_reconnect_delay * (2 ** self._reconnect_attempts),
                self._max_reconnect_delay,
            )
            logger.info(
                "Reconnection attempt %d/%d in %.1f seconds...",
                self._reconnect_attempts + 1, self._max_reconnect_attempts, delay,
            )
            await asyncio.sleep(delay)
            try:
                await self._cleanup_connection()
                await self.connect()
                # Re-subscribe active market data streams so existing
                # stream_prices() callers keep yielding from the same queue
                # (connect() created a fresh wrapper; wire the queues into it).
                active_subs = getattr(self, "_active_subscriptions", {})
                if active_subs and self._wrapper is not None:
                    for old_req_id, (symbol, queue) in list(
                        active_subs.items()
                    ):
                        new_req_id = self._next_req_id()
                        # Wire into new wrapper
                        self._wrapper._quote_states[new_req_id] = _QuoteState(
                            symbol=symbol
                        )
                        self._wrapper._quote_queues[new_req_id] = queue
                        self._wrapper._reqid_to_symbol[new_req_id] = symbol
                        # Update tracking dict: remove old, add new
                        self._active_subscriptions.pop(old_req_id, None)
                        self._active_subscriptions[new_req_id] = (symbol, queue)
                        # Re-subscribe with IBKR
                        contract = _build_contract(symbol, Instrument.STOCK)
                        self._client.reqMktData(
                            new_req_id, contract, "", False, False, []
                        )
                        logger.info(
                            "Re-subscribed market data for %s (new req_id=%d)",
                            symbol, new_req_id,
                        )
                logger.info("Successfully reconnected to IBKR")
                self._reconnect_attempts = 0
                self._reconnecting = False
                return
            except Exception as e:
                self._reconnect_attempts += 1
                logger.warning("Reconnection attempt failed: %s", e)

        logger.critical(
            "Failed to reconnect to IBKR after %d attempts. "
            "Manual intervention required.",
            self._max_reconnect_attempts,
        )
        self._reconnecting = False

    async def _cleanup_connection(self) -> None:
        """Clean up existing connection resources before reconnecting."""
        self._connected = False
        if self._client is not None:
            try:
                self._client.disconnect()
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5.0)
        self._wrapper = None
        self._client = None
        self._thread = None

    @property
    def connection_healthy(self) -> bool:
        """True if connected and not in reconnection state."""
        return self._connected and not self._reconnecting

    @property
    def is_reconnecting(self) -> bool:
        """True if currently attempting to reconnect."""
        return self._reconnecting

    def _next_req_id(self) -> int:
        """Return the next unique request ID."""
        with self._req_id_lock:
            self._req_id_counter += 1
            return self._req_id_counter

    def _next_order_id(self) -> int:
        """Return and increment the next valid IBKR order ID (thread-safe)."""
        with self._req_id_lock:
            wrapper = self._wrapper
            assert wrapper is not None
            oid = wrapper._next_order_id
            wrapper._next_order_id += 1
            return oid

    async def _place_single_order(self, order: Order) -> OrderResult:
        """Place a single (non-bracket) order."""
        from ibapi.order import Order as IBOrder

        wrapper = self._wrapper
        assert wrapper is not None

        ibkr_id = self._next_order_id()
        str_id = f"IBKR-{ibkr_id}"

        self._order_id_map[str_id] = ibkr_id
        self._ibkr_to_str[ibkr_id] = str_id
        self._order_details[ibkr_id] = (order.symbol, order.instrument)

        contract = _build_contract(order.symbol, order.instrument)
        ib_order = _build_ib_order(order, ibkr_id)

        event = asyncio.Event()
        wrapper._order_events[ibkr_id] = event
        wrapper._order_states[ibkr_id] = _OrderState(ibkr_id=ibkr_id)
        wrapper._expected_quantities[ibkr_id] = order.quantity

        self._client.placeOrder(ibkr_id, contract, ib_order)
        logger.info(
            "Placed IBKR order %d: %s %s %d @ %s",
            ibkr_id, order.action, order.symbol,
            order.quantity, order.order_type,
        )

        try:
            await asyncio.wait_for(event.wait(), timeout=_DEFAULT_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning("place_order timed out for order %d", ibkr_id)
        finally:
            wrapper._order_events.pop(ibkr_id, None)

        state = wrapper._order_states.get(ibkr_id, _OrderState(ibkr_id=ibkr_id))
        return OrderResult(
            order_id=str_id,
            status=state.status,
            filled_quantity=state.filled_quantity,
            filled_price=state.filled_price,
            message=state.message,
        )

    async def _place_bracket_order(self, order: Order) -> OrderResult:
        """Place a bracket order: entry + optional SL (stop) + optional TP (limit).

        All three legs share an OCA group so that when one fills the others
        are cancelled.
        """
        from ibapi.order import Order as IBOrder

        wrapper = self._wrapper
        assert wrapper is not None

        # Parent order
        parent_id = self._next_order_id()
        str_id = f"IBKR-{parent_id}"
        self._order_id_map[str_id] = parent_id
        self._ibkr_to_str[parent_id] = str_id
        self._order_details[parent_id] = (order.symbol, order.instrument)

        contract = _build_contract(order.symbol, order.instrument)
        parent_ib_order = _build_ib_order(order, parent_id)
        parent_ib_order.transmit = False  # hold until children are registered

        # Register expected quantity for partial fill tracking
        wrapper._expected_quantities[parent_id] = order.quantity

        child_ids: list[int] = []

        # Stop-loss child — uses parentId only (no OCA group, which can
        # race with parentId bracket semantics on partial fills)
        sl_ib_order: Any = None
        if order.stop_loss is not None:
            sl_id = self._next_order_id()
            child_ids.append(sl_id)
            sl_str = f"IBKR-{sl_id}"
            self._order_id_map[sl_str] = sl_id
            self._ibkr_to_str[sl_id] = sl_str
            self._order_details[sl_id] = (order.symbol, order.instrument)

            sl_ib_order = IBOrder()
            sl_ib_order.orderId = sl_id
            sl_ib_order.action = "SELL"
            sl_ib_order.orderType = "STP"
            sl_ib_order.auxPrice = order.stop_loss
            sl_ib_order.totalQuantity = order.quantity
            sl_ib_order.parentId = parent_id
            sl_ib_order.eTradeOnly = False
            sl_ib_order.firmQuoteOnly = False
            sl_ib_order.transmit = False

        # Take-profit child — uses parentId only (no OCA group)
        tp_ib_order: Any = None
        if order.take_profit is not None:
            tp_id = self._next_order_id()
            child_ids.append(tp_id)
            tp_str = f"IBKR-{tp_id}"
            self._order_id_map[tp_str] = tp_id
            self._ibkr_to_str[tp_id] = tp_str
            self._order_details[tp_id] = (order.symbol, order.instrument)

            tp_ib_order = IBOrder()
            tp_ib_order.orderId = tp_id
            tp_ib_order.action = "SELL"
            tp_ib_order.orderType = "LMT"
            tp_ib_order.lmtPrice = order.take_profit
            tp_ib_order.totalQuantity = order.quantity
            tp_ib_order.parentId = parent_id
            tp_ib_order.eTradeOnly = False
            tp_ib_order.firmQuoteOnly = False
            tp_ib_order.transmit = True  # last order triggers the whole group

        # If only SL (no TP), the SL must transmit
        if sl_ib_order is not None and tp_ib_order is None:
            sl_ib_order.transmit = True

        # If neither child exists this shouldn't have been called, but handle:
        if sl_ib_order is None and tp_ib_order is None:
            parent_ib_order.transmit = True

        # Register event for parent
        event = asyncio.Event()
        wrapper._order_events[parent_id] = event
        wrapper._order_states[parent_id] = _OrderState(ibkr_id=parent_id)

        # Submit all legs
        self._client.placeOrder(parent_id, contract, parent_ib_order)
        if sl_ib_order is not None:
            self._client.placeOrder(sl_id, contract, sl_ib_order)  # type: ignore[possibly-undefined]
        if tp_ib_order is not None:
            self._client.placeOrder(tp_id, contract, tp_ib_order)  # type: ignore[possibly-undefined]

        logger.info(
            "Placed bracket order %d: %s %s %d, SL=%s, TP=%s",
            parent_id, order.action, order.symbol, order.quantity,
            order.stop_loss, order.take_profit,
        )

        try:
            await asyncio.wait_for(event.wait(), timeout=_DEFAULT_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning("bracket order timed out for parent %d", parent_id)
        finally:
            wrapper._order_events.pop(parent_id, None)

        state = wrapper._order_states.get(parent_id, _OrderState(ibkr_id=parent_id))
        return OrderResult(
            order_id=str_id,
            status=state.status,
            filled_quantity=state.filled_quantity,
            filled_price=state.filled_price,
            message=state.message,
        )

    @property
    def connected(self) -> bool:
        """Return True if the broker is connected."""
        return self._connected

    @property
    def next_valid_order_id(self) -> int:
        """Return the current next valid order ID from IBKR."""
        if self._wrapper is None:
            return 0
        return self._wrapper._next_order_id


def _build_ib_order(order: Order, ibkr_id: int) -> Any:
    """Build an ibapi Order from our internal Order dataclass."""
    from ibapi.order import Order as IBOrder

    ib_order = IBOrder()
    ib_order.orderId = ibkr_id
    ib_order.action = _map_action(order.action)
    ib_order.orderType = _map_order_type(order.order_type)
    ib_order.totalQuantity = order.quantity

    if order.order_type == OrderType.LIMIT and order.limit_price is not None:
        ib_order.lmtPrice = order.limit_price

    if order.order_type == OrderType.STOP and order.stop_price is not None:
        ib_order.auxPrice = order.stop_price

    if order.order_type == OrderType.STOP_LIMIT:
        if order.limit_price is not None:
            ib_order.lmtPrice = order.limit_price
        if order.stop_price is not None:
            ib_order.auxPrice = order.stop_price

    # Outside trading hours — allow pre/post market fills for limit orders
    ib_order.outsideRth = False

    # Disable eTradeOnly/firmQuoteOnly — required for paper trading and
    # newer TWS/Gateway versions that reject orders with these enabled
    ib_order.eTradeOnly = False
    ib_order.firmQuoteOnly = False

    # Transmit immediately by default (bracket orders override this)
    ib_order.transmit = True

    return ib_order
