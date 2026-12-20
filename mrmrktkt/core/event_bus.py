# mrmrktkt/core/event_bus.py
import asyncio
import logging
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine

logger = logging.getLogger(__name__)


@dataclass
class Event:
    """Base class for all events flowing through the event bus."""
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc), kw_only=True)


@dataclass
class AnalysisCycleEvent(Event):
    """Published after each symbol analysis cycle."""
    symbol: str = ""
    style: str = ""
    technical_score: float = 0.0
    fundamental_score: float = 0.0
    sentiment_score: float = 0.0
    ml_score: float = 0.0
    combined_score: float = 0.0
    signal: str = ""  # "BUY", "SELL", "HOLD", "SKIPPED"
    reason: str = ""
    anchor_trend: str = ""
    gate_passed: bool = True
    asset_class: str = "equity"


@dataclass
class CycleCompleteEvent(Event):
    """Published after a full scan cycle completes."""
    tier: str = ""
    symbols_scanned: int = 0
    signals_generated: int = 0
    trades_executed: int = 0
    duration_seconds: float = 0.0
    asset_class: str = "equity"


@dataclass
class MLTrainingEvent(Event):
    """Published when ML retraining occurs."""
    status: str = ""  # "started", "completed", "failed", "skipped"
    sample_count: int = 0
    message: str = ""


# Type alias for async event handlers
EventHandler = Callable[[Any], Coroutine[Any, Any, None]]


class EventBus:
    """In-process async pub/sub event bus.

    All modules communicate through this bus. Handlers that raise
    exceptions are logged but do not prevent other handlers from running.
    """

    def __init__(self, history_limit: int = 1000) -> None:
        self._subscribers: dict[type, list[EventHandler]] = defaultdict(list)
        self._history: dict[type, deque] = {}
        self._history_limit = history_limit

    def subscribe(self, event_type: type, handler: EventHandler) -> None:
        self._subscribers[event_type].append(handler)

    def unsubscribe(self, event_type: type, handler: EventHandler) -> None:
        handlers = self._subscribers[event_type]
        if handler in handlers:
            handlers.remove(handler)

    async def publish(self, event: Event) -> None:
        event_type = type(event)
        # Store in history using a bounded deque (no list slicing on every publish)
        if event_type not in self._history:
            self._history[event_type] = deque(maxlen=self._history_limit)
        self._history[event_type].append(event)

        # Notify all subscribers in parallel (snapshot list to avoid mutation issues)
        handlers = list(self._subscribers.get(event_type, []))
        if handlers:
            async def _run_with_timeout(handler, event, timeout=30.0):
                try:
                    return await asyncio.wait_for(handler(event), timeout=timeout)
                except asyncio.TimeoutError:
                    logger.warning(
                        "Handler %s timed out after %.0fs for %s",
                        handler.__name__, timeout, type(event).__name__,
                    )
                    return None

            results = await asyncio.gather(
                *[_run_with_timeout(h, event) for h in handlers],
                return_exceptions=True,
            )
            for handler, result in zip(handlers, results):
                if isinstance(result, Exception):
                    logger.exception(
                        "Handler %s failed for event %s: %s",
                        handler.__name__,
                        event_type.__name__,
                        result,
                    )

    def get_history(self, event_type: type) -> list[Event]:
        return list(self._history.get(event_type, []))

    def clear_history(self, event_type: type | None = None) -> None:
        if event_type:
            self._history.pop(event_type, None)
        else:
            self._history.clear()
