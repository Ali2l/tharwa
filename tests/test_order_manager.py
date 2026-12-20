"""Tests for the OrderManager lifecycle: validate -> place -> fill."""
import pytest
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from mrmrktkt.core.config import ExecutionConfig, RiskConfig
from mrmrktkt.core.event_bus import EventBus, Event
from mrmrktkt.data.base import Quote
from mrmrktkt.execution.base import (
    AccountInfo,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
)
from mrmrktkt.execution.paper import PaperBroker
from mrmrktkt.execution.manager import (
    OrderManager,
    OrderPlacedEvent,
    OrderFilledEvent,
    PositionUpdateEvent,
    ValidationError,
)
from mrmrktkt.strategy.signals import Action, Instrument, TradeSignal


@pytest.fixture
def event_bus() -> EventBus:
    return EventBus()


@pytest.fixture
def broker() -> PaperBroker:
    b = PaperBroker(initial_balance=100_000.0)
    return b


@pytest.fixture
def manager(event_bus: EventBus, broker: PaperBroker) -> OrderManager:
    return OrderManager(
        broker=broker,
        event_bus=event_bus,
        execution_config=ExecutionConfig(mode="paper"),
        risk_config=RiskConfig(),
    )


def _sample_signal() -> TradeSignal:
    return TradeSignal(
        symbol="AAPL",
        action=Action.BUY,
        instrument=Instrument.STOCK,
        conviction=0.8,
        entry_price=195.0,
        stop_loss=191.0,
        take_profit=203.0,
        position_size=100,
        reason="Strong buy signal",
        triggered_by=["technical"],
    )


async def test_execute_signal_places_order(manager: OrderManager, broker: PaperBroker):
    """Execute a trade signal -> places order and returns fill."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    signal = _sample_signal()
    result = await manager.execute_signal(signal)

    assert result is not None
    assert result.status == OrderStatus.FILLED
    assert result.filled_quantity == 100


async def test_execute_signal_publishes_events(
    manager: OrderManager, broker: PaperBroker, event_bus: EventBus
):
    """Execute signal -> publishes OrderPlaced and OrderFilled events."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    placed_events: list[OrderPlacedEvent] = []
    filled_events: list[OrderFilledEvent] = []

    async def on_placed(e: OrderPlacedEvent):
        placed_events.append(e)

    async def on_filled(e: OrderFilledEvent):
        filled_events.append(e)

    event_bus.subscribe(OrderPlacedEvent, on_placed)
    event_bus.subscribe(OrderFilledEvent, on_filled)

    signal = _sample_signal()
    await manager.execute_signal(signal)

    assert len(placed_events) == 1
    assert placed_events[0].symbol == "AAPL"
    assert len(filled_events) == 1
    assert filled_events[0].symbol == "AAPL"
    assert filled_events[0].filled_price > 0


async def test_validate_max_positions(event_bus: EventBus, broker: PaperBroker):
    """Reject if at max positions."""
    manager = OrderManager(
        broker=broker,
        event_bus=event_bus,
        execution_config=ExecutionConfig(mode="paper"),
        risk_config=RiskConfig(max_positions=10),
    )
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    # Fill up positions
    for i in range(10):
        sym = f"SYM{i:03d}"
        broker.update_quote(Quote(
            symbol=sym, bid=10.0, ask=10.10,
            last=10.05, volume=1000,
        ))
        signal = TradeSignal(
            symbol=sym, action=Action.BUY,
            instrument=Instrument.STOCK, conviction=0.8,
            entry_price=10.0, stop_loss=9.0, take_profit=12.0,
            position_size=10, reason="fill up",
            triggered_by=["test"],
        )
        await manager.execute_signal(signal)

    # 11th should fail
    signal = _sample_signal()
    result = await manager.execute_signal(signal)
    assert result is None


async def test_validate_buying_power(manager: OrderManager, broker: PaperBroker):
    """Reject if insufficient buying power."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="BRK.A", bid=600_000.0, ask=600_100.0,
        last=600_050.0, volume=10,
    ))

    signal = TradeSignal(
        symbol="BRK.A", action=Action.BUY,
        instrument=Instrument.STOCK, conviction=0.8,
        entry_price=600_000.0, stop_loss=590_000.0,
        take_profit=620_000.0, position_size=1,
        reason="Too expensive",
        triggered_by=["test"],
    )
    result = await manager.execute_signal(signal)
    assert result is None


async def test_validate_rejects_cost_above_cash(
    manager: OrderManager, broker: PaperBroker, monkeypatch: pytest.MonkeyPatch,
):
    """Margin buying power cannot fund an entry beyond cash on hand."""
    monkeypatch.setattr(broker, "get_account", AsyncMock(return_value=AccountInfo(
        account_id="margin", buying_power=100_000.0,
        net_liquidation=25_000.0, cash_balance=10_000.0,
    )))

    with pytest.raises(ValidationError, match="Insufficient cash"):
        await manager._validate(_sample_signal())  # 100 x $195 = $19,500


async def test_training_wheels_mode(event_bus: EventBus, broker: PaperBroker):
    """Training wheels mode sets a delay flag on the order."""
    mgr = OrderManager(
        broker=broker,
        event_bus=event_bus,
        execution_config=ExecutionConfig(
            mode="live",
            live_training_wheels=True,
            training_wheel_count=10,
        ),
        risk_config=RiskConfig(),
    )
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    signal = _sample_signal()
    # In training wheels mode, execute_signal should still work
    # but the training_wheel flag is tracked internally
    assert mgr.training_wheels_active is True
    result = await mgr.execute_signal(signal)
    assert result is not None
    assert mgr.training_wheel_trades_remaining == 9


async def test_position_update_event(
    manager: OrderManager, broker: PaperBroker, event_bus: EventBus
):
    """After fill, a PositionUpdateEvent is published."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    position_events: list[PositionUpdateEvent] = []

    async def on_position(e: PositionUpdateEvent):
        position_events.append(e)

    event_bus.subscribe(PositionUpdateEvent, on_position)

    signal = _sample_signal()
    await manager.execute_signal(signal)

    assert len(position_events) == 1
    assert position_events[0].symbol == "AAPL"
    assert position_events[0].quantity == 100
