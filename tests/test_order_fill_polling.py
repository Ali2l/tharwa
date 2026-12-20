"""Tests for the OrderManager._poll_for_fill() method.

Covers the async-fill flow where a broker (e.g. Alpaca) returns SUBMITTED
on place_order and fills asynchronously. Tests verify:
- Polling detects fill within timeout
- Timeout returns initial SUBMITTED result
- Instant fills skip polling entirely
- Brokers without get_order_by_id return initial result unchanged
- Filled orders publish the correct events
- CANCELLED/REJECTED orders during polling stop the loop early
"""
import pytest

from mrmrktkt.execution.base import AccountInfo, OrderResult, OrderStatus
from mrmrktkt.execution.manager import (
    OrderFilledEvent,
    OrderManager,
    PositionUpdateEvent,
)
from mrmrktkt.strategy.signals import Action, Instrument, TradeSignal
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.core.config import ExecutionConfig, RiskConfig


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class MockBroker:
    """Mock broker that simulates Alpaca's async fill behaviour.

    place_order() always returns SUBMITTED.  get_order_by_id() returns
    FILLED once self._poll_count >= fill_after_polls.
    """

    def __init__(self, fill_after_polls: int = 2):
        self.connected = True
        self.fill_after_polls = fill_after_polls
        self._poll_count = 0
        self._placed_orders: dict = {}

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        pass

    async def get_account(self) -> AccountInfo:
        return AccountInfo(
            account_id="test",
            buying_power=100_000.0,
            net_liquidation=100_000.0,
            cash_balance=100_000.0,
        )

    async def get_positions(self) -> list:
        return []

    async def place_order(self, order) -> OrderResult:
        order_id = f"TEST-{order.symbol}"
        self._placed_orders[order_id] = order
        return OrderResult(
            order_id=order_id,
            status=OrderStatus.SUBMITTED,
            filled_quantity=0,
            filled_price=0.0,
            message="Order submitted",
        )

    async def cancel_order(self, order_id: str) -> None:
        pass

    async def modify_order(self, order_id: str, changes: dict) -> OrderResult:
        return OrderResult(order_id=order_id, status=OrderStatus.SUBMITTED)

    async def stream_prices(self, symbols):
        return
        yield  # make it an async generator

    async def get_order_by_id(self, order_id: str) -> OrderResult:
        """Returns FILLED once poll count reaches fill_after_polls."""
        self._poll_count += 1
        if self._poll_count >= self.fill_after_polls:
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.FILLED,
                filled_quantity=100.0,
                filled_price=50.0,
            )
        return OrderResult(
            order_id=order_id,
            status=OrderStatus.SUBMITTED,
        )


def _make_signal(
    symbol: str = "TEST",
    action: Action = Action.BUY,
    price: float = 50.0,
    size: float = 100.0,
) -> TradeSignal:
    return TradeSignal(
        symbol=symbol,
        action=action,
        instrument=Instrument.STOCK,
        entry_price=price,
        position_size=size,
        stop_loss=45.0,
        take_profit=55.0,
        conviction=0.7,
        score=0.65,
        reason="test signal",
    )


# ---------------------------------------------------------------------------
# Test 1: polling detects fill
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_poll_detects_fill():
    """Order submitted then filled after 2 polls."""
    broker = MockBroker(fill_after_polls=2)
    bus = EventBus()
    manager = OrderManager(broker, bus, ExecutionConfig(), RiskConfig())

    signal = _make_signal()
    result = await manager.execute_signal(signal)

    assert result is not None
    assert result.status == OrderStatus.FILLED
    assert result.filled_quantity == 100.0
    assert result.filled_price == 50.0


# ---------------------------------------------------------------------------
# Test 2: timeout returns SUBMITTED when fill never arrives
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_poll_timeout_returns_submitted():
    """If the fill never arrives, return the original SUBMITTED result."""
    broker = MockBroker(fill_after_polls=999)  # effectively never fills
    bus = EventBus()
    manager = OrderManager(broker, bus, ExecutionConfig(), RiskConfig())

    initial = OrderResult(order_id="TEST-1", status=OrderStatus.SUBMITTED)
    result = await manager._poll_for_fill(initial, timeout=0.5, interval=0.2)

    assert result.status == OrderStatus.SUBMITTED


# ---------------------------------------------------------------------------
# Test 3: instant fill skips polling
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_instant_fill_skips_polling():
    """A PaperBroker-style instant fill should skip polling entirely."""

    class InstantFillBroker(MockBroker):
        async def place_order(self, order) -> OrderResult:
            return OrderResult(
                order_id="INSTANT-1",
                status=OrderStatus.FILLED,
                filled_quantity=100.0,
                filled_price=50.0,
            )

    broker = InstantFillBroker()
    bus = EventBus()
    manager = OrderManager(broker, bus, ExecutionConfig(), RiskConfig())

    signal = _make_signal()
    result = await manager.execute_signal(signal)

    assert result is not None
    assert result.status == OrderStatus.FILLED
    # Polling never triggered — poll_count should still be 0
    assert broker._poll_count == 0


# ---------------------------------------------------------------------------
# Test 4: broker without get_order_by_id returns initial result unchanged
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_no_get_order_by_id_skips_polling():
    """Broker that lacks get_order_by_id must return initial result unchanged."""

    class NoPollBroker:
        connected = True

        async def connect(self) -> None:
            pass

        async def disconnect(self) -> None:
            pass

        async def get_account(self) -> AccountInfo:
            return AccountInfo(
                account_id="t",
                buying_power=100_000.0,
                net_liquidation=100_000.0,
                cash_balance=100_000.0,
            )

        async def get_positions(self) -> list:
            return []

        async def place_order(self, order) -> OrderResult:
            return OrderResult(order_id="NP-1", status=OrderStatus.SUBMITTED)

        async def cancel_order(self, oid: str) -> None:
            pass

        async def modify_order(self, oid: str, c: dict) -> OrderResult:
            return OrderResult(order_id=oid, status=OrderStatus.SUBMITTED)

        async def stream_prices(self, s):
            return
            yield

    broker = NoPollBroker()
    bus = EventBus()
    manager = OrderManager(broker, bus, ExecutionConfig(), RiskConfig())

    initial = OrderResult(order_id="NP-1", status=OrderStatus.SUBMITTED)
    result = await manager._poll_for_fill(initial, timeout=1.0, interval=0.3)

    assert result.status == OrderStatus.SUBMITTED
    assert result.order_id == "NP-1"


# ---------------------------------------------------------------------------
# Test 5: filled order publishes the right events
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_fill_publishes_events():
    """A successfully filled order must publish OrderFilledEvent and PositionUpdateEvent."""
    broker = MockBroker(fill_after_polls=1)  # fills on very first poll
    bus = EventBus()

    filled_events: list[OrderFilledEvent] = []
    position_events: list[PositionUpdateEvent] = []

    async def on_fill(event: OrderFilledEvent) -> None:
        filled_events.append(event)

    async def on_position(event: PositionUpdateEvent) -> None:
        position_events.append(event)

    bus.subscribe(OrderFilledEvent, on_fill)
    bus.subscribe(PositionUpdateEvent, on_position)

    manager = OrderManager(broker, bus, ExecutionConfig(), RiskConfig())
    signal = _make_signal()
    result = await manager.execute_signal(signal)

    assert result is not None
    assert result.status == OrderStatus.FILLED

    assert len(filled_events) == 1
    assert filled_events[0].symbol == "TEST"
    assert filled_events[0].filled_quantity == 100.0
    assert filled_events[0].filled_price == 50.0

    assert len(position_events) == 1
    assert position_events[0].symbol == "TEST"
    assert position_events[0].action == "opened"


# ---------------------------------------------------------------------------
# Test 6: CANCELLED order during polling stops the loop early
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_rejected_during_polling():
    """An order cancelled/rejected mid-poll should stop the loop immediately."""

    class CancelledBroker(MockBroker):
        async def get_order_by_id(self, order_id: str) -> OrderResult:
            self._poll_count += 1
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.CANCELLED,
            )

    broker = CancelledBroker()
    bus = EventBus()
    manager = OrderManager(broker, bus, ExecutionConfig(), RiskConfig())

    initial = OrderResult(order_id="C-1", status=OrderStatus.SUBMITTED)
    result = await manager._poll_for_fill(initial, timeout=5.0, interval=0.1)

    assert result.status == OrderStatus.CANCELLED
    # The loop exits after the first poll that returns a terminal status
    assert broker._poll_count == 1
