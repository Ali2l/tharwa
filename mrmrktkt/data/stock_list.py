"""Broker-eligible, liquid Hunting stocks and a shared per-run price snapshot."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import re
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from mrmrktkt.data.alpaca_bars import DailyBarFrames
from mrmrktkt.data.universes import fetch_stock_universe, format_stock_index_status

logger = logging.getLogger(__name__)
_ASSET_CACHE_TTL = 7 * 86400
_ASSET_NOTES = {
    "fresh": "Broker asset list: fresh.",
    "cached": "Broker asset list: using cached eligibility (up to 7 days old).",
    "unavailable": "Broker asset list unavailable; no usable cached eligibility.",
    "not_requested": "Broker asset list not requested; the required stock index list is unavailable.",
}
BROKER_ASSET_NOTES = frozenset(_ASSET_NOTES.values())
_UNAVAILABLE_REASONS = {
    "indexes": "Stock list unavailable: required S&P 500 index list is unavailable",
    "broker": "Stock list unavailable: broker asset list has no usable cached eligibility",
    "filters": "Stock list unavailable: no index stocks passed broker eligibility and market-data filters",
}
STOCK_LIST_UNAVAILABLE_NOTES = frozenset(_UNAVAILABLE_REASONS.values())


def _symbol(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().upper().replace(".", "-")
    return value if re.fullmatch(r"[A-Z][A-Z0-9]{0,9}(?:-[A-Z0-9]{1,4})?", value) else None


class StockListProvider:
    def __init__(self, bars, data_dir: Path, assets_fn, min_dollar_volume_usd: float) -> None:
        self.bars, self.data_dir, self.assets_fn = bars, Path(data_dir), assets_fn
        self.min_dollar_volume_usd = min_dollar_volume_usd
        self._at = None
        self._snapshot = None
        self._symbols: set[str] = set()
        self._lookback = 0
        self._lock = asyncio.Lock()
        self._error = None
        self.index_status: dict[str, str] = {}
        self.asset_status = "not_requested"
        self.unavailable_reason: str | None = None

    @property
    def source_note(self) -> str | None:
        return format_stock_index_status(self.index_status) if self.index_status else None

    @property
    def broker_asset_note(self) -> str:
        return _ASSET_NOTES[self.asset_status]

    def _cached_eligibility(self, now: datetime) -> set[str]:
        try:
            entry = json.loads((self.data_dir / "broker_asset_eligibility.json").read_text(encoding="utf-8"))
            if not isinstance(entry, dict) or entry.get("version") != 1:
                return set()
            fetched_at, symbols = entry.get("fetched_at"), entry.get("symbols")
            if type(fetched_at) not in (int, float) or fetched_at < 0:
                return set()
            age = now.timestamp() - fetched_at
            if (not math.isfinite(age) or not 0 <= age <= _ASSET_CACHE_TTL
                    or not isinstance(symbols, list) or not symbols
                    or any(_symbol(symbol) is None for symbol in symbols)):
                return set()
            return {_symbol(symbol) for symbol in symbols}
        except (OSError, ValueError, TypeError, OverflowError):
            return set()

    async def _eligibility(self, now: datetime) -> set[str]:
        try:
            assets = await asyncio.wait_for(asyncio.to_thread(self.assets_fn), timeout=30)
            if inspect.isawaitable(assets):
                assets = await asyncio.wait_for(assets, timeout=30)
            if not isinstance(assets, (list, tuple)) or not assets:
                raise ValueError("Invalid broker asset list")
            eligible = set()
            for asset in assets:
                def field(name, asset=asset):
                    return asset.get(name) if isinstance(asset, dict) else getattr(asset, name, None)
                status = field("status")
                status = getattr(status, "value", status)
                raw_symbol, tradable = field("symbol"), field("tradable")
                if (not isinstance(raw_symbol, str) or not raw_symbol.strip()
                        or not isinstance(status, str) or not status or not isinstance(tradable, bool)):
                    raise ValueError("Invalid broker asset eligibility")
                symbol = _symbol(raw_symbol)
                if symbol and status == "active" and tradable:
                    eligible.add(symbol)
            if not eligible:
                raise ValueError("Broker asset list returned no eligible symbols")
        except Exception:  # noqa: BLE001 - retain verified eligibility through source/parse outages
            eligible = self._cached_eligibility(now)
            self.asset_status = "cached" if eligible else "unavailable"
            logger.warning(self.broker_asset_note)
            return eligible

        self.asset_status = "fresh"
        path = self.data_dir / "broker_asset_eligibility.json"
        temporary = path.with_suffix(".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps({
                "version": 1, "fetched_at": now.timestamp(), "symbols": sorted(eligible),
            }, allow_nan=False), encoding="utf-8")
            temporary.replace(path)
        except (OSError, TypeError, ValueError):
            logger.warning("Broker asset eligibility cache could not be saved")
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        logger.info(self.broker_asset_note)
        return eligible

    async def prepare(self, now: datetime, extra_symbols=(), lookback_days: int = 274):
        """Return ranked ``(symbol, dollar volume)`` pairs, closes and volumes."""
        ranked, bars = await self.prepare_with_bars(now, extra_symbols, lookback_days)
        return ranked, bars.closes, bars.volumes

    async def prepare_with_bars(self, now: datetime, extra_symbols=(), lookback_days: int = 274):
        """Keep the ranking and all available chart prices together in the run cache."""
        now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
        extra = {normal for symbol in extra_symbols if (normal := _symbol(symbol))}
        async with self._lock:
            if self._at == now and self._error is not None:
                raise self._error
            if (self._at == now and self._snapshot is not None and extra <= self._symbols
                    and lookback_days <= self._lookback):
                return self._snapshot
            self.index_status = {}
            members = await asyncio.to_thread(
                fetch_stock_universe, self.data_dir, now, status=self.index_status,
            )
            eligible = set()
            if members:
                eligible = await self._eligibility(now)
            else:
                self.asset_status = "not_requested"
                logger.info(self.broker_asset_note)
            self.unavailable_reason = (
                _UNAVAILABLE_REASONS["indexes"] if not members else
                _UNAVAILABLE_REASONS["broker"] if not eligible else None
            )
            candidates = sorted(set(members) & eligible)
            requested = sorted(set(candidates) | extra)
            # Close/volume-only sources leave the optional chart frames unset.
            fetch = getattr(self.bars, "daily_ohlcv", None) or self.bars.daily_bars
            try:
                bars = DailyBarFrames(*await fetch(requested, lookback_days, now=now))
            except Exception:  # noqa: BLE001 - unavailable candidate data closes new entries
                # A batch failure closes entry but can leave held-stock review available.
                candidates = []
                try:
                    bars = DailyBarFrames(*await fetch(sorted(extra), lookback_days, now=now))
                except Exception as exc:
                    self._at, self._error = now, exc
                    raise
            closes, volumes = bars.closes, bars.volumes
            ranked = []
            for symbol in candidates:
                if symbol not in closes or symbol not in volumes:
                    continue
                prices = pd.to_numeric(closes[symbol].tail(20), errors="coerce")
                amounts = pd.to_numeric(volumes[symbol].reindex(prices.index), errors="coerce")
                if (len(prices) < 20 or not prices.map(lambda value: math.isfinite(value) and value > 0).all()
                        or not amounts.map(lambda value: math.isfinite(value) and value >= 0).all()):
                    continue
                average = float((prices * amounts).mean())
                if math.isfinite(average) and average >= self.min_dollar_volume_usd:
                    ranked.append((symbol, average))
            ranked.sort(key=lambda item: (-item[1], item[0]))
            if not ranked and self.unavailable_reason is None:
                self.unavailable_reason = _UNAVAILABLE_REASONS["filters"]
            if self.unavailable_reason:
                logger.warning(self.unavailable_reason)
            self._at, self._symbols, self._lookback = now, set(requested), lookback_days
            self._error = None
            self._snapshot = ranked, bars
            return self._snapshot

    async def __call__(self, now: datetime | None = None):
        return (await self.prepare(now or datetime.now(UTC)))[0]
