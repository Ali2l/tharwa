"""All-days UTC scheduler, independent of stock exchange market hours."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from mrmrktkt.crypto_swing.sleeve import validate_mode
from mrmrktkt.dashboard.controls import trading_paused

logger = logging.getLogger(__name__)


class CryptoSwingEngine:
    def __init__(self, bootstrap) -> None:
        validate_mode(bootstrap.config.v2.crypto_swing.mode)
        self.b = bootstrap
        self._stop = asyncio.Event()
        self.sleeve = bootstrap.crypto_swing_sleeve
        self.sleeve.orders_allowed = lambda: (
            not self._stop.is_set()
            and not trading_paused(self.b))
        self.sleeve.running = lambda: not self._stop.is_set()
        self.sleeve.market.running = self.sleeve.running

    def request_shutdown(self) -> None:
        self._stop.set()

    async def _cycle(self, now: datetime) -> None:
        now = now.astimezone(UTC)
        after = self.b.config.v2.crypto_swing.run_after_utc
        if now.strftime("%H:%M") >= after and await self.b.sleeve_ledger.is_initialised():
            # The durable claim decides whether a failed, fill-free attempt is due.
            await self.sleeve.run_daily(now)

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await self._cycle(datetime.now(UTC))
                if getattr(self.b, "notifications", None) is not None:
                    self.b.notifications.heartbeat("crypto")
            except Exception:
                logger.exception("Crypto swing cycle unavailable")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=600)
            except TimeoutError:
                pass
