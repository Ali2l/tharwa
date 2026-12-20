"""Read-only market-data I/O and shared request caching for intraday values."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select, text

from mrmrktkt.core.scheduler import MarketPhase, get_market_phase, is_trading_day
from mrmrktkt.crypto_swing.market import BinancePublic
from mrmrktkt.dashboard.v2_data import require_v2, row_dict
from mrmrktkt.dashboard.v2_intraday import (
    RESOLUTION_MINUTES,
    number,
    prepare_intraday,
    utc,
    value_intraday,
)
from mrmrktkt.storage.models import (
    Sleeve,
    SleeveDaily,
    SleevePosition,
    SleeveTransaction,
)

logger = logging.getLogger(__name__)


def _regular_stock_bars(bars, resolution):
    """Keep completed bars whose entire interval lies in a regular session."""
    duration = timedelta(minutes=RESOLUTION_MINUTES[resolution])
    regular = {}
    for symbol, rows in bars.items():
        regular[symbol] = []
        for row in rows:
            try:
                completed = utc(row.get("at"))
                if (is_trading_day(completed)
                        and get_market_phase(completed - duration) == MarketPhase.MARKET_OPEN
                        and get_market_phase(completed - timedelta(microseconds=1))
                        == MarketPhase.MARKET_OPEN):
                    regular[symbol].append(row)
            except (TypeError, ValueError, AttributeError, OverflowError):
                continue
    return regular


def _has_prices(bars, now):
    for rows in bars.values():
        for row in rows:
            try:
                price = number(row.get("close"))
                if price is not None and price > 0 and utc(row.get("at")) <= now:
                    return True
            except (TypeError, ValueError, AttributeError):
                continue
    return False


async def _compute(state, ledger) -> dict:
    async with ledger._db.session() as session:
        # sqlite's legacy transaction mode otherwise allows separate SELECTs to
        # observe different fills. A deferred read transaction does not reserve
        # a writer lock and WAL permits the trading ledger to keep writing.
        await session.execute(text("BEGIN"))
        accounts = [row_dict(row) for row in await session.scalars(select(Sleeve))]
        positions = [row_dict(row) for row in await session.scalars(select(SleevePosition))]
        transactions = [row_dict(row) for row in await session.scalars(
            select(SleeveTransaction).order_by(SleeveTransaction.at, SleeveTransaction.id),
        )]
        daily_values = [row_dict(row) for row in await session.scalars(select(SleeveDaily))]
    plan = prepare_intraday(accounts, positions, transactions, now=datetime.now(UTC))
    if plan.reason:
        return plan.response()
    monitor = getattr(state, "sleeve_monitor", None)
    stock_symbols = sorted(plan.symbols["hold"] | plan.symbols["hunt"])
    bars = {}
    # Seed a prior close at a clipped window boundary, including weekends and
    # normal exchange holidays. These earlier bars never become visible points.
    start = max(plan.launch, plan.start - timedelta(days=7))
    if stock_symbols:
        provider = getattr(monitor, "bars", None)
        if provider is None or not hasattr(provider, "intraday_closes"):
            raise HTTPException(503, "Stock intraday prices are temporarily unavailable.")
        stock_bars = await provider.intraday_closes(stock_symbols, start, plan.now, plan.resolution)
        bars.update(_regular_stock_bars(stock_bars, plan.resolution))
    if plan.symbols["crypto"]:
        # Separate session/lock: dashboard history must not queue trading data
        # calls behind a paginated historical fetch. This method writes no files.
        provider = BinancePublic(Path("."))
        try:
            bars.update(await asyncio.wait_for(provider.intraday_closes(
                sorted(plan.symbols["crypto"]), start, plan.now, plan.resolution,
            ), timeout=60))
        finally:
            await provider.close()
    if (stock_symbols or plan.symbols["crypto"]) and not _has_prices(bars, plan.now):
        raise HTTPException(503, "Intraday prices are not available for the held instruments.")
    return value_intraday(plan, bars, daily_values)


class IntradayCache:
    """One completed response per app; concurrent requests share its computation."""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._lock = asyncio.Lock()
        self._expires = 0.0
        self._response = None
        self._error = None

    async def get(self, state, ledger) -> dict:
        async with self._lock:
            if self._clock() >= self._expires:
                self._response, self._error = None, None
                try:
                    self._response = await _compute(state, ledger)
                except HTTPException as exc:
                    self._error = str(exc.detail)
                except Exception:
                    logger.warning("Intraday valuation data unavailable", exc_info=True)
                    self._error = "Intraday market data is temporarily unavailable."
                failed = self._error is not None or not self._response.get("points")
                self._expires = self._clock() + (60 if failed else 300)
            if self._error is not None:
                raise HTTPException(status_code=503, detail=self._error)
            return self._response


async def intraday_response(state) -> dict:
    # Even cached responses retain the same enabled/initialised guard as reads.
    _, ledger = await require_v2(state)
    cache = getattr(state, "v2_intraday_cache", None)
    if cache is None:
        cache = state.v2_intraday_cache = IntradayCache()
    return await cache.get(state, ledger)
