"""Yahoo Finance data source using yfinance library."""
import asyncio
import logging
from functools import partial

import yfinance as yf

from mrmrktkt.data.base import DataSource, MarketData, FundamentalData, EarningsInfo
from mrmrktkt.core.circuit_breaker import CircuitBreaker, RateLimiter

logger = logging.getLogger(__name__)


class YahooFinanceSource:
    """Yahoo Finance data source. Implements DataSource protocol.

    Uses yfinance library (synchronous) wrapped in asyncio.to_thread
    to avoid blocking the event loop.
    """

    def __init__(self) -> None:
        # 5 calls per second to avoid Yahoo Finance rate-limiting
        self._limiter = RateLimiter(max_calls=5, period=1.0)
        # Primary data source: allow 5 consecutive failures before opening (2 min recovery)
        self._circuit_breaker = CircuitBreaker(failure_threshold=5, recovery_timeout=120.0)

    async def _acquire(self) -> None:
        """Wait until a rate-limit slot is available."""
        while not await self._limiter.acquire():
            await asyncio.sleep(0.1)

    async def connect(self) -> None:
        logger.info("YahooFinanceSource ready (no persistent connection needed)")

    async def disconnect(self) -> None:
        pass

    async def fetch(self, symbols: list[str]) -> list[MarketData]:
        """Fetch latest OHLCV data for given symbols."""
        results = []
        for symbol in symbols:
            if not self._circuit_breaker.is_available():
                logger.warning("Yahoo Finance circuit breaker OPEN, skipping %s", symbol)
                continue
            try:
                await self._acquire()
                data = await asyncio.to_thread(self._fetch_one, symbol)
                if data:
                    results.append(data)
            except Exception:
                logger.exception("Failed to fetch data for %s", symbol)
        return results

    def _fetch_one(self, symbol: str) -> MarketData | None:
        try:
            ticker = yf.Ticker(symbol)
            info = ticker.info
            result = MarketData(
                symbol=info.get("symbol", symbol),
                open=info.get("open", 0.0) or 0.0,
                high=info.get("dayHigh", 0.0) or 0.0,
                low=info.get("dayLow", 0.0) or 0.0,
                close=info.get("currentPrice", 0.0) or 0.0,
                volume=info.get("volume", 0) or 0,
            )
            self._circuit_breaker.record_success()
            return result
        except Exception:
            self._circuit_breaker.record_failure()
            logger.exception("Error fetching %s from Yahoo Finance", symbol)
            return None

    async def get_fundamentals(self, symbol: str) -> FundamentalData:
        """Fetch fundamental data for a symbol."""
        if not self._circuit_breaker.is_available():
            logger.warning("Yahoo Finance circuit breaker OPEN, skipping fundamentals for %s", symbol)
            return FundamentalData(symbol=symbol)
        await self._acquire()
        return await asyncio.to_thread(self._get_fundamentals_sync, symbol)

    def _get_fundamentals_sync(self, symbol: str) -> FundamentalData:
        try:
            ticker = yf.Ticker(symbol)
            info = ticker.info
            self._circuit_breaker.record_success()
        except Exception:
            self._circuit_breaker.record_failure()
            logger.exception("Error fetching fundamentals for %s", symbol)
            info = {"symbol": symbol}

        return FundamentalData(
            symbol=info.get("symbol", symbol),
            pe_ratio=info.get("trailingPE"),
            eps=info.get("trailingEps"),
            revenue_growth=info.get("revenueGrowth"),
            profit_margin=info.get("profitMargins"),
            debt_to_equity=info.get("debtToEquity") / 100.0 if info.get("debtToEquity") is not None else None,
            free_cash_flow=info.get("freeCashflow"),
            market_cap=info.get("marketCap"),
            total_debt=info.get("totalDebt"),
            total_revenue=info.get("totalRevenue"),
            interest_income=info.get("interestIncome"),
            accounts_receivable=info.get("receivablesShort"),
            cash_and_securities=info.get("cashAndCashEquivalentsAndShortTermInvestments"),
            sector=info.get("sector", ""),
            sub_industry=info.get("industry", ""),
        )

    async def get_earnings(self, symbol: str) -> EarningsInfo:
        """Fetch earnings calendar and surprise data."""
        if not self._circuit_breaker.is_available():
            logger.warning("Yahoo Finance circuit breaker OPEN, skipping earnings for %s", symbol)
            return EarningsInfo(symbol=symbol)
        await self._acquire()
        return await asyncio.to_thread(self._get_earnings_sync, symbol)

    def _get_earnings_sync(self, symbol: str) -> EarningsInfo:
        try:
            ticker = yf.Ticker(symbol)
            cal = ticker.calendar
            info = ticker.info

            next_date = None
            if cal is not None:
                if isinstance(cal, dict):
                    # Newer yfinance returns a dict
                    dates = cal.get("Earnings Date", [])
                    if dates:
                        next_date = dates[0] if not isinstance(dates, str) else dates
                elif hasattr(cal, "empty") and not cal.empty:
                    # Older yfinance returns a DataFrame
                    if "Earnings Date" in cal.index:
                        dates = cal.loc["Earnings Date"]
                        if len(dates) > 0:
                            next_date = dates.iloc[0]

            self._circuit_breaker.record_success()
            return EarningsInfo(
                symbol=symbol,
                next_earnings_date=next_date,
                last_eps_surprise=info.get("earningsQuarterlyGrowth"),
                last_eps_actual=info.get("trailingEps"),
            )
        except Exception:
            self._circuit_breaker.record_failure()
            logger.exception("Error fetching earnings for %s", symbol)
            return EarningsInfo(symbol=symbol)

    async def fetch_history(self, symbol: str, period: str = "1y", interval: str = "1d") -> list[MarketData]:
        """Fetch historical OHLCV data for a symbol.

        Args:
            symbol: Ticker symbol (e.g. "AAPL").
            period: yfinance period string (e.g. "1y", "6mo", "3mo").
            interval: yfinance interval string (e.g. "1d", "1h", "5m").

        Returns:
            List of MarketData, one per trading day, ordered oldest-first.
            Returns an empty list on any failure.
        """
        if not self._circuit_breaker.is_available():
            logger.warning("Yahoo Finance circuit breaker OPEN, skipping history for %s", symbol)
            return []
        await self._acquire()
        try:
            df = await asyncio.to_thread(
                lambda: yf.Ticker(symbol).history(period=period, interval=interval)
            )
            if df is None or df.empty:
                return []
            results: list[MarketData] = []
            for ts, row in df.iterrows():
                # DatetimeIndex entries may be tz-aware or tz-naive; normalise to UTC.
                if hasattr(ts, "tzinfo") and ts.tzinfo is not None:
                    from datetime import timezone as _tz
                    dt = ts.to_pydatetime().astimezone(_tz.utc)
                else:
                    from datetime import timezone as _tz
                    dt = ts.to_pydatetime().replace(tzinfo=_tz.utc)
                results.append(
                    MarketData(
                        symbol=symbol,
                        open=float(row["Open"]),
                        high=float(row["High"]),
                        low=float(row["Low"]),
                        close=float(row["Close"]),
                        volume=int(row["Volume"]),
                        timeframe=interval,
                        timestamp=dt,
                    )
                )
            self._circuit_breaker.record_success()
            return results
        except Exception:
            self._circuit_breaker.record_failure()
            logger.exception("Error fetching history for %s", symbol)
            return []

    async def fetch_vix(self) -> float:
        """Fetch current VIX level.

        Returns:
            Latest VIX value, or 0.0 on failure.
        """
        if not self._circuit_breaker.is_available():
            logger.warning("Yahoo Finance circuit breaker OPEN, skipping VIX fetch")
            return 0.0
        await self._acquire()
        try:
            info = await asyncio.to_thread(lambda: yf.Ticker("^VIX").info)
            value = float(info.get("regularMarketPrice") or info.get("currentPrice") or 0.0)
            self._circuit_breaker.record_success()
            return value
        except Exception:
            self._circuit_breaker.record_failure()
            logger.exception("Error fetching VIX")
            return 0.0
