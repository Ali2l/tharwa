"""UT Bot Alerts -- ATR-based trailing stop crossover indicator.

Adapted from the TradingView Pine Script indicator by QuantNomad.
Generates buy/sell signals when price crosses an adaptive ATR trailing stop.
Particularly effective for crypto due to volatility adaptation.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from mrmrktkt.data.base import MarketData

logger = logging.getLogger(__name__)


@dataclass
class UTBotResult:
    """Result of UT Bot analysis."""

    signal: int  # 1 = buy, -1 = sell, 0 = neutral
    position: int  # 1 = bullish, -1 = bearish, 0 = unknown
    trailing_stop: float  # Current trailing stop level
    atr: float  # Current ATR value
    score: float  # Normalized score for integration (-1.0 to 1.0)
    days_since_flip: int | None = None  # Closed bars since the last observed direction change


def compute_ut_bot(
    candles: list[MarketData],
    key_value: float = 1.0,
    atr_period: int = 10,
    use_heikin_ashi: bool = False,
) -> UTBotResult:
    """Compute UT Bot trailing stop and signals.

    Args:
        candles: OHLCV candle data (needs at least atr_period + 2 bars).
        key_value: ATR multiplier for sensitivity (lower = more sensitive).
                   Default 1.0 is standard for crypto.
        atr_period: ATR calculation period. Default 10.
        use_heikin_ashi: If True, use Heikin Ashi close prices.

    Returns:
        UTBotResult with signal, position, trailing stop level, and score.
    """
    if len(candles) < atr_period + 2:
        return UTBotResult(
            signal=0, position=0, trailing_stop=0.0, atr=0.0, score=0.0,
        )

    # Extract arrays
    highs = np.array([c.high for c in candles], dtype=np.float64)
    lows = np.array([c.low for c in candles], dtype=np.float64)
    closes = np.array([c.close for c in candles], dtype=np.float64)
    opens = np.array([c.open for c in candles], dtype=np.float64)

    # Optional: Heikin Ashi transformation
    if use_heikin_ashi:
        closes = _heikin_ashi_close(opens, highs, lows, closes)

    # Compute ATR
    atr_values = _compute_atr(highs, lows, closes, atr_period)

    n = len(closes)
    n_loss = np.zeros(n)
    trailing_stop = np.zeros(n)
    pos = np.zeros(n, dtype=int)

    for i in range(atr_period, n):
        n_loss[i] = key_value * atr_values[i]

        src = closes[i]
        src_prev = closes[i - 1]
        prev_stop = trailing_stop[i - 1]

        # Trailing stop logic (matches Pine Script exactly)
        if src > prev_stop and src_prev > prev_stop:
            trailing_stop[i] = max(prev_stop, src - n_loss[i])
        elif src < prev_stop and src_prev < prev_stop:
            trailing_stop[i] = min(prev_stop, src + n_loss[i])
        elif src > prev_stop:
            trailing_stop[i] = src - n_loss[i]
        else:
            trailing_stop[i] = src + n_loss[i]

        # Position tracking
        if i == atr_period:
            # Seed position on first active bar based on price vs stop
            pos[i] = 1 if src > trailing_stop[i] else -1
        elif src_prev < trailing_stop[i - 1] and src > trailing_stop[i]:
            pos[i] = 1  # Bullish crossover
        elif src_prev > trailing_stop[i - 1] and src < trailing_stop[i]:
            pos[i] = -1  # Bearish crossover
        else:
            pos[i] = pos[i - 1]

    # Current state (last bar)
    current_pos = int(pos[-1])
    current_stop = float(trailing_stop[-1])
    current_atr = float(atr_values[-1])
    current_close = float(closes[-1])
    # The initial seeded position is not an observed bullish/bearish crossover.
    flips = np.flatnonzero((pos[1:] != pos[:-1]) & (pos[:-1] != 0))
    days_since_flip = n - 2 - int(flips[-1]) if len(flips) else None

    # Signal detection (crossover on the latest bar)
    signal = 0
    if len(pos) >= 2:
        if pos[-1] == 1 and pos[-2] != 1:
            signal = 1  # Fresh buy crossover
        elif pos[-1] == -1 and pos[-2] != -1:
            signal = -1  # Fresh sell crossover

    # Compute a normalized score (-1.0 to 1.0) for integration.
    # Based on: position direction + distance from trailing stop + signal freshness.
    if current_atr > 0:
        distance_pct = (current_close - current_stop) / current_atr
        # Clamp to [-2, 2] range then normalize to [-1, 1]
        score = max(-1.0, min(1.0, distance_pct / 2.0))
    else:
        score = 0.0

    # Boost score for fresh crossover signals
    if signal == 1:
        score = max(score, 0.5)  # Ensure buy signal is at least moderately bullish
    elif signal == -1:
        score = min(score, -0.5)  # Ensure sell signal is at least moderately bearish

    return UTBotResult(
        signal=signal,
        position=current_pos,
        trailing_stop=current_stop,
        atr=current_atr,
        score=round(score, 4),
        days_since_flip=days_since_flip,
    )


def _compute_atr(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    period: int,
) -> np.ndarray:
    """Compute Average True Range using Wilder's smoothing method."""
    n = len(highs)
    tr = np.zeros(n)
    tr[0] = highs[0] - lows[0]
    for i in range(1, n):
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )

    atr = np.zeros(n)
    # SMA for initial ATR seed
    if n >= period:
        atr[period - 1] = np.mean(tr[:period])
        # EMA-style smoothing (Wilder's method)
        for i in range(period, n):
            atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


def _heikin_ashi_close(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
) -> np.ndarray:
    """Compute Heikin Ashi close prices: (O+H+L+C)/4."""
    return (opens + highs + lows + closes) / 4.0
