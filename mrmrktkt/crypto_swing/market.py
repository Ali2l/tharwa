"""Unauthenticated Binance spot data, with closed-bar and monthly-member caches.

The backtest ranked exchange pairs by 30-day volume after excluding stablecoins,
wrapped and leveraged tokens. The independent market-value gate is a deliberate,
safer deviation added after the first live run met tokenised stocks. It can also
exclude a very small crypto coin during a volume spike.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import requests

from mrmrktkt.core.config import CryptoSwingConfig
from mrmrktkt.crypto_swing.rules import drop_unclosed, utc, valid_candles
from mrmrktkt.data.base import MarketData
from mrmrktkt.data.crypto_universe import (
    _EXCLUDE_SYMBOLS,
    fetch_crypto_market_cap_bases,
)

logger = logging.getLogger(__name__)
SKIP_CATEGORIES = ("not crypto", "excluded", "young listing", "data quality", "unsupported symbol")
_UNIVERSE_POLICY_VERSION = 2

# The study's additional fiat/stable-value and wrapped exclusions. No research imports.
_STUDY_EXCLUSIONS = {
    "PAX", "USDSB", "RLUSD", "AEUR", "EURI", "EUR", "GBP", "AUD", "TRY", "BRL", "RUB", "ZAR",
    "UAH", "NGN", "BIDR", "IDRT", "BVND", "BKRW", "XUSD", "USDQ", "CUSD", "VAI", "USDK", "MXN",
    "ARS", "COP", "JPY", "PLN", "RON", "CZK", "U", "RWUSD", "USDSOLD", "BETH", "WNXM", "SOLVBTC",
    "FBTC", "BBTC", "RENBTC", "HBTC",
}


def with_cause(error: Exception, cause_code: str) -> Exception:
    """Attach a catalogue cause where a failure originates, retaining its type."""
    error.cause_code = cause_code
    return error


class CandleQualityError(ValueError):
    """Decoded daily history is unusable; transport/JSON errors are separate."""


class BinancePublic:
    def __init__(self, cache_dir: Path, session=None) -> None:
        self.cache_dir = Path(cache_dir)
        self.session = session if session is not None else requests.Session()
        self._owned_session = session is None
        self._lock = asyncio.Lock()
        self._last_request = 0.0
        self._now = None
        self.running = lambda: True
        self.untradable: set[str] = set()
        self.tradable_pairs: set[str] | None = None
        self.universe_errors: dict[str, str] = {}
        self.universe_skipped: dict[str, str] = {}
        self.universe_skip_categories: dict[str, str] = {}
        self.universe_warnings: list[str] = []
        self.universe_warning_pairs: list[str] = []
        self.universe_warning_day: str | None = None
        self.universe_build: dict | None = None

    def _skip(self, pair, reason, category):
        self.universe_skipped[pair] = reason
        self.universe_skip_categories[pair] = category

    def skip_counts(self):
        return {category: sum(value == category for value in self.universe_skip_categories.values())
                for category in SKIP_CATEGORIES}

    async def close(self) -> None:
        if self._owned_session:
            await asyncio.to_thread(self.session.close)

    def _read(self, name):
        try:
            return json.loads((self.cache_dir / name).read_text())
        except (OSError, ValueError):
            return None

    def _write(self, name, value):
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self.cache_dir / name
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value))
        temporary.replace(path)

    async def _get(self, endpoint, params):
        # Serialize the Session and cap public REST traffic at eight requests/sec.
        async with self._lock:
            await asyncio.sleep(max(0, self._last_request + 0.125 - time.monotonic()))
            if not self.running():
                raise with_cause(RuntimeError("Crypto market stopped"), "off")
            self._last_request = time.monotonic()

            def fetch():
                response = self.session.get(
                    "https://data-api.binance.vision/api/v3/" + endpoint,
                    params=params, headers={"User-Agent": "Mozilla/5.0 (compatible; market-data/1.0)"},
                    timeout=30,
                )
                response.raise_for_status()
                return response.json()

            try:
                return await asyncio.to_thread(fetch)
            except requests.RequestException as exc:
                raise with_cause(exc, "network")

    @staticmethod
    def _symbol(pair):
        if not re.fullmatch(r"[A-Z0-9]+/USDT", pair):
            raise ValueError(f"Not a USDT spot pair: {pair}")
        return pair.replace("/", "")

    async def _rows(self, pair, limit, now):
        symbol = self._symbol(pair)
        day = utc(now).replace(hour=0, minute=0, second=0, microsecond=0)
        name = f"klines-{symbol}.json"
        cached = self._read(name)
        if (isinstance(cached, dict) and cached.get("day") == day.isoformat()
                and cached.get("limit", 0) >= limit):
            try:
                return self._validated_rows(pair, cached.get("rows"), day)[-limit:]
            except CandleQualityError:
                # Old caches may contain malformed/stale responses. Fetch again so
                # a failed attempt cannot poison every retry for this UTC date.
                pass
        rows = await self._get("klines", {"symbol": symbol, "interval": "1d",
                                         "endTime": int(day.timestamp() * 1000) - 1,
                                         "limit": min(1000, limit)})
        rows = self._validated_rows(pair, rows, day)
        self._write(name, {"day": day.isoformat(), "limit": limit, "rows": rows})
        return rows[-limit:]

    def _validated_rows(self, pair, rows, day):
        try:
            if (not isinstance(rows, list)
                    or any(not isinstance(r, (list, tuple)) or len(r) < 8 for r in rows)):
                raise ValueError(f"Invalid klines for {pair}")
            # Discard only still-forming bars; malformed closed bars are data failures.
            rows = [r for r in rows if int(r[0]) < int(day.timestamp() * 1000)]
            candles = self._candles(pair, rows)
            if (not valid_candles(candles)
                    or utc(candles[-1].timestamp).date() != day.date() - timedelta(days=1)):
                raise ValueError("Closed daily bars missing, invalid, or stale")
            if any(not math.isfinite(float(r[7])) or float(r[7]) < 0 for r in rows):
                raise ValueError("Invalid quote volume")
            return rows
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            # Only decoded rows reach here: an undecodable HTTP response must abort.
            raise CandleQualityError(str(exc)) from exc

    async def _rank_candidates(self, eligible):
        rows = await self._get("ticker/24hr", {})
        if not isinstance(rows, list):
            raise with_cause(TypeError("24-hour universe ticker unavailable"), "coin_list")
        symbols = {self._symbol(pair): pair for pair in eligible}
        volumes = {}
        for row in rows:
            if not isinstance(row, dict):
                raise with_cause(TypeError("Invalid 24-hour universe ticker"), "coin_list")
            pair = symbols.get(row.get("symbol"))
            if pair is None:
                continue
            try:
                volume = float(row["quoteVolume"])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise with_cause(ValueError(f"Invalid 24-hour quote volume: {pair}"), "coin_list") from exc
            if pair in volumes or not math.isfinite(volume) or volume < 0:
                raise with_cause(ValueError(f"Invalid or duplicate 24-hour quote volume: {pair}"), "coin_list")
            volumes[pair] = volume
        missing = sorted(set(eligible) - volumes.keys())
        if missing:
            raise with_cause(ValueError(f"24-hour universe ticker missing: {', '.join(missing[:5])}"), "coin_list")
        return sorted(volumes, key=lambda pair: (-volumes[pair], pair))

    @staticmethod
    def _candles(pair, rows):
        return [MarketData(pair, float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                           float(r[5]), timestamp=datetime.fromtimestamp(int(r[0]) / 1000, UTC))
                for r in rows]

    async def daily_candles(self, pair: str, limit: int = 500) -> list[MarketData]:
        return self._candles(pair, await self._rows(pair, limit, self._now or datetime.now(UTC)))

    async def intraday_closes(self, pairs: list[str], start: datetime, end: datetime,
                              resolution: str) -> dict[str, list[dict]]:
        """Read paginated public bars without touching trading or disk caches."""
        interval = {"5Min": "5m", "15Min": "15m", "1Hour": "1h"}[resolution]
        interval_ms = {"5Min": 5, "15Min": 15, "1Hour": 60}[resolution] * 60_000
        start_ms, end_ms = int(utc(start).timestamp() * 1000), int(utc(end).timestamp() * 1000)
        result = {}
        for pair in sorted(set(pairs)):
            symbol, cursor, closes = self._symbol(pair), start_ms - interval_ms, {}
            while cursor < end_ms:
                rows = await self._get("klines", {
                    "symbol": symbol, "interval": interval, "startTime": cursor,
                    "endTime": end_ms, "limit": 1000,
                })
                if not isinstance(rows, list):
                    raise TypeError("Public intraday bars are unavailable")
                if not rows:
                    break
                last_open = None
                for row in rows:
                    if not isinstance(row, (list, tuple)) or len(row) < 7:
                        raise ValueError("Public intraday bars are invalid")
                    opened, closed, price = int(row[0]), int(row[6]), float(row[4])
                    if opened < cursor or closed < opened or not math.isfinite(price) or price <= 0:
                        raise ValueError("Public intraday bars are invalid")
                    last_open = max(opened, last_open if last_open is not None else opened)
                    if start_ms <= closed <= end_ms:
                        closes[closed] = price
                if last_open is None or last_open < cursor:
                    raise ValueError("Public intraday pagination did not advance")
                cursor = last_open + 1
                if len(rows) < 1000:
                    break
            result[pair] = [{"at": datetime.fromtimestamp(at / 1000, UTC), "close": price}
                            for at, price in sorted(closes.items())]
        return result

    async def last_prices(self, pairs: list[str]) -> dict[str, float]:
        if not pairs:
            return {}
        symbols = {self._symbol(pair): pair for pair in pairs}
        # A fresh request for every execution. Disk ticker snapshots are audit-only.
        # An exchange-wide public snapshot avoids one delisted symbol invalidating
        # the entire batch request. Only requested pairs leave this method.
        rows = await self._get("ticker/price", {})
        if not isinstance(rows, list):
            raise with_cause(TypeError("Latest prices unavailable"), "prices")
        result = {}
        for row in rows:
            if row.get("symbol") in symbols:
                price = float(row["price"])
                if math.isfinite(price) and price > 0:
                    result[symbols[row["symbol"]]] = price
        self._write("last-prices.json", {"at": datetime.now(UTC).isoformat(), "prices": result})
        return result

    async def universe(self, now: datetime, cfg: CryptoSwingConfig, *, attempt: int = 1,
                       offered: set[str] | None = None) -> list[str]:
        self._now = now = utc(now)
        self.universe_errors = {}
        self.universe_skipped = {}
        self.universe_skip_categories = {}
        self.universe_warnings = []
        self.universe_warning_pairs = []
        self.universe_warning_day = None
        self.universe_build = None
        if cfg.coins:
            # Fixed membership does not consult rankings or the monthly list cache.
            # Do not declare off-list legacy holdings untradable: the sleeve still
            # needs their history to manage ordinary trend exits.
            self.untradable = set()
            self.tradable_pairs = None
            members = [coin + "/USDT" for coin in cfg.coins]
            required_history = max(365, cfg.min_history_days, cfg.min_candles, cfg.atr_period + 2)
            for coin, pair in zip(cfg.coins, members, strict=True):
                if offered is not None and pair not in offered:
                    self._skip(pair, f"{coin} is not an active tradable asset at Alpaca", "excluded")
                    continue
                try:
                    candles = drop_unclosed(await self.daily_candles(
                        pair, limit=max(500, required_history + 1)), now)
                    if (not valid_candles(candles)
                            or utc(candles[-1].timestamp).date() != now.date() - timedelta(days=1)):
                        raise ValueError("daily candles are missing, invalid, or stale")
                    if len(candles) < required_history:
                        raise ValueError("daily candle history is too short")
                except Exception:  # noqa: BLE001 - one configured coin must not stop the others
                    self._skip(pair, f"{coin} has no usable daily candle history", "data quality")
            return members
        day, month = now.date().isoformat(), now.strftime("%Y-%m")
        cache_name = f"universe-{'alpaca-' if offered is not None else ''}{month}.json"
        # No current asset list means no entries, while the sleeve still processes
        # existing holdings with Binance history and Alpaca execution quotes.
        if offered == set():
            return []
        info = self._read("exchange.json")
        if not info or info.get("day") != day:
            payload = await self._get("exchangeInfo", {"permissions": "SPOT"})
            if not isinstance(payload, dict) or not payload.get("symbols"):
                raise with_cause(ValueError("Spot universe unavailable"), "coin_list")
            info = {"day": day, "symbols": payload["symbols"]}
            self._write("exchange.json", info)
        # Even a cached monthly membership must pass today's independent asset gate.
        # This strict API never uses the legacy module's static or expired fallback.
        try:
            crypto_bases = set(await fetch_crypto_market_cap_bases(cfg.market_cap_pool))
        except Exception as exc:  # noqa: BLE001 - preserve failure type while tagging its source
            raise with_cause(exc, "ranking")
        if len(crypto_bases) < 100:
            raise with_cause(OSError("Crypto market-value list unavailable: fewer than 100 coins"), "ranking")
        entries = [r for r in info["symbols"] if r.get("quoteAsset") == "USDT"]
        bases = {r["baseAsset"] for r in entries}
        excluded = _EXCLUDE_SYMBOLS | _STUDY_EXCLUSIONS | set(cfg.exclude_bases)
        pattern = re.compile(cfg.exclude_base_regex) if cfg.exclude_base_regex else None
        eligible = []
        self.untradable = set()
        self.tradable_pairs = set()
        for row in entries:
            base = row["baseAsset"]
            pair = base + "/USDT"
            if row.get("status") != "TRADING" or not row.get("isSpotTradingAllowed", False):
                self.untradable.add(pair)
                continue
            if not re.fullmatch(r"[A-Z0-9]+", base):
                self._skip(pair, "Unsupported base asset (requires [A-Z0-9]+)", "unsupported symbol")
                continue
            # Investment eligibility is not exchange tradability: held coins retain
            # the ordinary exit/missing-data rules after failing an asset gate.
            self.tradable_pairs.add(pair)
            leveraged = re.fullmatch(r"(.+?)(UP|DOWN|BULL|BEAR)", base)
            if (base in excluded or (pattern and pattern.search(base))
                    or (leveraged and leveraged[1] in bases)):
                self._skip(pair, "Excluded base asset", "excluded")
                continue
            if base not in crypto_bases:
                self._skip(pair, f"not in the top-{cfg.market_cap_pool} crypto list by market value",
                           "not crypto")
                continue
            if offered is not None and pair not in offered:
                self._skip(pair, "Not offered by Alpaca", "excluded")
                continue
            eligible.append(pair)
        cached = self._read(cache_name)
        if (cached and (cached.get("policy_version") != _UNIVERSE_POLICY_VERSION
                       or (offered is not None and cached.get("offered") != sorted(offered))
                       or "Binance klines HTTP 400 (invalid symbol)" in cached.get("skipped", {}).values())):
            # Pre-gate caches can include stocks; old ambiguous HTTP 400 exclusions
            # also cannot establish safe membership. Rebuild those snapshots.
            cached = None
        members = cached.get("members") if cached else None
        if members is not None:
            # Only history/confirmed-symbol exclusions survive from the build.
            # Asset eligibility is recomputed so old not-crypto reasons never poison
            # a newly eligible coin. Monthly membership itself is never refilled.
            for pair, category in cached.get("skip_categories", {}).items():
                if pair in eligible and category in ("young listing", "data quality", "unsupported symbol"):
                    self._skip(pair, cached["skipped"][pair], category)
                    if category == "unsupported symbol":
                        self.tradable_pairs.discard(pair)
            members = [pair for pair in members if pair in eligible][:cfg.universe_size]
            self.universe_build = cached.get("build")
            self.universe_warnings = cached.get("warnings", [])
            self.universe_warning_pairs = cached.get("warning_pairs", [])
            self.universe_warning_day = cached.get("warning_day")
            candidates, protected = members, set()
        else:
            # Status, exclusions and crypto classification precede both ranking and
            # the candidate cap; a stock or stablecoin cannot consume either slot.
            ranked = await self._rank_candidates(eligible)
            protected = set(ranked[:2 * cfg.universe_size])
            candidates = ranked[:cfg.universe_candidate_pool] if cfg.universe_candidate_pool else ranked
        volumes = {}
        for pair in candidates:
            if pair in self.untradable or pair in self.universe_skipped:
                continue
            try:
                rows = await self._rows(pair, max(500, cfg.min_history_days), now)
                # _rows has already proved these bars are nonempty, contiguous,
                # valid and end yesterday. A young listing is not an outage.
                if len(rows) < cfg.min_history_days:
                    self._skip(pair, f"listed {len(rows)} days ago", "young listing")
                    continue
                quote = [float(r[7]) for r in rows[-30:]]
                try:
                    volumes[pair] = math.fsum(quote)
                except OverflowError as exc:
                    raise CandleQualityError("Invalid total quote volume") from exc
            except CandleQualityError as exc:
                if members is not None:
                    self.universe_errors[pair] = str(exc)
                    continue
                self._skip(pair, str(exc), "data quality")
                if pair in protected:
                    detail = (f"{pair}: protected top {2 * cfg.universe_size} "
                              f"by 24-hour quote volume: {exc}")
                    if attempt <= cfg.universe_guard_attempts:
                        raise with_cause(ValueError(f"Monthly universe incomplete: {detail}"), "month_list") from exc
                    warning = (f"WARNING: {detail}; skipped after universe guard exhausted "
                               f"on {day}, attempt {attempt}")
                    self.universe_warnings.append(warning)
                    self.universe_warning_pairs.append(pair)
                    self.universe_warning_day = day
                    logger.warning("%s", warning)
            except Exception as exc:
                invalid_symbol = False
                if (isinstance(exc, requests.HTTPError) and exc.response is not None
                        and exc.response.status_code == 400):
                    try:
                        error = exc.response.json()
                        invalid_symbol = (isinstance(error, dict)
                                          and type(error.get("code")) is int
                                          and error["code"] == -1121)
                    except (TypeError, ValueError):
                        pass  # An undecodable error cannot establish a delisting.
                if invalid_symbol:
                    self._skip(pair, "Binance klines HTTP 400 -1121 (invalid symbol)", "unsupported symbol")
                    self.tradable_pairs.discard(pair)
                    continue
                # Transport and undecodable responses never become skippable just
                # because the daily guard budget has been exhausted.
                if members is None:
                    raise with_cause(ValueError(f"Monthly universe incomplete: {pair}: {exc}"), "month_list") from exc
                self.universe_errors[pair] = str(exc)
        build = self.universe_build
        if members is None:
            members = sorted(volumes, key=lambda p: (-volumes[p], p))[:cfg.universe_size]
            if len(members) < cfg.universe_size and offered is None:
                raise with_cause(ValueError(f"Monthly universe incomplete: only {len(members)} eligible pairs; "
                                            f"requires {cfg.universe_size}"), "month_list")
            build = {"month": month, "members": list(members), "skip_counts": self.skip_counts()}
        snapshot = {
            "policy_version": _UNIVERSE_POLICY_VERSION,
            "members": members, "skipped": self.universe_skipped,
            "skip_categories": self.universe_skip_categories,
            "build": build, "warnings": self.universe_warnings,
            "warning_day": self.universe_warning_day,
            "warning_pairs": self.universe_warning_pairs,
        }
        if offered is not None:
            snapshot["offered"] = sorted(offered)
        if snapshot != cached:
            self._write(cache_name, snapshot)
        self.universe_build = build
        # Membership stays monthly; entry priority uses today's 30 closed days.
        return sorted((p for p in members if p not in self.universe_skipped),
                      key=lambda p: (-volumes.get(p, -1), p))
