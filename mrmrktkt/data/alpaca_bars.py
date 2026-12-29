"""Adjusted daily stock history, latest trades and quotes from Alpaca."""
from __future__ import annotations

import asyncio
import copy
import logging
import math
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from threading import Lock, Thread
from typing import NamedTuple

import pandas as pd
from alpaca.common.enums import Sort
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import (
    StockBarsRequest,
    StockLatestQuoteRequest,
    StockLatestTradeRequest,
)
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from requests import Session
from requests.adapters import HTTPAdapter

from mrmrktkt.core.scheduler import get_market_close
from mrmrktkt.data.errors import BrokerUnavailableError

logger = logging.getLogger(__name__)
_session_warning_logged = False


class DailyBarFrames(NamedTuple):
    closes: pd.DataFrame
    volumes: pd.DataFrame
    opens: pd.DataFrame | None = None
    highs: pd.DataFrame | None = None
    lows: pd.DataFrame | None = None


def _price_failure(message: str, exc: Exception) -> BrokerUnavailableError:
    """Keep only SDK failure categories; request headers may contain credentials."""
    failure = BrokerUnavailableError(message, cause_code="prices")
    failure.failure_type = type(exc)
    for via_response in (False, True):
        try:
            source = getattr(exc, "response", None) if via_response else exc
            status = getattr(source, "status_code", None)
            if type(status) is int and 100 <= status <= 599:
                failure.status_code = status
                break
        except Exception:  # noqa: BLE001, S110 -- SDK status properties must not expose errors
            pass
    return failure


class _DefaultTimeoutAdapter(HTTPAdapter):
    """Bound SDK connections while preserving explicitly supplied timeouts."""

    def send(self, request, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = (5, 20)
        return super().send(request, **kwargs)


class AlpacaDailyBars:
    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        client: StockHistoricalDataClient | None = None,
    ) -> None:
        self._client = client if client is not None else StockHistoricalDataClient(
            api_key=api_key, secret_key=api_secret
        )
        self._quote_lock = Lock()
        session = getattr(self._client, "_session", None)
        if isinstance(session, Session):
            session.mount("https://", _DefaultTimeoutAdapter())
            session.mount("http://", _DefaultTimeoutAdapter())
        else:
            global _session_warning_logged
            if not _session_warning_logged:
                logger.warning("Alpaca data client has no requests.Session; transport timeout unavailable")
                _session_warning_logged = True

    async def closes(self, symbols: list[str], lookback_days: int) -> pd.DataFrame:
        """Return up to ``lookback_days`` trading rows, indexed by New York date.

        Request twice that many calendar days plus 30 for weekends/holidays.
        Alpaca's SDK follows every page; a request limit would cap all symbols
        together, so leave it unset and trim only after combining the results.
        """
        return await self._daily_field(symbols, lookback_days, "close")

    async def volumes(self, symbols: list[str], lookback_days: int) -> pd.DataFrame:
        """Adjusted daily volumes with the same dates and request policy as closes."""
        return await self._daily_field(symbols, lookback_days, "volume")

    async def daily_bars(
        self, symbols: list[str], lookback_days: int, *, now: datetime | None = None,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Completed adjusted closes and volumes for callers needing only those fields."""
        bars = await self._daily_frames(symbols, lookback_days, now, include_ohlc=False)
        return bars.closes, bars.volumes

    async def daily_ohlcv(
        self, symbols: list[str], lookback_days: int, *, now: datetime | None = None,
    ) -> DailyBarFrames:
        """Share one completed, adjusted snapshot for liquidity, movers and charts."""
        return await self._daily_frames(symbols, lookback_days, now, include_ohlc=True)

    async def _daily_frames(
        self, symbols: list[str], lookback_days: int, now: datetime | None, *, include_ohlc: bool,
    ) -> DailyBarFrames:
        """Fetch once per 200-symbol batch, regardless of the fields requested."""
        if lookback_days <= 0:
            raise ValueError("lookback_days must be positive")
        symbols = list(dict.fromkeys(symbol.replace("-", ".") for symbol in symbols))
        now = now or datetime.now(UTC)
        now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
        end = now - timedelta(minutes=20)
        eastern = pd.Timestamp(end).tz_convert("America/New_York")
        last_day = eastern.normalize().tz_localize(None)
        if eastern.time() < get_market_close(eastern.date()):
            last_day -= pd.Timedelta(days=1)
        fields = {"close": {}, "volume": {}}
        if include_ohlc:
            fields.update(open={}, high={}, low={})
        try:
            for offset in range(0, len(symbols), 200):
                request = StockBarsRequest(
                    symbol_or_symbols=symbols[offset:offset + 200], timeframe=TimeFrame.Day,
                    start=end - timedelta(days=2 * lookback_days + 30), end=end,
                    adjustment=Adjustment.ALL, feed=DataFeed.SIP, sort=Sort.ASC, limit=None,
                )
                bars = await asyncio.wait_for(
                    asyncio.to_thread(self._client.get_stock_bars, request), timeout=30,
                )
                for symbol, rows in bars.data.items():
                    if not rows:
                        continue
                    dates = pd.to_datetime([row.timestamp for row in rows], utc=True)
                    dates = dates.tz_convert("America/New_York").normalize().tz_localize(None)
                    for field, columns in fields.items():
                        if field in ("close", "volume"):
                            values = pd.Series([float(getattr(row, field)) for row in rows], index=dates)
                        else:
                            # Missing optional prices must not discard usable closes or volume.
                            raw = pd.Series([getattr(row, field, None) for row in rows], index=dates)
                            values = pd.to_numeric(raw, errors="coerce")
                        values = values.groupby(level=0).last()
                        columns[symbol.replace(".", "-")] = values.loc[values.index <= last_day]
            frames = []
            for columns in fields.values():
                frame = pd.DataFrame(columns).sort_index().tail(lookback_days)
                frame.index = pd.DatetimeIndex(frame.index, name="date")
                frames.append(frame)
            return DailyBarFrames(*frames)
        except Exception as exc:
            raise BrokerUnavailableError("Alpaca daily bars unavailable", cause_code="prices") from exc

    async def _daily_field(
        self, symbols: list[str], lookback_days: int, field: str,
    ) -> pd.DataFrame:
        if lookback_days <= 0:
            raise ValueError("lookback_days must be positive")
        if not symbols:
            return pd.DataFrame(index=pd.DatetimeIndex([], name="date"))
        end = datetime.now(UTC) - timedelta(minutes=20)
        request = StockBarsRequest(
            symbol_or_symbols=list(dict.fromkeys(s.replace("-", ".") for s in symbols)),
            timeframe=TimeFrame.Day,
            start=end - timedelta(days=2 * lookback_days + 30),
            end=end,
            adjustment=Adjustment.ALL,
            feed=DataFeed.SIP,
            sort=Sort.ASC,
            limit=None,
        )
        try:
            bars = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_stock_bars, request), timeout=30
            )
            columns = {}
            for symbol, rows in bars.data.items():
                if not rows:
                    continue
                dates = pd.to_datetime([row.timestamp for row in rows], utc=True)
                dates = dates.tz_convert("America/New_York").normalize().tz_localize(None)
                values = pd.Series([float(getattr(row, field)) for row in rows], index=dates)
                columns[symbol.replace(".", "-")] = values.groupby(level=0).last()
            frame = pd.DataFrame(columns).sort_index().tail(lookback_days)
            frame.index = pd.DatetimeIndex(frame.index, name="date")
            return frame
        except Exception as exc:
            raise BrokerUnavailableError("Alpaca daily bars unavailable", cause_code="prices") from exc

    async def split_factors_since(self, since: Mapping[str, date]) -> dict[str, float]:
        """Cumulative share-split factor after each symbol's date; 1.0 when none happened."""
        if not since:
            return {}
        start = datetime.combine(min(since.values()) - timedelta(days=10), time.min, tzinfo=UTC)
        end = datetime.now(UTC) - timedelta(minutes=20)

        async def closes(batch: list[str], adjustment: Adjustment) -> dict[str, dict[date, float]]:
            request = StockBarsRequest(
                symbol_or_symbols=batch, timeframe=TimeFrame.Day, start=start, end=end,
                adjustment=adjustment, feed=DataFeed.SIP, sort=Sort.ASC, limit=None,
            )
            bars = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_stock_bars, request), timeout=30,
            )
            result = {}
            for symbol, rows in bars.data.items():
                if not rows:
                    continue
                dates = pd.to_datetime([row.timestamp for row in rows], utc=True)
                days = dates.tz_convert("America/New_York").date
                result[symbol.replace(".", "-")] = {
                    day: float(row.close) for day, row in zip(days, rows, strict=True)
                }
            return result

        symbols = [symbol.replace("-", ".") for symbol in since]
        factors = {}
        try:
            for offset in range(0, len(symbols), 200):
                batch = symbols[offset:offset + 200]
                raw, split = await asyncio.gather(
                    closes(batch, Adjustment.RAW), closes(batch, Adjustment.SPLIT),
                )
                for symbol in raw.keys() & split.keys() & since.keys():
                    shared = raw[symbol].keys() & split[symbol].keys()
                    day = max((d for d in shared if d <= since[symbol]), default=None)
                    if day is None:
                        continue
                    raw_close, split_close = raw[symbol][day], split[symbol][day]
                    if not all(math.isfinite(price) and price > 0 for price in (raw_close, split_close)):
                        continue
                    factor = raw_close / split_close
                    if math.isfinite(factor) and factor > 0:
                        factors[symbol] = round(factor, 6)
            return factors
        except Exception as exc:
            raise BrokerUnavailableError("Alpaca daily bars unavailable", cause_code="prices") from exc

    async def last_prices(self, symbols: list[str]) -> dict[str, float]:
        """Latest SIP trade prices, using the bot's dash-separated symbols."""
        return await self._last_prices(symbols, timeout=30)

    async def latest_trade_snapshot(self, symbols: list[str]) -> dict[str, tuple[float, datetime | None]]:
        """Keep undated IEX prices for valuation without assuming when they traded."""
        if not symbols:
            return {}
        request = StockLatestTradeRequest(
            symbol_or_symbols=list(dict.fromkeys(s.replace("-", ".") for s in symbols)),
            feed=DataFeed.IEX,
        )
        try:
            trades = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_stock_latest_trade, request), timeout=30,
            )
            result = {}
            for symbol, trade in trades.items():
                try:
                    price = float(getattr(trade, "price", None))
                except (TypeError, ValueError, OverflowError):
                    continue
                timestamp = getattr(trade, "timestamp", None)
                try:
                    aware = isinstance(timestamp, datetime) and timestamp.utcoffset() is not None
                    at = timestamp.astimezone(UTC) if aware else None
                except (TypeError, ValueError, OverflowError):
                    at = None
                result[symbol.replace(".", "-")] = (price, at)
            return result
        except Exception as exc:  # noqa: BLE001 -- sanitize every SDK/transport failure
            raise _price_failure("Alpaca latest trades unavailable", exc) from None

    async def latest_trades(
        self, symbols: list[str], timeout: float = 20.0,
    ) -> dict[str, tuple[float, datetime]]:
        """Fetch timestamped IEX trades under one deadline for all batches."""
        result = {}
        try:
            async with asyncio.timeout(timeout):
                symbols = list(dict.fromkeys(s.replace("-", ".") for s in symbols))
                for offset in range(0, len(symbols), 200):
                    request = StockLatestTradeRequest(
                        symbol_or_symbols=symbols[offset:offset + 200], feed=DataFeed.IEX,
                    )
                    trades = await asyncio.to_thread(self._client.get_stock_latest_trade, request)
                    for symbol, trade in trades.items():
                        timestamp = getattr(trade, "timestamp", None)
                        if not isinstance(symbol, str) or not isinstance(timestamp, datetime):
                            continue
                        try:
                            price = float(getattr(trade, "price", None))
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if not math.isfinite(price) or price <= 0:
                            continue
                        at = timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp.astimezone(UTC)
                        result[symbol.replace(".", "-")] = (price, at)
            return result
        except Exception as exc:  # noqa: BLE001 -- sanitize every SDK/transport failure
            raise _price_failure("Alpaca latest trades unavailable", exc) from None

    async def latest_quotes(self, symbols: list[str], timeout: float = 3.0) -> dict[str, dict]:
        """One bounded IEX quote request, isolated from the normal client's retries.

        At most one daemon worker runs per wrapper; a busy worker means no quote.
        It never uses trading's thread pool, retries or shares an HTTP session.
        Invalid fields remain nullable audit data for the executor to assess.
        """
        if not symbols:
            return {}
        request = StockLatestQuoteRequest(
            symbol_or_symbols=list(dict.fromkeys(s.replace("-", ".") for s in symbols)),
            feed=DataFeed.IEX,
        )

        def fetch():
            # Copy the SDK configuration, including injected offline clients,
            # without changing retries or transport on the shared data client.
            client = copy.copy(self._client)
            client._retry, client._retry_wait, client._retry_codes = 0, 0, ()
            with Session() as session:
                session.mount("https://", _DefaultTimeoutAdapter(max_retries=0))
                session.mount("http://", _DefaultTimeoutAdapter(max_retries=0))
                client._session = session
                return client.get_stock_latest_quote(request)

        try:
            loop = asyncio.get_running_loop()
            future = loop.create_future()
            if not self._quote_lock.acquire(blocking=False):
                return {}

            def deliver(result, error):
                if future.done():
                    return
                if error is not None:
                    future.set_exception(error)
                else:
                    future.set_result(result)

            def worker():
                result, error = None, None
                try:
                    result = fetch()
                except Exception as exc:  # noqa: BLE001 - forward SDK failures to the async caller
                    error = exc
                finally:
                    self._quote_lock.release()
                try:
                    loop.call_soon_threadsafe(deliver, result, error)
                except RuntimeError:
                    pass  # The caller's event loop has already closed.

            try:
                Thread(target=worker, name="alpaca-advisory-quote", daemon=True).start()
            except Exception:
                self._quote_lock.release()
                raise
            quotes = await asyncio.wait_for(future, timeout=timeout)
            result = {}
            for symbol, quote in quotes.items():
                if not isinstance(symbol, str) or quote is None:
                    continue
                fields = {}
                for name, attribute in (("bid", "bid_price"), ("ask", "ask_price")):
                    try:
                        value = float(getattr(quote, attribute, None))
                        fields[name] = value if math.isfinite(value) else None
                    except (TypeError, ValueError, OverflowError):
                        fields[name] = None
                result[symbol.replace(".", "-")] = {
                    **fields, "quote_at": getattr(quote, "timestamp", None),
                    "feed": request.feed.value,
                }
            return result
        except Exception as exc:  # noqa: BLE001 -- sanitize every SDK/transport failure
            raise _price_failure("Alpaca latest quotes unavailable", exc) from None

    async def valuation_prices(self, symbols: list[str]) -> dict[str, float]:
        """Let the read-only cache retain its worker until the SDK call ends.

        The session adapter bounds network operations. Trading keeps its existing
        deadline; the shared valuation cache also bounds individual callers.
        """
        return await self._last_prices(symbols, timeout=None)

    async def _last_prices(self, symbols: list[str], *, timeout: float | None) -> dict[str, float]:
        if not symbols:
            return {}
        request = StockLatestTradeRequest(
            symbol_or_symbols=list(dict.fromkeys(s.replace("-", ".") for s in symbols)),
            feed=DataFeed.IEX,
        )
        try:
            trades = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_stock_latest_trade, request), timeout=timeout
            )
            return {symbol.replace(".", "-"): float(trade.price)
                    for symbol, trade in trades.items()}
        except Exception as exc:  # noqa: BLE001 -- sanitize every SDK/transport failure
            raise _price_failure("Alpaca latest trades unavailable", exc) from None

    async def intraday_closes(self, symbols: list[str], start: datetime, end: datetime,
                              resolution: str) -> dict[str, list[dict]]:
        """Unadjusted closes timestamped when their interval has finished.

        Delayed SIP works on the free plan. The SDK follows all pages when no
        aggregate limit is supplied; all symbols share one paginated request.
        """
        intervals = {"5Min": (5, TimeFrameUnit.Minute),
                     "15Min": (15, TimeFrameUnit.Minute), "1Hour": (1, TimeFrameUnit.Hour)}
        amount, unit = intervals[resolution]
        duration = timedelta(hours=amount) if unit == TimeFrameUnit.Hour else timedelta(minutes=amount)
        start = start.replace(tzinfo=UTC) if start.tzinfo is None else start.astimezone(UTC)
        end = end.replace(tzinfo=UTC) if end.tzinfo is None else end.astimezone(UTC)
        end = min(end, datetime.now(UTC) - timedelta(minutes=20))
        if not symbols or start >= end:
            return {}
        request = StockBarsRequest(
            symbol_or_symbols=list(dict.fromkeys(symbol.replace("-", ".") for symbol in symbols)),
            timeframe=TimeFrame(amount, unit), start=start - duration, end=end,
            adjustment=Adjustment.RAW, feed=DataFeed.SIP, sort=Sort.ASC, limit=None,
        )
        try:
            bars = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_stock_bars, request), timeout=30,
            )
            result = {}
            for symbol, rows in bars.data.items():
                closes = []
                for row in rows:
                    opened = row.timestamp
                    opened = opened.replace(tzinfo=UTC) if opened.tzinfo is None else opened.astimezone(UTC)
                    closed = opened + duration
                    if start <= closed <= end:
                        closes.append({"at": closed, "close": float(row.close)})
                result[symbol.replace(".", "-")] = closes
            return result
        except Exception as exc:
            raise BrokerUnavailableError("Alpaca intraday bars unavailable") from exc
