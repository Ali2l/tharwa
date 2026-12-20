"""WebSocket manager for real-time React frontend updates.

Bridges the in-process event bus to browser clients via WebSocket.
The React SPA connects to /ws and receives JSON-encoded events
as they flow through the system.

Replaces SSE for the React frontend while SSE remains available
for the legacy Jinja2/HTMX dashboard.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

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
ws_router = APIRouter()


def _json_serializer(obj: Any) -> Any:
    """JSON default handler for datetime and other non-serializable types."""
    if isinstance(obj, datetime):
        return obj.isoformat()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _serialize_event(event: Event) -> dict:
    """Convert an Event dataclass to a JSON-serializable dict.

    Timestamps are converted to ISO-8601 strings. The event class
    name is mapped to a snake_case ``type`` field for the frontend.
    """
    data = {}
    for k, v in asdict(event).items():
        if isinstance(v, datetime):
            data[k] = v.isoformat()
        else:
            data[k] = v
    return data


# Map Python class names to WebSocket message types (same as SSE bridge)
_EVENT_TYPE_MAP = {
    "AnalysisCycleEvent": "analysis_cycle",
    "CycleCompleteEvent": "cycle_complete",
    "MLTrainingEvent": "ml_training",
    "OrderFilledEvent": "order_filled",
    "PositionUpdateEvent": "position_update",
    "HealthAlertEvent": "health_alert",
}


class WebSocketManager:
    """Manages WebSocket connections and broadcasts event bus messages.

    Each connected React client is tracked. Events from the event bus
    are serialized to JSON and broadcast to all connected clients.
    A periodic state_update message is sent every 10 seconds with
    the current system_state from app.state.
    """

    def __init__(self, event_bus: EventBus) -> None:
        self._bus = event_bus
        self._clients: list[WebSocket] = []
        self._state_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._app_state: Any = None  # Set when first client connects via route

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    async def connect(self, websocket: WebSocket) -> None:
        """Accept and register a new WebSocket client."""
        await websocket.accept()
        self._clients.append(websocket)
        logger.debug("WebSocket client connected (%d total)", len(self._clients))

    def disconnect(self, websocket: WebSocket) -> None:
        """Remove a disconnected client."""
        if websocket in self._clients:
            self._clients.remove(websocket)
        logger.debug("WebSocket client disconnected (%d remaining)", len(self._clients))

    # ------------------------------------------------------------------
    # Broadcasting
    # ------------------------------------------------------------------

    async def broadcast(self, message: dict) -> None:
        """Send a JSON message to all connected clients.

        Disconnected clients are silently removed.
        """
        if not self._clients:
            return

        payload = json.dumps(message, default=_json_serializer)
        disconnected: list[WebSocket] = []

        for client in self._clients:
            try:
                if client.client_state == WebSocketState.CONNECTED:
                    await client.send_text(payload)
            except Exception:
                disconnected.append(client)

        for client in disconnected:
            self.disconnect(client)

    # ------------------------------------------------------------------
    # Event bus integration
    # ------------------------------------------------------------------

    def subscribe(self) -> None:
        """Subscribe to relevant event bus events (same as SSE bridge)."""
        self._bus.subscribe(OrderFilledEvent, self._handle_event)
        self._bus.subscribe(PositionUpdateEvent, self._handle_event)
        self._bus.subscribe(AnalysisCycleEvent, self._handle_event)
        self._bus.subscribe(CycleCompleteEvent, self._handle_event)
        self._bus.subscribe(MLTrainingEvent, self._handle_event)
        self._bus.subscribe(HealthAlertEvent, self._handle_event)
        logger.info("WebSocketManager subscribed to event bus")

    def unsubscribe(self) -> None:
        """Unsubscribe from the event bus."""
        self._bus.unsubscribe(OrderFilledEvent, self._handle_event)
        self._bus.unsubscribe(PositionUpdateEvent, self._handle_event)
        self._bus.unsubscribe(AnalysisCycleEvent, self._handle_event)
        self._bus.unsubscribe(CycleCompleteEvent, self._handle_event)
        self._bus.unsubscribe(MLTrainingEvent, self._handle_event)
        self._bus.unsubscribe(HealthAlertEvent, self._handle_event)
        logger.info("WebSocketManager unsubscribed from event bus")

    async def _handle_event(self, event: Event) -> None:
        """Serialize an event and broadcast to all WebSocket clients."""
        try:
            data = _serialize_event(event)
            class_name = type(event).__name__
            ws_type = _EVENT_TYPE_MAP.get(class_name, class_name)
            message = {"type": ws_type, "data": data}
            await self.broadcast(message)
        except Exception:
            logger.warning(
                "Failed to broadcast %s event via WebSocket",
                type(event).__name__,
                exc_info=True,
            )

    # ------------------------------------------------------------------
    # Periodic state push
    # ------------------------------------------------------------------

    def start_state_push(self, app_state: Any) -> None:
        """Start the periodic state_update push task and heartbeat ping.

        Args:
            app_state: The FastAPI app.state object containing system_state.
        """
        self._app_state = app_state
        if self._state_task is None or self._state_task.done():
            self._state_task = asyncio.create_task(self._state_push_loop())
        if self._ping_task is None or self._ping_task.done():
            self._ping_task = asyncio.create_task(self._ping_loop())

    def stop_state_push(self) -> None:
        """Cancel the periodic state push and heartbeat tasks."""
        if self._state_task and not self._state_task.done():
            self._state_task.cancel()
            self._state_task = None
        if self._ping_task and not self._ping_task.done():
            self._ping_task.cancel()
            self._ping_task = None

    async def _state_push_loop(self) -> None:
        """Push system state to all clients every 10 seconds.

        Enriches system_state with live account data from the broker
        so the React frontend can display net liquidation, cash, and P&L.
        Sends ml, market, health, and crypto sub-state fields so pages
        that depend on those don't need to wait for the next HTTP fetch.
        """
        try:
            while True:
                await asyncio.sleep(10)
                if self._clients and self._app_state:
                    state = getattr(self._app_state, "system_state", {}) or {}

                    # Enrich with live account data from broker
                    account_data = state.get("account")
                    broker = getattr(self._app_state, "broker", None)
                    if broker:
                        try:
                            acct = await broker.get_account()
                            account_data = {
                                "net_liquidation": getattr(acct, "net_liquidation", 0) or 0,
                                "cash_balance": getattr(acct, "cash_balance", 0) or 0,
                                "unrealized_pnl": getattr(acct, "unrealized_pnl", 0) or 0,
                            }
                        except Exception:
                            pass  # broker unavailable, use cached value

                    # Enrich with live crypto account data
                    crypto_account_data = state.get("crypto_account")
                    crypto_broker = getattr(self._app_state, "crypto_broker", None)
                    if crypto_broker:
                        try:
                            crypto_acct = await crypto_broker.get_account()
                            crypto_account_data = {
                                "net_liquidation": getattr(crypto_acct, "net_liquidation", 0) or 0,
                                "cash_balance": getattr(crypto_acct, "cash_balance", 0) or 0,
                                "unrealized_pnl": getattr(crypto_acct, "unrealized_pnl", 0) or 0,
                            }
                        except Exception:
                            pass  # crypto broker unavailable, use cached value

                    # NOTE: positions are NOT sent via WebSocket because the
                    # broker returns incomplete data (missing current_price,
                    # stop_loss, take_profit, instrument_type). Pages fetch
                    # complete position data from the REST API instead.

                    message = {
                        "type": "state_update",
                        "account": account_data,
                        "crypto_account": crypto_account_data,
                        "ml": state.get("ml"),
                        "market": state.get("market"),
                        "health": state.get("health"),
                        "last_scan_time": state.get("last_scan_time"),
                        "symbols_scanned": state.get("symbols_scanned"),
                        "crypto": state.get("crypto"),
                        "ollama_enabled": state.get("ollama_enabled"),
                        "ml_status": state.get("ml_status"),
                        "regime": state.get("regime"),
                        "vix": state.get("vix"),
                        "timestamp": datetime.now(timezone.utc).isoformat() + "Z",
                    }
                    await self.broadcast(message)
        except asyncio.CancelledError:
            logger.debug("State push loop cancelled")
            return

    async def _ping_loop(self) -> None:
        """Send a heartbeat ping to all clients every 30 seconds.

        Lets the frontend detect stale connections without waiting for
        a full state_update cycle. Frontend should reset a watchdog
        timer on each ping received.
        """
        try:
            while True:
                await asyncio.sleep(30)
                if self._clients:
                    await self.broadcast({"type": "ping"})
        except asyncio.CancelledError:
            logger.debug("Ping loop cancelled")
            return


# ---------------------------------------------------------------------------
# Singleton manager (created once, shared across all connections)
# ---------------------------------------------------------------------------

_manager: WebSocketManager | None = None


def get_ws_manager(event_bus: EventBus) -> WebSocketManager:
    """Get or create the singleton WebSocketManager.

    Called once during app startup to create the manager and subscribe
    to the event bus.
    """
    global _manager
    if _manager is None:
        _manager = WebSocketManager(event_bus)
        _manager.subscribe()
    return _manager


# ---------------------------------------------------------------------------
# FastAPI WebSocket route
# ---------------------------------------------------------------------------


@ws_router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """WebSocket endpoint for real-time React dashboard updates.

    Each client connection is registered with the shared
    WebSocketManager. Events are broadcast to all connected
    clients as they arrive from the event bus.
    """
    event_bus: EventBus = websocket.app.state.event_bus
    manager = get_ws_manager(event_bus)

    # Start state push on first connection (idempotent)
    manager.start_state_push(websocket.app.state)

    await manager.connect(websocket)
    try:
        while True:
            # Keep connection alive; read any client messages (ping/pong, etc.)
            try:
                data = await websocket.receive_text()
            except Exception:
                break  # Connection lost or invalid frame — exit loop

            # Handle plain-text "ping" keepalive
            if data == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
                continue

            # Handle JSON-encoded client messages
            try:
                msg = json.loads(data)
                if isinstance(msg, dict) and msg.get("type") == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
            except (json.JSONDecodeError, TypeError):
                pass  # Ignore unparseable messages
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)
