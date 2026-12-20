"""Pure daily-bar rules; the tested bot owns the Heikin-Ashi calculation."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal

from mrmrktkt.analysis.ut_bot import compute_ut_bot
from mrmrktkt.core.config import CryptoSwingConfig
from mrmrktkt.data.base import MarketData


def utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def drop_unclosed(candles: list[MarketData], now: datetime) -> list[MarketData]:
    """Binance daily timestamps are UTC opening times, not closing times."""
    return [c for c in candles if utc(c.timestamp) + timedelta(days=1) <= utc(now)]


def valid_candles(candles: list[MarketData]) -> bool:
    for i, candle in enumerate(candles):
        at = utc(candle.timestamp)
        if (candle.timeframe != "1d" or at.time() != datetime.min.time()
                or any(not math.isfinite(v) or v <= 0 for v in
                       (candle.open, candle.high, candle.low, candle.close))
                or not math.isfinite(candle.volume) or candle.volume < 0
                or candle.low > min(candle.open, candle.close)
                or candle.high < max(candle.open, candle.close)
                or (i and at - utc(candles[i - 1].timestamp) != timedelta(days=1))):
            return False
    return bool(candles)


def flip_signal(candles: list[MarketData], cfg: CryptoSwingConfig) -> int | None:
    if len(candles) < max(365, cfg.min_candles, cfg.atr_period + 2) or not valid_candles(candles):
        return None
    # Pass RAW OHLC: the bot changes only close and uses that close inside ATR.
    return compute_ut_bot(candles, key_value=cfg.key_value, atr_period=cfg.atr_period,
                          use_heikin_ashi=cfg.heikin_ashi).signal


@dataclass(frozen=True)
class Decision:
    sells: list[str]
    buys: list[str]
    skipped: dict[str, str]


def decide(signals: dict[str, int | None], held: set[str], universe_by_volume: list[str],
           missing_days: dict[str, int], paused: bool, cfg: CryptoSwingConfig, *,
           states: dict[str, int] | None = None) -> Decision:
    # A held bear remains an exit after an unavailable quote or a partial fill.
    # Preserve the direct-call contract for callers without indicator state.
    exit_states = signals if states is None else states
    sells = sorted(s for s in held if exit_states.get(s) == -1
                   or missing_days.get(s, 0) >= cfg.missing_data_exit_days)
    free = max(0, min(10, cfg.max_positions) - len(held - set(sells)))
    if cfg.coins:
        eligible = set(universe_by_volume)
        configured = [coin + "/USDT" for coin in cfg.coins]
        candidates = [s for s in configured if s in eligible and s not in held
                      and signals.get(s) is not None and (states or {}).get(s) == 1]
    else:
        candidates = [s for s in dict.fromkeys(universe_by_volume)
                      if s not in held and signals.get(s) == 1]
    buys = [] if paused else candidates[:free]
    skipped = {s: "incomplete candle or price data" for s, signal in signals.items() if signal is None}
    skipped.update({s: "paused" if paused else "no free slot"
                    for s in candidates if s not in buys})
    return Decision(sells, buys, skipped)


def slot_quantity(sleeve_value: float, cash: float, price: float, cfg: CryptoSwingConfig) -> float:
    if any(not math.isfinite(v) or v <= 0 for v in (sleeve_value, cash, price)):
        return 0.0
    budget = min(Decimal(str(sleeve_value)) * Decimal(str(cfg.slot_pct)) / 100,
                 Decimal(str(cash)))
    cost = Decimal(1) + Decimal(str(cfg.cost_bps)) / 10000
    quantity = float((budget / (Decimal(str(price)) * cost)).quantize(
        Decimal("0.00000001"), rounding=ROUND_DOWN))
    # Decimal sizing can still round one float ULP upward when booking the fee.
    if quantity * price + quantity * price * cfg.cost_bps / 10000 > cash:
        quantity = max(0.0, round(quantity - 0.00000001, 8))
    return quantity
