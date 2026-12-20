"""Tests for SSE live update bridge."""
import asyncio
import json

import pytest

from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.execution.manager import OrderFilledEvent, PositionUpdateEvent


# ---------------------------------------------------------------------------
# SSEBridge unit tests
# ---------------------------------------------------------------------------


@pytest.fixture
def event_bus():
    return EventBus()


@pytest.mark.asyncio
async def test_ssbridge_creation(event_bus):
    """SSEBridge can be created and starts with empty queue."""
    from mrmrktkt.dashboard.sse import SSEBridge

    bridge = SSEBridge(event_bus)
    bridge.subscribe()
    assert bridge.empty()


@pytest.mark.asyncio
async def test_sse_bridge_publishes_events(event_bus):
    """SSEBridge converts event bus events to SSE data with correct format."""
    from mrmrktkt.dashboard.sse import SSEBridge

    bridge = SSEBridge(event_bus)
    bridge.subscribe()

    await event_bus.publish(OrderFilledEvent(
        symbol="AAPL",
        action="buy",
        order_id="test-001",
        filled_quantity=10,
        filled_price=195.50,
    ))

    assert not bridge.empty()
    data = await bridge.get()

    # SSE item must have a "data" key with JSON string
    assert "data" in data
    parsed = json.loads(data["data"])
    assert parsed["symbol"] == "AAPL"
    assert parsed["type"] == "OrderFilledEvent"


@pytest.mark.asyncio
async def test_sse_format_is_correct(event_bus):
    """SSE data field is a JSON string matching the event fields."""
    from mrmrktkt.dashboard.sse import SSEBridge

    bridge = SSEBridge(event_bus)
    bridge.subscribe()

    await event_bus.publish(OrderFilledEvent(
        symbol="MSFT",
        action="sell",
        order_id="ord-999",
        filled_quantity=5,
        filled_price=420.00,
    ))

    item = await bridge.get()
    # "data" must be valid JSON (can be decoded without error)
    payload = json.loads(item["data"])
    # Required fields present
    assert payload["type"] == "OrderFilledEvent"
    assert payload["symbol"] == "MSFT"
    assert payload["filled_price"] == 420.00
    assert "timestamp" in payload


@pytest.mark.asyncio
async def test_multiple_clients_each_receive_event(event_bus):
    """Each SSEBridge instance (one per client) receives the published event."""
    from mrmrktkt.dashboard.sse import SSEBridge

    bridge1 = SSEBridge(event_bus)
    bridge2 = SSEBridge(event_bus)
    bridge1.subscribe()
    bridge2.subscribe()

    await event_bus.publish(PositionUpdateEvent(
        symbol="TSLA",
        action="opened",
        quantity=5,
        avg_cost=245.00,
    ))

    # Both bridges should have received the event
    assert not bridge1.empty()
    assert not bridge2.empty()

    data1 = await bridge1.get()
    data2 = await bridge2.get()

    parsed1 = json.loads(data1["data"])
    parsed2 = json.loads(data2["data"])

    assert parsed1["symbol"] == "TSLA"
    assert parsed2["symbol"] == "TSLA"
    assert parsed1["type"] == "PositionUpdateEvent"
    assert parsed2["type"] == "PositionUpdateEvent"


@pytest.mark.asyncio
async def test_client_removal_stops_receiving_events(event_bus):
    """After unsubscribe(), the bridge no longer queues events."""
    from mrmrktkt.dashboard.sse import SSEBridge

    bridge = SSEBridge(event_bus)
    bridge.subscribe()

    # Remove the client before the event is published
    bridge.unsubscribe()

    await event_bus.publish(OrderFilledEvent(
        symbol="GOOG",
        action="buy",
        order_id="ord-007",
        filled_quantity=2,
        filled_price=175.00,
    ))

    # Bridge should NOT have received the event
    assert bridge.empty()


@pytest.mark.asyncio
async def test_sse_bridge_position_update(event_bus):
    """SSEBridge handles PositionUpdateEvent correctly."""
    from mrmrktkt.dashboard.sse import SSEBridge

    bridge = SSEBridge(event_bus)
    bridge.subscribe()

    await event_bus.publish(PositionUpdateEvent(
        symbol="TSLA",
        action="opened",
        quantity=5,
        avg_cost=245.00,
    ))

    assert not bridge.empty()
    data = await bridge.get()
    parsed = json.loads(data["data"])
    assert parsed["symbol"] == "TSLA"
    assert parsed["type"] == "PositionUpdateEvent"


@pytest.mark.asyncio
async def test_sse_bridge_empty_when_no_events(event_bus):
    """SSEBridge queue is empty before any events."""
    from mrmrktkt.dashboard.sse import SSEBridge

    bridge = SSEBridge(event_bus)
    bridge.subscribe()
    assert bridge.empty()
