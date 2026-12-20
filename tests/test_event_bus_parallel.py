"""Tests for EventBus parallel handler execution.

Covers:
- Bug #34: Handlers run concurrently via asyncio.gather (not sequentially)
- Exception isolation: one handler failing does not block others
- Result isolation: each handler receives the event independently
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import pytest

from mrmrktkt.core.event_bus import Event, EventBus


@dataclass
class _TestEvent(Event):
    """Simple event for testing."""
    value: int = 0


@pytest.mark.asyncio
class TestParallelHandlerExecution:
    """EventBus.publish() should run all handlers concurrently via gather."""

    async def test_handlers_run_in_parallel(self):
        """Two handlers each sleeping 0.1s should complete in < 0.15s total,
        proving they run concurrently rather than sequentially (which would
        take >= 0.2s).
        """
        bus = EventBus()
        results: list[str] = []

        async def slow_handler_a(event: _TestEvent) -> None:
            await asyncio.sleep(0.1)
            results.append("a")

        async def slow_handler_b(event: _TestEvent) -> None:
            await asyncio.sleep(0.1)
            results.append("b")

        bus.subscribe(_TestEvent, slow_handler_a)
        bus.subscribe(_TestEvent, slow_handler_b)

        start = time.monotonic()
        await bus.publish(_TestEvent(value=1))
        elapsed = time.monotonic() - start

        assert len(results) == 2
        assert "a" in results
        assert "b" in results
        # Parallel: ~0.1s. Sequential would be ~0.2s. Allow generous margin.
        assert elapsed < 0.15, (
            f"Handlers took {elapsed:.3f}s, expected < 0.15s for parallel execution"
        )

    async def test_handler_exception_doesnt_block_others(self):
        """A handler that raises should not prevent other handlers from running."""
        bus = EventBus()
        received: list[int] = []

        async def failing_handler(event: _TestEvent) -> None:
            raise RuntimeError("intentional test failure")

        async def succeeding_handler(event: _TestEvent) -> None:
            received.append(event.value)

        bus.subscribe(_TestEvent, failing_handler)
        bus.subscribe(_TestEvent, succeeding_handler)

        # Should not raise even though failing_handler blows up
        await bus.publish(_TestEvent(value=42))

        assert received == [42], (
            f"Succeeding handler should have received the event, got {received}"
        )

    async def test_handler_results_isolated(self):
        """Multiple handlers each receive the event independently.
        One failure does not affect the others' ability to process.
        """
        bus = EventBus()
        handler_a_received: list[int] = []
        handler_b_received: list[int] = []
        handler_c_received: list[int] = []

        async def handler_a(event: _TestEvent) -> None:
            handler_a_received.append(event.value)

        async def handler_b(event: _TestEvent) -> None:
            raise ValueError("handler_b exploded")

        async def handler_c(event: _TestEvent) -> None:
            handler_c_received.append(event.value)

        bus.subscribe(_TestEvent, handler_a)
        bus.subscribe(_TestEvent, handler_b)
        bus.subscribe(_TestEvent, handler_c)

        await bus.publish(_TestEvent(value=99))

        assert handler_a_received == [99]
        assert handler_c_received == [99]
        # handler_b failed, but a and c still got the event

    async def test_event_stored_in_history(self):
        """Published events should appear in the history buffer."""
        bus = EventBus()

        await bus.publish(_TestEvent(value=7))
        await bus.publish(_TestEvent(value=8))

        history = bus.get_history(_TestEvent)
        assert len(history) == 2
        assert history[0].value == 7
        assert history[1].value == 8

    async def test_no_handlers_does_not_raise(self):
        """Publishing an event with zero subscribers should succeed silently."""
        bus = EventBus()
        # No subscribers registered
        await bus.publish(_TestEvent(value=100))
        # Should not raise; event still stored in history
        history = bus.get_history(_TestEvent)
        assert len(history) == 1

    async def test_three_parallel_handlers_timing(self):
        """Three handlers sleeping 0.1s each should still complete in < 0.15s."""
        bus = EventBus()
        order: list[str] = []

        async def h1(event: _TestEvent) -> None:
            await asyncio.sleep(0.1)
            order.append("h1")

        async def h2(event: _TestEvent) -> None:
            await asyncio.sleep(0.1)
            order.append("h2")

        async def h3(event: _TestEvent) -> None:
            await asyncio.sleep(0.1)
            order.append("h3")

        bus.subscribe(_TestEvent, h1)
        bus.subscribe(_TestEvent, h2)
        bus.subscribe(_TestEvent, h3)

        start = time.monotonic()
        await bus.publish(_TestEvent(value=1))
        elapsed = time.monotonic() - start

        assert len(order) == 3
        assert elapsed < 0.15, (
            f"Three parallel handlers took {elapsed:.3f}s, expected < 0.15s"
        )
