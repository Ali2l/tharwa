# tests/test_event_bus.py
import asyncio
from dataclasses import dataclass

import pytest

from mrmrktkt.core.event_bus import EventBus, Event


@dataclass
class MockPriceUpdate(Event):
    symbol: str
    price: float


@dataclass
class MockNewsEvent(Event):
    headline: str
    source: str


async def test_subscribe_and_publish():
    bus = EventBus()
    received = []

    async def handler(event: MockPriceUpdate):
        received.append(event)

    bus.subscribe(MockPriceUpdate, handler)
    await bus.publish(MockPriceUpdate(symbol="AAPL", price=195.0))

    assert len(received) == 1
    assert received[0].symbol == "AAPL"
    assert received[0].price == 195.0


async def test_multiple_subscribers():
    bus = EventBus()
    received_a = []
    received_b = []

    async def handler_a(event: MockPriceUpdate):
        received_a.append(event)

    async def handler_b(event: MockPriceUpdate):
        received_b.append(event)

    bus.subscribe(MockPriceUpdate, handler_a)
    bus.subscribe(MockPriceUpdate, handler_b)
    await bus.publish(MockPriceUpdate(symbol="MSFT", price=410.0))

    assert len(received_a) == 1
    assert len(received_b) == 1


async def test_different_event_types_isolated():
    bus = EventBus()
    price_events = []
    news_events = []

    async def price_handler(event: MockPriceUpdate):
        price_events.append(event)

    async def news_handler(event: MockNewsEvent):
        news_events.append(event)

    bus.subscribe(MockPriceUpdate, price_handler)
    bus.subscribe(MockNewsEvent, news_handler)

    await bus.publish(MockPriceUpdate(symbol="AAPL", price=195.0))
    await bus.publish(MockNewsEvent(headline="Fed raises rates", source="Reuters"))

    assert len(price_events) == 1
    assert len(news_events) == 1


async def test_unsubscribe():
    bus = EventBus()
    received = []

    async def handler(event: MockPriceUpdate):
        received.append(event)

    bus.subscribe(MockPriceUpdate, handler)
    await bus.publish(MockPriceUpdate(symbol="AAPL", price=195.0))
    assert len(received) == 1

    bus.unsubscribe(MockPriceUpdate, handler)
    await bus.publish(MockPriceUpdate(symbol="AAPL", price=196.0))
    assert len(received) == 1  # no new event received


async def test_no_subscribers_does_not_error():
    bus = EventBus()
    await bus.publish(MockPriceUpdate(symbol="AAPL", price=195.0))
    # should not raise


async def test_handler_error_does_not_break_other_handlers():
    bus = EventBus()
    received = []

    async def bad_handler(event: MockPriceUpdate):
        raise ValueError("boom")

    async def good_handler(event: MockPriceUpdate):
        received.append(event)

    bus.subscribe(MockPriceUpdate, bad_handler)
    bus.subscribe(MockPriceUpdate, good_handler)
    await bus.publish(MockPriceUpdate(symbol="AAPL", price=195.0))

    assert len(received) == 1  # good handler still ran


async def test_event_history():
    bus = EventBus()
    await bus.publish(MockPriceUpdate(symbol="AAPL", price=195.0))
    await bus.publish(MockPriceUpdate(symbol="MSFT", price=410.0))

    history = bus.get_history(MockPriceUpdate)
    assert len(history) == 2
    assert history[0].symbol == "AAPL"
    assert history[1].symbol == "MSFT"
