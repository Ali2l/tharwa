"""Bounded quotes for read-only valuations; trading callers use providers directly."""
from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from numbers import Real

logger = logging.getLogger(__name__)


class PriceCache:
    """Share quote fetches and cache unavailable prices for the same 60-second TTL."""

    def __init__(self, provider, *, clock: Callable[[], float] = time.monotonic,
                 ttl: float = 60, max_symbols: int = 2048) -> None:
        self._provider, self._clock = provider, clock
        self._ttl, self._max_symbols = ttl, max_symbols
        self._lock = asyncio.Lock()
        self._prices: OrderedDict[str, tuple[float, float | None]] = OrderedDict()
        self._inflight: asyncio.Task[dict[str, float | None]] | None = None

    def clear(self) -> None:
        self._prices.clear()

    async def get(self, symbols: Iterable[str], *, timeout: float = 8) -> dict[str, float]:
        """Wait at most ``timeout`` seconds, retaining ownership of shared fetches."""
        remaining, prices = set(symbols), {}
        try:
            async with asyncio.timeout(timeout):
                while remaining:
                    async with self._lock:
                        now = self._clock()
                        for symbol in sorted(remaining):
                            cached = self._prices.get(symbol)
                            if cached is None or now - cached[0] >= self._ttl:
                                continue
                            self._prices.move_to_end(symbol)
                            remaining.remove(symbol)
                            if cached[1] is not None:
                                prices[symbol] = cached[1]
                        if not remaining:
                            break
                        if self._inflight is None or self._inflight.done():
                            self._inflight = asyncio.create_task(self._fetch(sorted(remaining)))
                            self._inflight.add_done_callback(self._finished)
                        inflight = self._inflight
                    # Caller deadlines never cancel the cache-owned provider task.
                    fetched = await asyncio.shield(inflight)
                    for symbol in remaining.intersection(fetched):
                        if fetched[symbol] is not None:
                            prices[symbol] = fetched[symbol]
                        remaining.remove(symbol)
        except TimeoutError:
            pass
        return prices

    def _finished(self, task) -> None:
        if self._inflight is task:
            self._inflight = None

    async def _fetch(self, symbols: list[str]) -> dict[str, float | None]:
        try:
            fetch = getattr(self._provider, "valuation_prices", None)
            fetched = await (fetch if callable(fetch) else self._provider.last_prices)(symbols)
        except Exception:
            logger.warning("Valuation prices unavailable", exc_info=True)
            fetched = {}
        fetched = fetched if isinstance(fetched, dict) else {}
        completed, result = self._clock(), {}
        for symbol in symbols:
            value = fetched.get(symbol)
            valid = (isinstance(value, Real) and not isinstance(value, bool)
                     and math.isfinite(value) and value > 0)
            price = float(value) if valid else None
            result[symbol] = price
            self._prices[symbol] = (completed, price)
            self._prices.move_to_end(symbol)
        while len(self._prices) > self._max_symbols:
            self._prices.popitem(last=False)
        return result


def get_price_cache(provider) -> PriceCache:
    """Keep one cache for each shared provider's lifetime, without a global registry."""
    cache = getattr(provider, "_valuation_price_cache", None)
    if cache is None:
        cache = provider._valuation_price_cache = PriceCache(provider)
    return cache


async def cached_prices(provider, symbols: Iterable[str], *, timeout: float = 8) -> dict[str, float]:
    """Read-only quote lookup; an absent provider has no prices to fetch."""
    return await get_price_cache(provider).get(symbols, timeout=timeout) if provider is not None else {}
