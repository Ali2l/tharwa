"""Crypto data source using ccxt async API.

Wraps ccxt's unified async exchange interface to provide market data
for crypto pairs. Defaults to Binance testnet (sandbox mode).

Symbol format: ccxt standard — e.g. "BTC/USDT", "ETH/USDT".
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import ccxt.async_support as ccxt_async

from mrmrktkt.core.circuit_breaker import CircuitBreaker
from mrmrktkt.data.base import MarketData, Quote

logger = logging.getLogger(__name__)


class CcxtDataSource:
    """Crypto market data source backed by a ccxt async exchange.

    Implements the DataSource protocol (connect/disconnect/fetch) plus
    additional methods for historical OHLCV and real-time quotes.

    Args:
        exchange_id: ccxt exchange identifier (default "binance").
        sandbox: If True, connect to the exchange's testnet/sandbox.
        exchange_options: Extra kwargs forwarded to the exchange constructor.
    """

    def __init__(
        self,
        exchange_id: str = "binance",
        sandbox: bool = True,
        exchange_options: dict[str, Any] | None = None,
    ) -> None:
        cls = getattr(ccxt_async, exchange_id, None)
        if cls is None:
            raise ValueError(f"Unknown ccxt exchange: {exchange_id}")

        opts: dict[str, Any] = {
            "enableRateLimit": True,
            **(exchange_options or {}),
        }
        self._exchange: ccxt_async.Exchange = cls(opts)

        if sandbox:
            self._exchange.set_sandbox_mode(True)

        self._exchange_id = exchange_id
        self._sandbox = sandbox
        self._connected = False

        # Circuit breaker: 5 consecutive failures -> open for 90 seconds
        self._cb = CircuitBreaker(failure_threshold=5, recovery_timeout=90.0)

        # Symbols confirmed invalid on this exchange — skip without hitting circuit breaker
        self._bad_symbols: set[str] = set()

    @property
    def bad_symbols(self) -> set[str]:
        """Symbols blacklisted this session due to BadSymbol errors."""
        return self._bad_symbols

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    async def connect(self) -> None:
        """Load exchange markets and mark source as ready."""
        try:
            await self._exchange.load_markets()
            self._connected = True
            market_count = len(self._exchange.markets)
            mode = "sandbox" if self._sandbox else "live"
            logger.info(
                "CcxtDataSource connected to %s (%s) — %d markets loaded",
                self._exchange_id,
                mode,
                market_count,
            )
        except Exception:
            logger.exception("Failed to connect CcxtDataSource to %s", self._exchange_id)
            raise

    async def disconnect(self) -> None:
        """Close the underlying exchange connection."""
        try:
            await self._exchange.close()
            self._connected = False
            logger.info("CcxtDataSource disconnected from %s", self._exchange_id)
        except Exception:
            logger.exception("Error closing CcxtDataSource")

    # ------------------------------------------------------------------ #
    # DataSource protocol
    # ------------------------------------------------------------------ #

    async def fetch(self, symbols: list[str]) -> list[MarketData]:
        """Fetch latest ticker data for each symbol, returned as MarketData.

        Symbols that fail individually are logged and skipped. If the
        circuit breaker is open, all symbols are skipped until recovery.
        """
        results: list[MarketData] = []
        for symbol in symbols:
            if symbol in self._bad_symbols:
                continue
            if not self._cb.is_available():
                logger.warning(
                    "CcxtDataSource circuit breaker OPEN, skipping %s", symbol
                )
                continue
            try:
                ticker = await self._exchange.fetch_ticker(symbol)
                md = self._ticker_to_market_data(symbol, ticker)
                if md is not None:
                    results.append(md)
                self._cb.record_success()
            except ccxt_async.BadSymbol:
                self._bad_symbols.add(symbol)
                logger.warning(
                    "Symbol not available on exchange, blacklisted for session: %s", symbol
                )
            except Exception:
                self._cb.record_failure()
                logger.exception("Failed to fetch ticker for %s", symbol)
        return results

    # ------------------------------------------------------------------ #
    # Extended methods
    # ------------------------------------------------------------------ #

    async def fetch_history(
        self,
        symbol: str,
        timeframe: str = "1d",
        limit: int = 365,
    ) -> list[MarketData]:
        """Fetch historical OHLCV candles for a symbol.

        Args:
            symbol: ccxt symbol (e.g. "BTC/USDT").
            timeframe: ccxt timeframe string (e.g. "1m", "5m", "1h", "1d").
            limit: Maximum number of candles to return.

        Returns:
            List of MarketData ordered oldest-first. Empty list on failure.
        """
        if symbol in self._bad_symbols:
            return []

        if not self._cb.is_available():
            logger.warning(
                "CcxtDataSource circuit breaker OPEN, skipping history for %s",
                symbol,
            )
            return []

        try:
            # ccxt returns [[timestamp_ms, open, high, low, close, volume], ...]
            candles = await self._exchange.fetch_ohlcv(
                symbol, timeframe=timeframe, limit=limit
            )
            if not candles:
                return []

            results: list[MarketData] = []
            for candle in candles:
                ts_ms, o, h, l, c, v = candle  # noqa: E741
                results.append(
                    MarketData(
                        symbol=symbol,
                        open=float(o),
                        high=float(h),
                        low=float(l),
                        close=float(c),
                        volume=int(v) if v is not None else 0,
                        timeframe=timeframe,
                        timestamp=datetime.fromtimestamp(
                            ts_ms / 1000.0, tz=timezone.utc
                        ),
                    )
                )

            self._cb.record_success()
            logger.debug(
                "Fetched %d %s candles for %s", len(results), timeframe, symbol
            )
            return results

        except ccxt_async.BadSymbol:
            self._bad_symbols.add(symbol)
            logger.warning(
                "Symbol not available on exchange, blacklisted for session: %s", symbol
            )
            return []
        except Exception:
            self._cb.record_failure()
            logger.exception(
                "Error fetching OHLCV history for %s (%s)", symbol, timeframe
            )
            return []

    async def fetch_quote(self, symbol: str) -> Quote | None:
        """Fetch a real-time quote (bid/ask/last/volume) for a symbol.

        Returns None if the fetch fails or the circuit breaker is open.
        """
        if symbol in self._bad_symbols:
            return None

        if not self._cb.is_available():
            logger.warning(
                "CcxtDataSource circuit breaker OPEN, skipping quote for %s",
                symbol,
            )
            return None

        try:
            ticker = await self._exchange.fetch_ticker(symbol)
            quote = Quote(
                symbol=symbol,
                bid=float(ticker.get("bid") or ticker.get("last") or 0.0),
                ask=float(ticker.get("ask") or ticker.get("last") or 0.0),
                last=float(ticker.get("last") or 0.0),
                volume=int(ticker.get("quoteVolume") or ticker.get("baseVolume") or 0),
                timestamp=self._parse_ticker_timestamp(ticker),
            )
            self._cb.record_success()
            return quote

        except ccxt_async.BadSymbol:
            self._bad_symbols.add(symbol)
            logger.warning(
                "Symbol not available on exchange, blacklisted for session: %s", symbol
            )
            return None
        except Exception:
            self._cb.record_failure()
            logger.exception("Error fetching quote for %s", symbol)
            return None

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _ticker_to_market_data(
        symbol: str, ticker: dict[str, Any]
    ) -> MarketData | None:
        """Convert a ccxt ticker dict to MarketData.

        Many exchanges provide OHLCV fields directly on the ticker;
        we fall back to last price for missing open/high/low.
        """
        last = ticker.get("last")
        if last is None:
            return None

        last = float(last)
        return MarketData(
            symbol=symbol,
            open=float(ticker.get("open") or last),
            high=float(ticker.get("high") or last),
            low=float(ticker.get("low") or last),
            close=last,
            volume=int(ticker.get("quoteVolume") or ticker.get("baseVolume") or 0),
            timeframe="1d",
            timestamp=CcxtDataSource._parse_ticker_timestamp(ticker),
        )

    @staticmethod
    def _parse_ticker_timestamp(ticker: dict[str, Any]) -> datetime:
        """Extract a UTC datetime from a ccxt ticker's timestamp field."""
        ts = ticker.get("timestamp")
        if ts is not None:
            return datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc)
        return datetime.now(timezone.utc)
