"""Server-Sent Events for live dashboard updates.

Bridges the in-process event bus to browser clients via SSE.
HTMX's sse extension connects to /api/events and swaps DOM
elements when matching event types arrive.

Each connected client gets its own SSEBridge instance that
subscribes to the event bus and queues serialized events for
delivery. Multiple concurrent clients are supported naturally
because each holds an independent asyncio.Queue.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict
from datetime import datetime
from typing import AsyncGenerator

from fastapi import APIRouter, Request
from sse_starlette.sse import EventSourceResponse

from mrmrktkt.core.event_bus import (
    Event,
    EventBus,
    AnalysisCycleEvent,
    CycleCompleteEvent,
    MLTrainingEvent,
)
from mrmrktkt.core.health import HealthAlertEvent
from mrmrktkt.execution.manager import OrderFilledEvent, PositionUpdateEvent

logger = logging.getLogger(__name__)
sse_router = APIRouter()


def _serialize_event(event: Event) -> dict:
    """Convert an Event dataclass to a JSON-serializable dict.

    Timestamps are converted to ISO-8601 strings. The event class
    name is added as a ``type`` field so the browser can dispatch
    on it.
    """
    data = {}
    for k, v in asdict(event).items():
        if isinstance(v, datetime):
            data[k] = v.isoformat()
        else:
            data[k] = v
    data["type"] = type(event).__name__
    return data


class SSEBridge:
    """Bridges event bus events to an SSE-compatible per-client queue.

    Usage::

        bridge = SSEBridge(event_bus)
        bridge.subscribe()          # start receiving events
        # …stream bridge.stream() to the HTTP response…
        bridge.unsubscribe()        # clean up on disconnect

    The ``event`` and ``data`` keys in each queued dict are directly
    consumable by ``sse_starlette.EventSourceResponse``.
    """

    def __init__(self, event_bus: EventBus, maxsize: int = 100) -> None:
        self._bus = event_bus
        self._queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=maxsize)

    # ------------------------------------------------------------------
    # Subscription management
    # ------------------------------------------------------------------

    def subscribe(self) -> None:
        """Subscribe to relevant event bus events."""
        self._bus.subscribe(OrderFilledEvent, self._handle_event)
        self._bus.subscribe(PositionUpdateEvent, self._handle_event)
        self._bus.subscribe(AnalysisCycleEvent, self._handle_event)
        self._bus.subscribe(CycleCompleteEvent, self._handle_event)
        self._bus.subscribe(MLTrainingEvent, self._handle_event)
        self._bus.subscribe(HealthAlertEvent, self._handle_event)
        logger.debug("SSEBridge subscribed to event bus")

    def unsubscribe(self) -> None:
        """Unsubscribe from the event bus (call on client disconnect)."""
        self._bus.unsubscribe(OrderFilledEvent, self._handle_event)
        self._bus.unsubscribe(PositionUpdateEvent, self._handle_event)
        self._bus.unsubscribe(AnalysisCycleEvent, self._handle_event)
        self._bus.unsubscribe(CycleCompleteEvent, self._handle_event)
        self._bus.unsubscribe(MLTrainingEvent, self._handle_event)
        self._bus.unsubscribe(HealthAlertEvent, self._handle_event)
        logger.debug("SSEBridge unsubscribed from event bus")

    # ------------------------------------------------------------------
    # Internal handler
    # ------------------------------------------------------------------

    # Map Python class names to SSE event names used by the frontend
    _EVENT_NAMES = {
        "AnalysisCycleEvent": "analysis_cycle",
        "CycleCompleteEvent": "cycle_complete",
        "MLTrainingEvent": "ml_training",
        "OrderFilledEvent": "order_filled",
        "PositionUpdateEvent": "position_update",
        "HealthAlertEvent": "health_alert",
    }

    async def _handle_event(self, event: Event) -> None:
        """Serialize an event and put it on this client's queue."""
        try:
            data = _serialize_event(event)
            class_name = type(event).__name__
            sse_name = self._EVENT_NAMES.get(class_name, class_name)
            sse_item = {
                "event": sse_name,
                "data": json.dumps(data),
            }
            self._queue.put_nowait(sse_item)
        except asyncio.QueueFull:
            logger.warning(
                "SSE queue full for a client, dropping %s event",
                type(event).__name__,
            )

    # ------------------------------------------------------------------
    # Queue helpers (used by tests and the HTTP generator)
    # ------------------------------------------------------------------

    def empty(self) -> bool:
        """Return True when no events are waiting to be sent."""
        return self._queue.empty()

    async def get(self) -> dict:
        """Return the next queued SSE item, waiting if necessary."""
        return await self._queue.get()

    # ------------------------------------------------------------------
    # Async generator for HTTP streaming
    # ------------------------------------------------------------------

    async def stream(self) -> AsyncGenerator[dict, None]:
        """Yield SSE items as they arrive from the event bus.

        Runs indefinitely until the coroutine is cancelled (which
        happens when the client disconnects). Sends a keepalive
        comment every 30 seconds to prevent proxy timeouts.
        """
        try:
            while True:
                try:
                    item = await asyncio.wait_for(self._queue.get(), timeout=30.0)
                    yield item
                except asyncio.TimeoutError:
                    # Send keepalive comment to prevent proxy/load-balancer timeouts
                    yield {"comment": "keepalive"}
        except asyncio.CancelledError:
            logger.debug("SSE stream cancelled (client disconnected)")
            return


# ---------------------------------------------------------------------------
# FastAPI route
# ---------------------------------------------------------------------------


@sse_router.get("/api/events")
async def sse_events(request: Request):
    """SSE endpoint for live dashboard updates.

    Each client connection creates its own SSEBridge instance that
    subscribes to the event bus for the duration of the connection.
    When the client disconnects, the bridge is unsubscribed and the
    coroutine is cancelled by sse_starlette.
    """
    event_bus: EventBus = request.app.state.event_bus
    bridge = SSEBridge(event_bus)
    bridge.subscribe()

    async def event_generator() -> AsyncGenerator[dict, None]:
        try:
            async for event_data in bridge.stream():
                if await request.is_disconnected():
                    break
                yield event_data
        finally:
            bridge.unsubscribe()

    return EventSourceResponse(event_generator())
