"""Market regime detection: trending, range-bound, or crisis.

Classifies the current market environment using SPY price data,
VIX level, ADX, Bollinger Band width, and optional market breadth
indicators.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum

import pandas as pd
import ta

from mrmrktkt.data.base import MarketData

logger = logging.getLogger(__name__)

_MIN_CANDLES = 50


class RegimeLabel(StrEnum):
    TRENDING_UP = "trending_up"
    TRENDING_DOWN = "trending_down"
    RANGE_BOUND = "range_bound"
    HIGH_VOL_CRISIS = "high_vol_crisis"


@dataclass
class RegimeInputs:
    """Inputs for regime detection."""

    spy_candles: list[MarketData]
    vix_level: float = 15.0
    vix_term_contango: bool | None = None  # True = contango (calm)
    put_call_ratio: float | None = None
    advance_decline_ratio: float | None = None
    new_highs: int | None = None
    new_lows: int | None = None


@dataclass
class MarketRegime:
    """Regime classification output."""

    label: RegimeLabel = RegimeLabel.RANGE_BOUND
    score: float = 0.0  # -1.0 (extreme fear) to +1.0 (extreme greed)
    vix_level: float | None = None
    spy_vs_200sma: float | None = None  # % above/below 200 SMA
    adx: float | None = None
    bb_width: float | None = None


class RegimeDetector:
    """Detects market regime from SPY data and market indicators."""

    def detect(self, inputs: RegimeInputs) -> MarketRegime:
        if len(inputs.spy_candles) < _MIN_CANDLES:
            logger.warning(
                "Only %d SPY candles, need >= %d for regime detection",
                len(inputs.spy_candles),
                _MIN_CANDLES,
            )
            return MarketRegime(
                label=RegimeLabel.RANGE_BOUND,
                score=0.0,
                vix_level=inputs.vix_level,
            )

        df = self._to_dataframe(inputs.spy_candles)
        result = MarketRegime(vix_level=inputs.vix_level)

        # Compute technical regime indicators
        spy_vs_200sma = self._compute_spy_vs_200sma(df)
        adx = self._compute_adx(df)
        bb_width = self._compute_bb_width(df)

        result.spy_vs_200sma = spy_vs_200sma
        result.adx = adx
        result.bb_width = bb_width

        # Step 1: Classify regime label
        result.label = self._classify(
            spy_vs_200sma=spy_vs_200sma,
            adx=adx,
            vix=inputs.vix_level,
        )

        # Step 2: Compute composite score
        result.score = self._composite_score(
            spy_vs_200sma=spy_vs_200sma,
            adx=adx,
            vix=inputs.vix_level,
            put_call_ratio=inputs.put_call_ratio,
            advance_decline_ratio=inputs.advance_decline_ratio,
            new_highs=inputs.new_highs,
            new_lows=inputs.new_lows,
            vix_contango=inputs.vix_term_contango,
        )

        return result

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _to_dataframe(candles: list[MarketData]) -> pd.DataFrame:
        df = pd.DataFrame([
            {
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": float(c.volume),
                "timestamp": c.timestamp,
            }
            for c in candles
        ])
        df.sort_values("timestamp", inplace=True)
        df.reset_index(drop=True, inplace=True)
        return df

    @staticmethod
    def _compute_spy_vs_200sma(df: pd.DataFrame) -> float:
        """Return the % difference of current price vs 200 SMA.

        Positive = above, negative = below.
        """
        sma_200 = df["close"].rolling(window=200).mean()
        valid = sma_200.dropna()
        if valid.empty:
            # Not enough data for 200 SMA; use 50 SMA as fallback
            sma_200 = df["close"].rolling(window=50).mean()
            valid = sma_200.dropna()
            if valid.empty:
                return 0.0
        current = df["close"].iloc[-1]
        sma_val = valid.iloc[-1]
        if sma_val == 0:
            return 0.0
        return round((current - sma_val) / sma_val, 4)

    @staticmethod
    def _compute_adx(df: pd.DataFrame) -> float:
        """Compute ADX (Average Directional Index)."""
        adx_indicator = ta.trend.ADXIndicator(
            high=df["high"], low=df["low"], close=df["close"], window=14
        )
        series = adx_indicator.adx()
        valid = series.dropna()
        if valid.empty:
            return 15.0  # Default to low trending
        return round(float(valid.iloc[-1]), 2)

    @staticmethod
    def _compute_bb_width(df: pd.DataFrame) -> float:
        """Compute Bollinger Band width as (upper-lower)/middle."""
        bb = ta.volatility.BollingerBands(
            close=df["close"], window=20, window_dev=2
        )
        upper = bb.bollinger_hband()
        lower = bb.bollinger_lband()
        middle = bb.bollinger_mavg()
        u = upper.dropna()
        l = lower.dropna()
        m = middle.dropna()
        if u.empty or l.empty or m.empty or m.iloc[-1] == 0:
            return 0.04  # Default moderate width
        return round(
            float((u.iloc[-1] - l.iloc[-1]) / m.iloc[-1]), 4
        )

    @staticmethod
    def _classify(
        spy_vs_200sma: float,
        adx: float,
        vix: float,
    ) -> RegimeLabel:
        """Classify market regime from core indicators.

        Rules (from spec):
        - VIX > 30 -> HIGH_VOL_CRISIS (overrides everything)
        - SPY > 200 SMA and ADX > 25 -> TRENDING_UP
        - SPY < 200 SMA and ADX > 25 -> TRENDING_DOWN
        - ADX < 20 -> RANGE_BOUND
        - Otherwise -> RANGE_BOUND
        """
        if vix > 30:
            return RegimeLabel.HIGH_VOL_CRISIS
        if adx > 25 and spy_vs_200sma > 0:
            return RegimeLabel.TRENDING_UP
        if adx > 25 and spy_vs_200sma < 0:
            return RegimeLabel.TRENDING_DOWN
        return RegimeLabel.RANGE_BOUND

    @staticmethod
    def _composite_score(
        spy_vs_200sma: float,
        adx: float,
        vix: float,
        put_call_ratio: float | None,
        advance_decline_ratio: float | None,
        new_highs: int | None,
        new_lows: int | None,
        vix_contango: bool | None,
    ) -> float:
        """Compute market regime composite score: -1.0 to +1.0.

        Components (equal weight when present):
        1. VIX level: < 15 = +0.5, 15-20 = +0.2, 20-30 = -0.3, > 30 = -1.0
        2. SPY vs 200 SMA: above = positive, below = negative (scaled)
        3. Put/call ratio: < 0.7 = +0.3 (complacent), > 1.0 = -0.3 (fear)
        4. Advance/decline ratio: > 1.0 = positive, < 1.0 = negative
        5. New 52w highs vs lows: net ratio
        6. VIX term structure: contango = +0.3, backwardation = -0.3
        """
        components: list[float] = []

        # VIX
        if vix < 15:
            components.append(0.5)
        elif vix < 20:
            components.append(0.2)
        elif vix < 30:
            components.append(-0.3)
        else:
            components.append(-1.0)

        # SPY vs 200 SMA (cap at +/-1.0, scale by 10x for sensitivity)
        sma_signal = max(-1.0, min(1.0, spy_vs_200sma * 10.0))
        components.append(sma_signal)

        # Put/call ratio
        if put_call_ratio is not None:
            if put_call_ratio < 0.7:
                components.append(0.3)
            elif put_call_ratio > 1.0:
                components.append(-0.3)
            else:
                # Linear between 0.7 and 1.0 -> 0.3 to -0.3
                components.append(
                    0.3 - (put_call_ratio - 0.7) / 0.3 * 0.6
                )

        # Advance/decline
        if advance_decline_ratio is not None:
            if advance_decline_ratio > 1.0:
                components.append(
                    min(1.0, (advance_decline_ratio - 1.0) * 0.5)
                )
            else:
                components.append(
                    max(-1.0, (advance_decline_ratio - 1.0) * 0.5)
                )

        # New highs vs lows
        if new_highs is not None and new_lows is not None:
            total = new_highs + new_lows
            if total > 0:
                ratio = (new_highs - new_lows) / total
                components.append(max(-1.0, min(1.0, ratio)))

        # VIX term structure
        if vix_contango is not None:
            components.append(0.3 if vix_contango else -0.3)

        if not components:
            return 0.0

        raw = sum(components) / len(components)
        return round(max(-1.0, min(1.0, raw)), 4)
