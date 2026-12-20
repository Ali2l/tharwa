"""Social media data sources: StockTwits, Reddit."""
import logging
from datetime import datetime, timezone

import aiohttp

from mrmrktkt.core.circuit_breaker import CircuitBreaker
from mrmrktkt.data.base import NewsEvent

logger = logging.getLogger(__name__)


class StockTwitsSource:
    """StockTwits API source. Implements NewsSource protocol."""

    BASE_URL = "https://api.stocktwits.com/api/2"

    def __init__(self) -> None:
        self._circuit_breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=60.0)
        self._session: aiohttp.ClientSession | None = None
        self._circuit_open_logged: bool = False

    async def connect(self) -> None:
        self._session = aiohttp.ClientSession()
        logger.info("StockTwitsSource ready (persistent session)")

    async def disconnect(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def poll(self) -> list[NewsEvent]:
        """Get trending stock messages."""
        return await self._fetch_messages(f"{self.BASE_URL}/streams/trending.json")

    async def search(self, query: str) -> list[NewsEvent]:
        """Search messages for a specific symbol."""
        return await self._fetch_messages(
            f"{self.BASE_URL}/streams/symbol/{query}.json"
        )

    async def _fetch_messages(self, url: str) -> list[NewsEvent]:
        if not self._circuit_breaker.is_available():
            if not self._circuit_open_logged:
                self._circuit_open_logged = True
                logger.warning("StockTwits circuit breaker OPEN, suppressing further warnings until recovery")
            return []

        # Use persistent session when available
        if self._session and not self._session.closed:
            return await self._do_fetch(self._session, url)

        # Fallback: create a temporary session (connect() was not called)
        try:
            async with aiohttp.ClientSession() as session:
                return await self._do_fetch(session, url)
        except Exception:
            self._circuit_breaker.record_failure()
            logger.exception("Failed to create session for StockTwits")
            return []

    async def _do_fetch(self, session: aiohttp.ClientSession, url: str) -> list[NewsEvent]:
        """Perform the actual HTTP fetch using the given session."""
        try:
            async with session.get(url) as resp:
                if resp.status != 200:
                    self._circuit_breaker.record_failure()
                    logger.warning("StockTwits API returned %d", resp.status)
                    return []
                data = await resp.json()
                self._circuit_breaker.record_success()
                self._circuit_open_logged = False  # Reset suppression on recovery
                return [self._message_to_event(m) for m in data.get("messages", [])]
        except Exception:
            self._circuit_breaker.record_failure()
            logger.exception("Failed to fetch from StockTwits")
            return []

    def _message_to_event(self, msg: dict) -> NewsEvent:
        symbols = [s["symbol"] for s in msg.get("symbols", [])]
        sentiment = msg.get("entities", {}).get("sentiment", {}).get("basic", "")
        sentiment_score = {"Bullish": 0.5, "Bearish": -0.5}.get(sentiment, 0.0)

        ts = datetime.now(timezone.utc)
        created = msg.get("created_at")
        if created:
            try:
                ts = datetime.fromisoformat(created.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                pass

        return NewsEvent(
            source="stocktwits",
            headline=msg.get("body", ""),
            symbols=symbols,
            sentiment_score=sentiment_score,
            impact_level="low",
            event_type="social",
            timestamp=ts,
        )
