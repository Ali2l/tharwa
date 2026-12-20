"""Paper trading engine: simulated broker implementing the Broker protocol.

Market orders fill at bid/ask with configurable slippage. Limit orders
fill when price crosses. Stop orders trigger when price hits stop level.
Bracket orders (entry + SL + TP) are supported as linked child orders
with OCO (one-cancels-other) behavior.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AsyncIterator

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


@dataclass
class _PendingOrder:
    """Internal representation of a pending order."""

    order_id: str
    order: Order
    status: OrderStatus = OrderStatus.SUBMITTED
    parent_id: str | None = None  # for bracket child orders
    linked_ids: list[str] = field(default_factory=list)  # SL/TP linked orders


@dataclass
class _Position:
    """Internal position tracking."""

    symbol: str
    instrument: Instrument
    quantity: float
    avg_cost: float
    highest_price: float = 0.0  # Track highest price since entry for trailing stop
    trailing_atr: float = 0.0   # ATR at entry time, used for trailing distance


class PaperBroker:
    """Simulated broker for paper trading.

    Implements the Broker protocol with in-memory position tracking,
    configurable slippage, and bracket order support.

    Args:
        initial_balance: Starting cash balance (default $100,000).
        slippage_bps: Slippage in basis points (e.g., 5 = 0.05%).
    """

    def __init__(
        self,
        initial_balance: float = 100_000.0,
        slippage_bps: int = 5,
        state_file: Path | None = None,
    ) -> None:
        self._state_file = state_file
        self._initial_balance = initial_balance
        self._cash = initial_balance
        self._slippage_pct = slippage_bps / 10_000.0
        self._connected = False

        self._positions: dict[str, _Position] = {}  # symbol -> position
        self._pending_orders: dict[str, _PendingOrder] = {}  # order_id -> order
        self._order_history: dict[str, OrderResult] = {}
        self._quotes: dict[str, Quote] = {}  # symbol -> latest quote
        self._realized_pnl: float = 0.0

        # Trailing stop configuration
        self._trailing_stop_enabled = True
        self._trailing_atr_multiplier = 2.0  # Trail by 2x ATR

        # Quote staleness threshold — skip SL/TP evaluation for stale quotes
        self._quote_staleness_threshold = timedelta(minutes=15)

        # Load persisted state if available
        if state_file:
            self._load_state()

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        self._connected = True
        logger.info("Paper broker connected (balance: $%.2f)", self._cash)

    async def disconnect(self) -> None:
        self._connected = False
        logger.info("Paper broker disconnected")

    async def get_account(self) -> AccountInfo:
        unrealized = sum(
            self._unrealized_pnl(p) for p in self._positions.values()
        )
        net_liq = self._cash + sum(
            p.quantity * self._get_price(p.symbol)
            for p in self._positions.values()
        )
        return AccountInfo(
            account_id="PAPER-001",
            buying_power=self._cash,
            net_liquidation=net_liq,
            cash_balance=self._cash,
            unrealized_pnl=unrealized,
            realized_pnl=self._realized_pnl,
        )

    async def get_positions(self) -> list[PositionInfo]:
        result = []
        for p in self._positions.values():
            price = self._get_price(p.symbol)
            market_value = p.quantity * price
            unrealized = (price - p.avg_cost) * p.quantity
            result.append(PositionInfo(
                symbol=p.symbol,
                instrument=p.instrument,
                quantity=p.quantity,
                avg_cost=p.avg_cost,
                market_value=market_value,
                unrealized_pnl=unrealized,
            ))
        return result

    async def place_order(self, order: Order) -> OrderResult:
        order_id = f"PAPER-{uuid.uuid4().hex[:8].upper()}"

        if order.order_type == OrderType.MARKET:
            return self._fill_market_order(order_id, order)

        if order.order_type == OrderType.LIMIT:
            return self._submit_limit_order(order_id, order)

        if order.order_type == OrderType.STOP:
            return self._submit_stop_order(order_id, order)

        if order.order_type == OrderType.STOP_LIMIT:
            return self._submit_stop_order(order_id, order)

        return OrderResult(
            order_id=order_id,
            status=OrderStatus.REJECTED,
            message=f"Unsupported order type: {order.order_type}",
        )

    async def cancel_order(self, order_id: str) -> None:
        pending = self._pending_orders.get(order_id)
        if pending and pending.status == OrderStatus.SUBMITTED:
            pending.status = OrderStatus.CANCELLED
            # Cancel linked orders too
            for linked_id in pending.linked_ids:
                linked = self._pending_orders.get(linked_id)
                if linked:
                    linked.status = OrderStatus.CANCELLED
            logger.info("Cancelled order %s", order_id)
            self._save_state()

    async def modify_order(self, order_id: str, changes: dict) -> OrderResult:
        pending = self._pending_orders.get(order_id)
        if not pending or pending.status != OrderStatus.SUBMITTED:
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message="Order not found or not modifiable",
            )
        if "limit_price" in changes:
            pending.order = Order(
                symbol=pending.order.symbol,
                action=pending.order.action,
                instrument=pending.order.instrument,
                order_type=pending.order.order_type,
                quantity=pending.order.quantity,
                limit_price=changes["limit_price"],
                stop_price=pending.order.stop_price,
            )
        return OrderResult(
            order_id=order_id,
            status=OrderStatus.SUBMITTED,
            message="Order modified",
        )

    async def stream_prices(self, symbols: list[str]) -> AsyncIterator[Quote]:
        """Paper broker does not stream. Use update_quote() to feed prices."""
        # This is a no-op async iterator for paper mode
        return
        yield  # make it an async generator  # type: ignore[misc]

    # ------------------------------------------------------------------ #
    # State persistence
    # ------------------------------------------------------------------ #

    def _save_state(self) -> None:
        """Persist broker state to disk."""
        if not self._state_file:
            return
        try:
            state = {
                "cash": self._cash,
                "realized_pnl": self._realized_pnl,
                "positions": {
                    sym: {
                        "symbol": p.symbol,
                        "instrument": p.instrument.value,
                        "quantity": p.quantity,
                        "avg_cost": p.avg_cost,
                        "highest_price": p.highest_price,
                        "trailing_atr": p.trailing_atr,
                    }
                    for sym, p in self._positions.items()
                },
                "quotes": {
                    sym: {
                        "symbol": q.symbol,
                        "bid": q.bid,
                        "ask": q.ask,
                        "last": q.last,
                        "volume": q.volume,
                        "timestamp": q.timestamp.isoformat(),
                    }
                    for sym, q in self._quotes.items()
                },
                "pending_orders": {
                    oid: {
                        "order_id": po.order_id,
                        "status": po.status.value,
                        "parent_id": po.parent_id,
                        "linked_ids": po.linked_ids,
                        "order": {
                            "symbol": po.order.symbol,
                            "action": po.order.action.value,
                            "instrument": po.order.instrument.value,
                            "order_type": po.order.order_type.value,
                            "quantity": po.order.quantity,
                            "limit_price": po.order.limit_price,
                            "stop_price": po.order.stop_price,
                            "stop_loss": po.order.stop_loss,
                            "take_profit": po.order.take_profit,
                        },
                    }
                    for oid, po in self._pending_orders.items()
                    if po.status == OrderStatus.SUBMITTED
                },
            }
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps(state, indent=2))
        except Exception:
            logger.exception("Failed to save paper broker state")

    def _load_state(self) -> None:
        """Load persisted state from disk."""
        if not self._state_file or not self._state_file.exists():
            return
        try:
            state = json.loads(self._state_file.read_text())
            self._cash = state.get("cash", self._initial_balance)
            self._realized_pnl = state.get("realized_pnl", 0.0)

            for sym, p in state.get("positions", {}).items():
                self._positions[sym] = _Position(
                    symbol=p["symbol"],
                    instrument=Instrument(p.get("instrument", "stock")),
                    quantity=p["quantity"],
                    avg_cost=p["avg_cost"],
                    highest_price=p.get("highest_price", 0.0),
                    trailing_atr=p.get("trailing_atr", 0.0),
                )

            for sym, q in state.get("quotes", {}).items():
                self._quotes[sym] = Quote(
                    symbol=q["symbol"],
                    bid=q["bid"],
                    ask=q["ask"],
                    last=q["last"],
                    volume=q["volume"],
                    timestamp=datetime.fromisoformat(q["timestamp"]) if "timestamp" in q else datetime.min.replace(tzinfo=timezone.utc),
                )

            for oid, po in state.get("pending_orders", {}).items():
                o = po["order"]
                order = Order(
                    symbol=o["symbol"],
                    action=Action(o["action"]),
                    instrument=Instrument(o["instrument"]),
                    order_type=OrderType(o["order_type"]),
                    quantity=o["quantity"],
                    limit_price=o.get("limit_price"),
                    stop_price=o.get("stop_price"),
                    stop_loss=o.get("stop_loss"),
                    take_profit=o.get("take_profit"),
                )
                self._pending_orders[oid] = _PendingOrder(
                    order_id=po["order_id"],
                    order=order,
                    status=OrderStatus(po.get("status", "submitted")),
                    parent_id=po.get("parent_id"),
                    linked_ids=po.get("linked_ids", []),
                )

            pos_count = len(self._positions)
            pending_count = sum(
                1 for p in self._pending_orders.values()
                if p.status == OrderStatus.SUBMITTED
            )
            if pos_count > 0 or self._cash != self._initial_balance:
                logger.info(
                    "Paper broker state restored: $%.2f cash, %d positions,"
                    " %d pending orders, $%.2f realized P&L",
                    self._cash, pos_count, pending_count, self._realized_pnl,
                )
        except Exception:
            logger.exception("Failed to load paper broker state, starting fresh")

    # ------------------------------------------------------------------ #
    # Paper-specific methods
    # ------------------------------------------------------------------ #

    def update_quote(self, quote: Quote) -> None:
        """Feed a new quote into the paper broker."""
        self._quotes[quote.symbol] = quote

    def check_pending_orders(self) -> list[OrderResult]:
        """Check all pending orders against current quotes.

        Call this periodically (or after each quote update) to
        simulate limit/stop order fills. Skips symbols whose quote
        is older than the staleness threshold to avoid acting on
        stale data (e.g., when Yahoo is down).
        """
        self._reconcile_bracket_quantities()
        filled: list[OrderResult] = []
        now = datetime.now(timezone.utc)

        for order_id, pending in list(self._pending_orders.items()):
            if pending.status != OrderStatus.SUBMITTED:
                continue

            symbol = pending.order.symbol
            quote = self._quotes.get(symbol)
            if quote is None:
                continue

            # Skip stale quotes
            if quote.timestamp and (now - quote.timestamp) > self._quote_staleness_threshold:
                logger.warning(
                    "Skipping SL/TP check for %s: quote is stale (%s)",
                    symbol, quote.timestamp,
                )
                continue

            result = self._try_fill_pending(order_id, pending, quote)
            if result is not None:
                filled.append(result)
                # Cancel linked orders (OCO behavior)
                self._cancel_linked(pending)

        return filled

    def check_pending_orders_with_symbols(self) -> list[tuple[str, OrderResult]]:
        """Check pending orders and return (symbol, OrderResult) tuples.

        Same as check_pending_orders() but includes the symbol so callers
        can publish events without needing to parse order IDs. Skips
        symbols whose quote is older than the staleness threshold.
        """
        self._update_trailing_stops()
        self._reconcile_bracket_quantities()
        filled: list[tuple[str, OrderResult]] = []
        now = datetime.now(timezone.utc)

        for order_id, pending in list(self._pending_orders.items()):
            if pending.status != OrderStatus.SUBMITTED:
                continue

            symbol = pending.order.symbol
            quote = self._quotes.get(symbol)
            if quote is None:
                continue

            # Skip stale quotes
            if quote.timestamp and (now - quote.timestamp) > self._quote_staleness_threshold:
                logger.warning(
                    "Skipping SL/TP check for %s: quote is stale (%s)",
                    symbol, quote.timestamp,
                )
                continue

            result = self._try_fill_pending(order_id, pending, quote)
            if result is not None:
                filled.append((symbol, result))
                self._cancel_linked(pending)

        return filled

    def get_pending_orders(self) -> list[Order]:
        """Return all pending (unfilled) orders."""
        return [
            p.order for p in self._pending_orders.values()
            if p.status == OrderStatus.SUBMITTED
        ]

    def get_order_status(self, order_id: str) -> OrderStatus:
        """Get status of an order by ID."""
        pending = self._pending_orders.get(order_id)
        if pending:
            return pending.status
        result = self._order_history.get(order_id)
        if result:
            return result.status
        return OrderStatus.REJECTED

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    def _fill_market_order(
        self, order_id: str, order: Order
    ) -> OrderResult:
        quote = self._quotes.get(order.symbol)
        if quote is None:
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message=f"No quote available for {order.symbol}",
            )

        # Market buy fills at ask + slippage, sell at bid - slippage
        if order.action == Action.BUY:
            fill_price = round(quote.ask * (1 + self._slippage_pct), 4)
        else:
            fill_price = round(quote.bid * (1 - self._slippage_pct), 4)

        # Update positions and cash (may reject if insufficient funds)
        try:
            self._execute_fill(order, fill_price)
        except ValueError as e:
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message=str(e),
            )

        result = OrderResult(
            order_id=order_id,
            status=OrderStatus.FILLED,
            filled_quantity=order.quantity,
            filled_price=fill_price,
            message="Market order filled",
        )
        self._record_order_result(order_id, result)

        # Create bracket child orders if SL/TP specified
        if order.stop_loss is not None or order.take_profit is not None:
            self._create_bracket_orders(order_id, order)

        logger.info(
            "Paper fill: %s %s %g %s @ %.2f",
            order.action.value, order.symbol, order.quantity,
            order.order_type.value, fill_price,
        )

        return result

    def _submit_limit_order(
        self, order_id: str, order: Order
    ) -> OrderResult:
        """Submit a limit order (fills later when price crosses)."""
        self._pending_orders[order_id] = _PendingOrder(
            order_id=order_id, order=order
        )
        return OrderResult(
            order_id=order_id,
            status=OrderStatus.SUBMITTED,
            message="Limit order submitted",
        )

    def _submit_stop_order(
        self, order_id: str, order: Order
    ) -> OrderResult:
        """Submit a stop order (triggers when price hits stop)."""
        self._pending_orders[order_id] = _PendingOrder(
            order_id=order_id, order=order
        )
        return OrderResult(
            order_id=order_id,
            status=OrderStatus.SUBMITTED,
            message="Stop order submitted",
        )

    def _try_fill_pending(
        self,
        order_id: str,
        pending: _PendingOrder,
        quote: Quote,
    ) -> OrderResult | None:
        """Try to fill a pending order against a quote."""
        order = pending.order

        if order.order_type == OrderType.LIMIT:
            if order.action == Action.BUY and order.limit_price is not None:
                # Fill when last price crosses down to limit level
                if quote.last <= order.limit_price:
                    fill_price = order.limit_price
                    return self._complete_pending(
                        order_id, pending, fill_price
                    )
            elif order.action == Action.SELL and order.limit_price is not None:
                # Fill when last price crosses up to limit level
                if quote.last >= order.limit_price:
                    fill_price = order.limit_price
                    return self._complete_pending(
                        order_id, pending, fill_price
                    )

        elif order.order_type in (OrderType.STOP, OrderType.STOP_LIMIT):
            if order.action == Action.SELL and order.stop_price is not None:
                if quote.last <= order.stop_price:
                    # Stop triggered, fill at bid - slippage
                    fill_price = round(
                        quote.bid * (1 - self._slippage_pct), 4
                    )
                    return self._complete_pending(
                        order_id, pending, fill_price
                    )
            elif order.action == Action.BUY and order.stop_price is not None:
                if quote.last >= order.stop_price:
                    fill_price = round(
                        quote.ask * (1 + self._slippage_pct), 4
                    )
                    return self._complete_pending(
                        order_id, pending, fill_price
                    )

        return None

    def _complete_pending(
        self,
        order_id: str,
        pending: _PendingOrder,
        fill_price: float,
    ) -> OrderResult | None:
        """Fill a pending order. Returns None if insufficient funds."""
        try:
            self._execute_fill(pending.order, fill_price)
        except ValueError as e:
            logger.warning(
                "Pending order %s rejected: %s", order_id, e,
            )
            pending.status = OrderStatus.REJECTED
            return None

        pending.status = OrderStatus.FILLED

        result = OrderResult(
            order_id=order_id,
            status=OrderStatus.FILLED,
            filled_quantity=pending.order.quantity,
            filled_price=fill_price,
            message=f"{pending.order.order_type.value} order filled",
        )
        self._record_order_result(order_id, result)

        # Create bracket child orders for filled BUY orders with SL/TP
        if pending.order.action == Action.BUY and (
            pending.order.stop_loss is not None
            or pending.order.take_profit is not None
        ):
            self._create_bracket_orders(order_id, pending.order)

        logger.info(
            "Paper fill (pending): %s %s %g @ %.2f",
            pending.order.action.value, pending.order.symbol,
            pending.order.quantity, fill_price,
        )
        return result

    def _execute_fill(self, order: Order, fill_price: float) -> None:
        """Update positions and cash for a filled order.

        Raises ValueError if a BUY order exceeds available cash.
        """
        cost = fill_price * order.quantity

        if order.action == Action.BUY:
            if self._cash < cost:
                raise ValueError(
                    f"Insufficient cash: need ${cost:,.2f}, have ${self._cash:,.2f}"
                )
            self._cash -= cost
            pos = self._positions.get(order.symbol)
            if pos:
                # Average up/down
                total_qty = pos.quantity + order.quantity
                total_cost = (pos.avg_cost * pos.quantity) + cost
                pos.avg_cost = total_cost / total_qty
                pos.quantity = total_qty
                # Update highest_price if not yet set
                if pos.highest_price == 0:
                    pos.highest_price = fill_price
            else:
                self._positions[order.symbol] = _Position(
                    symbol=order.symbol,
                    instrument=order.instrument,
                    quantity=order.quantity,
                    avg_cost=fill_price,
                    highest_price=fill_price,
                )
        else:  # SELL
            pos = self._positions.get(order.symbol)
            if pos:
                # Clamp sell qty to held quantity to prevent negative positions
                sell_qty = min(order.quantity, pos.quantity)
                if sell_qty < order.quantity:
                    logger.warning(
                        "Clamped sell qty from %g to %g for %s",
                        order.quantity, sell_qty, order.symbol,
                    )
                    # Update order quantity so OrderResult reflects actual filled amount
                    order.quantity = sell_qty
                cost = fill_price * sell_qty
                self._cash += cost
                self._realized_pnl += (fill_price - pos.avg_cost) * sell_qty
                pos.quantity -= sell_qty
                if pos.quantity <= 0:
                    del self._positions[order.symbol]
            else:
                # No position to sell — log warning but don't corrupt cash
                logger.warning(
                    "SELL fill for %s but no position held — ignoring",
                    order.symbol,
                )

        # Persist state after every fill
        self._save_state()

    def _create_bracket_orders(
        self, parent_id: str, parent_order: Order
    ) -> None:
        """Create SL and TP child orders for a bracket."""
        # Derive fill price from history to seed trailing stop ATR
        parent_result = self._order_history.get(parent_id)
        fill_price = parent_result.filled_price if parent_result else 0.0

        child_ids: list[str] = []

        if parent_order.stop_loss is not None:
            sl_id = f"PAPER-SL-{uuid.uuid4().hex[:8].upper()}"
            sl_order = Order(
                symbol=parent_order.symbol,
                action=Action.SELL,
                instrument=parent_order.instrument,
                order_type=OrderType.STOP,
                quantity=parent_order.quantity,
                stop_price=parent_order.stop_loss,
            )
            self._pending_orders[sl_id] = _PendingOrder(
                order_id=sl_id,
                order=sl_order,
                parent_id=parent_id,
            )
            child_ids.append(sl_id)

            # Seed trailing stop info on the position
            if fill_price > 0 and parent_order.action == Action.BUY:
                pos = self._positions.get(parent_order.symbol)
                if pos:
                    sl_distance = fill_price - parent_order.stop_loss
                    if self._trailing_atr_multiplier > 0 and sl_distance > 0:
                        pos.trailing_atr = sl_distance / self._trailing_atr_multiplier
                    if pos.highest_price == 0:
                        pos.highest_price = fill_price

        if parent_order.take_profit is not None:
            tp_id = f"PAPER-TP-{uuid.uuid4().hex[:8].upper()}"
            tp_order = Order(
                symbol=parent_order.symbol,
                action=Action.SELL,
                instrument=parent_order.instrument,
                order_type=OrderType.LIMIT,
                quantity=parent_order.quantity,
                limit_price=parent_order.take_profit,
            )
            self._pending_orders[tp_id] = _PendingOrder(
                order_id=tp_id,
                order=tp_order,
                parent_id=parent_id,
            )
            child_ids.append(tp_id)

        # Link the child orders to each other (OCO)
        for cid in child_ids:
            self._pending_orders[cid].linked_ids = [
                x for x in child_ids if x != cid
            ]

    def _update_trailing_stops(self) -> None:
        """Update trailing stops based on highest price since entry.

        Called at the start of each check_pending_orders_with_symbols()
        cycle. For each position that has trailing ATR info, if the current
        price exceeds the recorded highest price we ratchet the linked SL
        order's stop_price upward (never downward).
        """
        if not self._trailing_stop_enabled:
            return

        for symbol, pos in self._positions.items():
            if pos.trailing_atr <= 0:
                continue  # No trailing info seeded — skip

            current_price = self._get_price(symbol)
            if current_price <= 0:
                continue

            # Only ratchet when price makes a new high
            if current_price <= pos.highest_price:
                continue

            pos.highest_price = current_price

            # New trailing stop level = highest - (ATR * multiplier)
            new_stop = round(
                pos.highest_price - pos.trailing_atr * self._trailing_atr_multiplier,
                2,
            )

            # Find the active SL pending order for this symbol and move it up
            for pending in self._pending_orders.values():
                if (
                    pending.order.symbol == symbol
                    and pending.order.order_type in (OrderType.STOP, OrderType.STOP_LIMIT)
                    and pending.order.action == Action.SELL
                    and pending.status == OrderStatus.SUBMITTED
                ):
                    old_stop = pending.order.stop_price
                    if old_stop is not None and new_stop > old_stop:
                        pending.order.stop_price = new_stop
                        logger.info(
                            "Trailing stop updated: %s %.2f -> %.2f (highest: %.2f)",
                            symbol, old_stop, new_stop, pos.highest_price,
                        )
                    break

    def _reconcile_bracket_quantities(self) -> None:
        """Reconcile bracket order quantities with actual position sizes.

        When a position is reduced (partial sell, reconciliation, etc.) the
        SL/TP bracket orders still carry the original quantity.  This
        method adjusts them to match the current position, or cancels them
        entirely if the position no longer exists.
        """
        for order_id, pending in list(self._pending_orders.items()):
            if pending.status != OrderStatus.SUBMITTED:
                continue
            # Only reconcile bracket children (SL/TP orders with a parent)
            if pending.parent_id is None:
                continue
            if pending.order.action != Action.SELL:
                continue

            symbol = pending.order.symbol
            pos = self._positions.get(symbol)

            if pos is None or pos.quantity <= 0:
                # Position closed — cancel the orphaned bracket order
                pending.status = OrderStatus.CANCELLED
                logger.info(
                    "Cancelled orphaned bracket order %s for %s (position closed)",
                    order_id, symbol,
                )
                continue

            if pending.order.quantity != pos.quantity:
                old_qty = pending.order.quantity
                pending.order.quantity = pos.quantity
                logger.info(
                    "Reconciled bracket order %s for %s: qty %g -> %g",
                    order_id, symbol, old_qty, pos.quantity,
                )

    def _cancel_linked(self, pending: _PendingOrder) -> None:
        """Cancel linked orders (OCO behavior)."""
        for linked_id in pending.linked_ids:
            linked = self._pending_orders.get(linked_id)
            if linked and linked.status == OrderStatus.SUBMITTED:
                linked.status = OrderStatus.CANCELLED
                logger.info(
                    "Cancelled linked order %s (OCO)", linked_id
                )

    def _get_price(self, symbol: str) -> float:
        """Get latest price for a symbol."""
        quote = self._quotes.get(symbol)
        if quote:
            return quote.last
        return 0.0

    def _unrealized_pnl(self, pos: _Position) -> float:
        price = self._get_price(pos.symbol)
        return (price - pos.avg_cost) * pos.quantity

    def _record_order_result(self, order_id: str, result: OrderResult) -> None:
        """Store an order result, capping history at 1000 entries."""
        self._order_history[order_id] = result
        if len(self._order_history) > 1000:
            excess = len(self._order_history) - 1000
            for key in list(self._order_history.keys())[:excess]:
                del self._order_history[key]
