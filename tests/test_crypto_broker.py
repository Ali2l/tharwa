# tests/test_crypto_broker.py
"""Tests for the CcxtBroker crypto exchange broker."""
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from mrmrktkt.execution.base import (
    AccountInfo,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
    PositionInfo,
)
from mrmrktkt.strategy.signals import Action, Instrument


# ---------------------------------------------------------------------------
# Helpers: build a mocked CcxtBroker without hitting real ccxt __init__
# ---------------------------------------------------------------------------

def _make_broker(**kwargs):
    """Create a CcxtBroker with a fully mocked exchange object.

    Patches ccxt.async_support so the constructor never touches the
    network.  Returns (broker, mock_exchange) so tests can configure
    return values on the mock exchange.
    """
    from unittest.mock import MagicMock, AsyncMock

    mock_exchange = MagicMock()
    mock_exchange.load_markets = AsyncMock(return_value={})
    mock_exchange.close = AsyncMock()
    mock_exchange.fetch_balance = AsyncMock(return_value={})
    mock_exchange.fetch_tickers = AsyncMock(return_value={})
    mock_exchange.create_order = AsyncMock(return_value={
        "id": "mock-order-1",
        "status": "closed",
        "filled": 1.0,
        "average": 50000.0,
    })
    mock_exchange.cancel_order = AsyncMock()
    mock_exchange.fetch_order = AsyncMock(return_value={
        "id": "mock-order-1",
        "status": "open",
        "symbol": "BTC/USDT",
        "side": "buy",
        "type": "limit",
        "amount": 1.0,
        "price": 50000.0,
    })
    mock_exchange.markets = {
        "BTC/USDT": {"symbol": "BTC/USDT"},
        "ETH/USDT": {"symbol": "ETH/USDT"},
        "SOL/USDT": {"symbol": "SOL/USDT"},
    }
    mock_exchange.has = {"createStopMarketOrder": True}

    # Patch ccxt.async_support so the CcxtBroker constructor gets our mock
    mock_ccxt_module = MagicMock()
    mock_ccxt_module.binance.return_value = mock_exchange
    mock_ccxt_module.InsufficientFunds = type("InsufficientFunds", (Exception,), {})
    mock_ccxt_module.InvalidOrder = type("InvalidOrder", (Exception,), {})
    mock_ccxt_module.NetworkError = type("NetworkError", (Exception,), {})
    mock_ccxt_module.ExchangeError = type("ExchangeError", (Exception,), {})
    mock_ccxt_module.OrderNotFound = type("OrderNotFound", (Exception,), {})

    with patch.dict("sys.modules", {"ccxt.async_support": mock_ccxt_module, "ccxt": MagicMock()}):
        # Also patch the module-level reference inside ccxt_broker
        import mrmrktkt.execution.ccxt_broker as broker_mod
        original_ccxt = broker_mod.ccxt_async
        broker_mod.ccxt_async = mock_ccxt_module
        try:
            from mrmrktkt.execution.ccxt_broker import CcxtBroker
            broker = CcxtBroker(
                exchange_id="binance",
                sandbox=True,
                **kwargs,
            )
            # Replace the internal exchange with our mock
            broker._exchange = mock_exchange
        finally:
            broker_mod.ccxt_async = original_ccxt

    return broker, mock_exchange


def _make_order(
    symbol: str = "BTC/USDT",
    action: Action = Action.BUY,
    order_type: OrderType = OrderType.MARKET,
    quantity: float = 0.5,
    **kwargs,
) -> Order:
    """Build an Order with sensible defaults."""
    return Order(
        symbol=symbol,
        action=action,
        instrument=Instrument.SPOT,
        order_type=order_type,
        quantity=quantity,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Tests: Connection
# ---------------------------------------------------------------------------

class TestCcxtBrokerConnect:
    """Connection and disconnection lifecycle."""

    @pytest.mark.asyncio
    async def test_connect_loads_markets(self):
        broker, mock_ex = _make_broker()

        await broker.connect()

        mock_ex.load_markets.assert_awaited_once()
        assert broker._connected is True

    @pytest.mark.asyncio
    async def test_disconnect(self):
        broker, mock_ex = _make_broker()
        broker._connected = True

        await broker.disconnect()

        mock_ex.close.assert_awaited_once()
        assert broker._connected is False


# ---------------------------------------------------------------------------
# Tests: Account
# ---------------------------------------------------------------------------

class TestCcxtBrokerAccount:
    """get_account() balance aggregation."""

    @pytest.mark.asyncio
    async def test_get_account_returns_total_value(self):
        """Non-USDT holdings are valued via tickers and added to net_liquidation."""
        broker, mock_ex = _make_broker()

        mock_ex.fetch_balance.return_value = {
            "USDT": {"free": 5000.0, "total": 5000.0},
            "BTC": {"free": 0.1, "total": 0.1},
            "ETH": {"free": 2.0, "total": 2.0},
            "free": {}, "used": {}, "total": {}, "info": {},
        }
        mock_ex.fetch_tickers.return_value = {
            "BTC/USDT": {"last": 60000.0},
            "ETH/USDT": {"last": 3000.0},
        }

        acct = await broker.get_account()

        assert isinstance(acct, AccountInfo)
        # 5000 USDT + 0.1 BTC * 60000 + 2.0 ETH * 3000 = 5000 + 6000 + 6000 = 17000
        assert acct.net_liquidation == pytest.approx(17000.0)
        assert acct.cash_balance == pytest.approx(5000.0)
        assert acct.buying_power == pytest.approx(5000.0)
        assert acct.account_id == "CCXT-BINANCE"

    @pytest.mark.asyncio
    async def test_get_account_usdt_only(self):
        """When no non-USDT holdings exist, net_liquidation = USDT balance."""
        broker, mock_ex = _make_broker()

        mock_ex.fetch_balance.return_value = {
            "USDT": {"free": 10000.0, "total": 10000.0},
            "free": {}, "used": {}, "total": {}, "info": {},
        }

        acct = await broker.get_account()

        assert acct.net_liquidation == pytest.approx(10000.0)
        assert acct.cash_balance == pytest.approx(10000.0)
        # No tickers should have been fetched
        mock_ex.fetch_tickers.assert_not_awaited()


# ---------------------------------------------------------------------------
# Tests: Positions
# ---------------------------------------------------------------------------

class TestCcxtBrokerPositions:
    """get_positions() balance-to-position mapping."""

    @pytest.mark.asyncio
    async def test_get_positions_batch_tickers(self):
        """Non-dust balances produce PositionInfo with correct market_value."""
        broker, mock_ex = _make_broker()

        mock_ex.fetch_balance.return_value = {
            "USDT": {"free": 5000.0, "total": 5000.0},
            "BTC": {"free": 0.5, "total": 0.5},
            "ETH": {"free": 3.0, "total": 3.0},
            "free": {}, "used": {}, "total": {}, "info": {},
        }
        mock_ex.fetch_tickers.return_value = {
            "BTC/USDT": {"last": 65000.0},
            "ETH/USDT": {"last": 3500.0},
        }

        positions = await broker.get_positions()

        assert len(positions) == 2
        symbols = {p.symbol for p in positions}
        assert "BTC/USDT" in symbols
        assert "ETH/USDT" in symbols

        btc_pos = next(p for p in positions if p.symbol == "BTC/USDT")
        assert btc_pos.quantity == pytest.approx(0.5)
        assert btc_pos.market_value == pytest.approx(32500.0)  # 0.5 * 65000
        assert btc_pos.instrument == Instrument.SPOT

        eth_pos = next(p for p in positions if p.symbol == "ETH/USDT")
        assert eth_pos.quantity == pytest.approx(3.0)
        assert eth_pos.market_value == pytest.approx(10500.0)  # 3.0 * 3500

    @pytest.mark.asyncio
    async def test_get_positions_filters_dust(self):
        """Balances below 0.01 threshold are excluded from positions."""
        broker, mock_ex = _make_broker()

        mock_ex.fetch_balance.return_value = {
            "USDT": {"free": 1000.0, "total": 1000.0},
            "BTC": {"free": 0.001, "total": 0.001},  # dust: below 0.01
            "ETH": {"free": 1.0, "total": 1.0},       # valid
            "free": {}, "used": {}, "total": {}, "info": {},
        }
        mock_ex.fetch_tickers.return_value = {
            "ETH/USDT": {"last": 3000.0},
        }

        positions = await broker.get_positions()

        assert len(positions) == 1
        assert positions[0].symbol == "ETH/USDT"

    @pytest.mark.asyncio
    async def test_get_positions_empty(self):
        """No non-quote balances returns empty list."""
        broker, mock_ex = _make_broker()

        mock_ex.fetch_balance.return_value = {
            "USDT": {"free": 5000.0, "total": 5000.0},
            "free": {}, "used": {}, "total": {}, "info": {},
        }

        positions = await broker.get_positions()

        assert positions == []


# ---------------------------------------------------------------------------
# Tests: Order Placement
# ---------------------------------------------------------------------------

class TestCcxtBrokerOrders:
    """place_order() delegation to the exchange."""

    @pytest.mark.asyncio
    async def test_place_market_buy(self):
        """Market buy order passes correct side, type, amount to exchange."""
        broker, mock_ex = _make_broker()

        mock_ex.create_order.return_value = {
            "id": "order-buy-1",
            "status": "closed",
            "filled": 0.5,
            "average": 62000.0,
        }

        order = _make_order(
            symbol="BTC/USDT",
            action=Action.BUY,
            order_type=OrderType.MARKET,
            quantity=0.5,
        )
        result = await broker.place_order(order)

        assert isinstance(result, OrderResult)
        assert result.order_id == "order-buy-1"
        assert result.status == OrderStatus.FILLED
        assert result.filled_quantity == pytest.approx(0.5)
        assert result.filled_price == pytest.approx(62000.0)

        mock_ex.create_order.assert_awaited_once_with(
            symbol="BTC/USDT",
            type="market",
            side="buy",
            amount=0.5,
            price=None,
            params={},
        )

    @pytest.mark.asyncio
    async def test_place_market_sell(self):
        """Market sell order uses side='sell'."""
        broker, mock_ex = _make_broker()

        mock_ex.create_order.return_value = {
            "id": "order-sell-1",
            "status": "closed",
            "filled": 1.0,
            "average": 3200.0,
        }

        order = _make_order(
            symbol="ETH/USDT",
            action=Action.SELL,
            order_type=OrderType.MARKET,
            quantity=1.0,
        )
        result = await broker.place_order(order)

        assert result.order_id == "order-sell-1"
        assert result.status == OrderStatus.FILLED

        call_kwargs = mock_ex.create_order.call_args
        assert call_kwargs.kwargs["side"] == "sell"
        assert call_kwargs.kwargs["symbol"] == "ETH/USDT"

    @pytest.mark.asyncio
    async def test_cancel_order_passes_symbol(self):
        """cancel_order resolves symbol from internal tracking."""
        broker, mock_ex = _make_broker()

        # Simulate an order that was previously placed and tracked
        broker._order_symbols["order-123"] = "BTC/USDT"

        await broker.cancel_order("order-123")

        mock_ex.cancel_order.assert_awaited_once_with("order-123", "BTC/USDT")
        # Symbol tracking should be cleaned up
        assert "order-123" not in broker._order_symbols

    @pytest.mark.asyncio
    async def test_cancel_order_with_explicit_symbol(self):
        """When symbol is passed explicitly, it takes priority."""
        broker, mock_ex = _make_broker()

        await broker.cancel_order("order-456", symbol="ETH/USDT")

        mock_ex.cancel_order.assert_awaited_once_with("order-456", "ETH/USDT")


# ---------------------------------------------------------------------------
# Tests: Bracket / OCO Orders
# ---------------------------------------------------------------------------

class TestCcxtBrokerBracket:
    """Bracket (SL + TP) and OCO pairing logic."""

    @pytest.mark.asyncio
    async def test_bracket_children_paired(self):
        """After placing a bracket buy, SL and TP child IDs have bidirectional OCO mapping."""
        broker, mock_ex = _make_broker()

        # Primary order fills immediately
        mock_ex.create_order.side_effect = [
            # Primary buy
            {"id": "parent-1", "status": "closed", "filled": 0.5, "average": 60000.0},
            # SL child
            {"id": "sl-child-1", "status": "open", "filled": 0.0, "average": 0.0},
            # TP child
            {"id": "tp-child-1", "status": "open", "filled": 0.0, "average": 0.0},
        ]

        order = _make_order(
            symbol="BTC/USDT",
            action=Action.BUY,
            order_type=OrderType.MARKET,
            quantity=0.5,
            stop_loss=55000.0,
            take_profit=70000.0,
        )

        result = await broker.place_order(order)

        assert result.order_id == "parent-1"
        assert result.status == OrderStatus.FILLED

        # Verify bracket children were registered
        assert "parent-1" in broker._bracket_children
        children = broker._bracket_children["parent-1"]
        assert len(children) == 2

        child_ids = [c[0] for c in children]
        assert "sl-child-1" in child_ids
        assert "tp-child-1" in child_ids

        # Verify OCO pairing is bidirectional
        assert broker._bracket_pairs.get("sl-child-1") == "tp-child-1"
        assert broker._bracket_pairs.get("tp-child-1") == "sl-child-1"

    @pytest.mark.asyncio
    async def test_check_bracket_orders_cancels_sibling(self):
        """When one bracket child fills, check_bracket_orders cancels the sibling."""
        broker, mock_ex = _make_broker()

        # Pre-populate bracket state as if a bracket order was already placed
        broker._bracket_children["parent-1"] = [
            ("sl-child-1", "BTC/USDT"),
            ("tp-child-1", "BTC/USDT"),
        ]
        broker._bracket_pairs["sl-child-1"] = "tp-child-1"
        broker._bracket_pairs["tp-child-1"] = "sl-child-1"
        broker._order_symbols["sl-child-1"] = "BTC/USDT"
        broker._order_symbols["tp-child-1"] = "BTC/USDT"

        # Simulate TP filling, SL still open
        async def mock_fetch_order(order_id, symbol=None):
            if order_id == "tp-child-1":
                return {"id": "tp-child-1", "status": "closed", "symbol": "BTC/USDT"}
            return {"id": "sl-child-1", "status": "open", "symbol": "BTC/USDT"}

        mock_ex.fetch_order = AsyncMock(side_effect=mock_fetch_order)
        mock_ex.cancel_order = AsyncMock()

        await broker.check_bracket_orders()

        # SL sibling should have been cancelled
        mock_ex.cancel_order.assert_awaited_once_with("sl-child-1", "BTC/USDT")

        # OCO pairs should be cleaned up
        assert "sl-child-1" not in broker._bracket_pairs
        assert "tp-child-1" not in broker._bracket_pairs

    @pytest.mark.asyncio
    async def test_bracket_not_placed_for_sell_orders(self):
        """Bracket children are NOT placed for sell orders (no short selling)."""
        broker, mock_ex = _make_broker()

        mock_ex.create_order.return_value = {
            "id": "sell-1", "status": "closed", "filled": 1.0, "average": 60000.0,
        }

        order = _make_order(
            symbol="BTC/USDT",
            action=Action.SELL,
            order_type=OrderType.MARKET,
            quantity=1.0,
            stop_loss=55000.0,
            take_profit=70000.0,
        )

        await broker.place_order(order)

        # Only the primary order should have been placed (no SL/TP children)
        assert mock_ex.create_order.await_count == 1
        assert len(broker._bracket_children) == 0

    @pytest.mark.asyncio
    async def test_bracket_no_children_when_no_sl_tp(self):
        """When order has no stop_loss or take_profit, no bracket children are created."""
        broker, mock_ex = _make_broker()

        mock_ex.create_order.return_value = {
            "id": "plain-1", "status": "closed", "filled": 0.5, "average": 60000.0,
        }

        order = _make_order(
            symbol="BTC/USDT",
            action=Action.BUY,
            order_type=OrderType.MARKET,
            quantity=0.5,
        )

        await broker.place_order(order)

        # Only one create_order call (the primary)
        assert mock_ex.create_order.await_count == 1
        assert len(broker._bracket_children) == 0


# ---------------------------------------------------------------------------
# Tests: _map_ccxt_status helper
# ---------------------------------------------------------------------------

class TestMapCcxtStatus:
    """Verify ccxt status string -> OrderStatus mapping."""

    def test_known_statuses(self):
        pytest.importorskip("ccxt")
        from mrmrktkt.execution.ccxt_broker import _map_ccxt_status

        assert _map_ccxt_status("open") == OrderStatus.SUBMITTED
        assert _map_ccxt_status("closed") == OrderStatus.FILLED
        assert _map_ccxt_status("canceled") == OrderStatus.CANCELLED
        assert _map_ccxt_status("cancelled") == OrderStatus.CANCELLED
        assert _map_ccxt_status("expired") == OrderStatus.CANCELLED
        assert _map_ccxt_status("rejected") == OrderStatus.REJECTED

    def test_unknown_status_returns_pending(self):
        pytest.importorskip("ccxt")
        from mrmrktkt.execution.ccxt_broker import _map_ccxt_status

        assert _map_ccxt_status("unknown_xyz") == OrderStatus.PENDING
        assert _map_ccxt_status("") == OrderStatus.PENDING


# ---------------------------------------------------------------------------
# Tests: _map_order_type helper
# ---------------------------------------------------------------------------

class TestMapOrderType:
    """Verify OrderType -> ccxt type string mapping."""

    def test_all_order_types(self):
        pytest.importorskip("ccxt")
        from mrmrktkt.execution.ccxt_broker import CcxtBroker

        assert CcxtBroker._map_order_type(OrderType.MARKET) == "market"
        assert CcxtBroker._map_order_type(OrderType.LIMIT) == "limit"
        assert CcxtBroker._map_order_type(OrderType.STOP) == "stop"
        assert CcxtBroker._map_order_type(OrderType.STOP_LIMIT) == "stop_limit"
