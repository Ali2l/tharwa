"""Crypto-specific market regime detection.

Classifies the current crypto environment using BTC price action,
the Crypto Fear & Greed Index, and BTC dominance — then returns
the same MarketRegime / RegimeLabel types used by the stock detector
so the rest of the pipeline can treat them identically.
"""

from __future__ import annotations

import logging

import pandas as pd
import ta

from mrmrktkt.analysis.regime import MarketRegime, RegimeLabel
from mrmrktkt.data.base import MarketData

logger = logging.getLogger(__name__)

_MIN_CANDLES = 50

# Fear & Greed thresholds (0-100 scale)
_FG_EXTREME_FEAR_MAX = 25
_FG_FEAR_MAX = 40
_FG_NEUTRAL_MAX = 60
_FG_GREED_MAX = 75
# Above 75 is Extreme Greed

# ADX threshold for "trending" vs "range-bound"
_ADX_TREND_THRESHOLD = 25.0


class CryptoRegimeDetector:
    """Detects crypto market regime from BTC candles and macro signals.

    Returns a MarketRegime object (same type as the stock detector) so
    downstream consumers — scorer, strategy engine, etc. — need no
    special-casing for crypto.

    Regime classification rules
    ---------------------------
    Priority 1 (override): Fear & Greed 0-25 (Extreme Fear) → HIGH_VOL_CRISIS
    Priority 2: BTC below 200 SMA AND ADX > threshold     → TRENDING_DOWN
    Priority 3: BTC above 200 SMA AND ADX > threshold     → TRENDING_UP
    Priority 4: Fear & Greed 61-100 (Greed/Extreme Greed) → TRENDING_UP
    Priority 5: ADX <= threshold                           → RANGE_BOUND

    Composite score (-1.0 to +1.0)
    --------------------------------
    - Fear & Greed normalised to [-1, +1]
    - BTC vs 200 SMA (scaled 10x, clamped)
    - BTC dominance direction (rising = risk-off → slight negative for alts)
    """

    def detect(
        self,
        btc_candles: list[MarketData],
        fear_greed: float | None = None,
        btc_dominance: float | None = None,
    ) -> MarketRegime:
        """Classify crypto market regime.

        Parameters
        ----------
        btc_candles:
            OHLCV candles for BTC (any timeframe, daily preferred).
            Minimum 50 candles required for meaningful output.
        fear_greed:
            Crypto Fear & Greed Index value in [0, 100].
            Pass None if unavailable; only technical signals are used.
        btc_dominance:
            BTC market cap as % of total crypto market cap (e.g. 52.3).
            Used as a proxy for risk-on/risk-off sentiment among altcoins.
            Stored in vix_level field (0-100 scale, same as Fear & Greed).
        """
        if len(btc_candles) < _MIN_CANDLES:
            logger.warning(
                "Only %d BTC candles available, need >= %d; "
                "returning default RANGE_BOUND regime",
                len(btc_candles),
                _MIN_CANDLES,
            )
            return MarketRegime(
                label=RegimeLabel.RANGE_BOUND,
                score=0.0,
                vix_level=fear_greed,
            )

        df = _to_dataframe(btc_candles)

        btc_vs_200sma = _compute_vs_200sma(df)
        adx = _compute_adx(df)
        bb_width = _compute_bb_width(df)

        label = _classify(
            btc_vs_200sma=btc_vs_200sma,
            adx=adx,
            fear_greed=fear_greed,
        )

        score = _composite_score(
            btc_vs_200sma=btc_vs_200sma,
            fear_greed=fear_greed,
            btc_dominance=btc_dominance,
        )

        logger.debug(
            "Crypto regime: %s | BTC/200SMA=%.2f%% | ADX=%.1f | "
            "BB_width=%.4f | F&G=%s | BTC_dom=%s | score=%.3f",
            label,
            btc_vs_200sma * 100,
            adx,
            bb_width,
            f"{fear_greed:.1f}" if fear_greed is not None else "n/a",
            f"{btc_dominance:.1f}%" if btc_dominance is not None else "n/a",
            score,
        )

        return MarketRegime(
            label=label,
            score=score,
            vix_level=fear_greed,       # Fear & Greed on the same 0-100 slot
            spy_vs_200sma=btc_vs_200sma,
            adx=adx,
            bb_width=bb_width,
        )


# ---------------------------------------------------------------------------
# Module-level helpers (pure functions, easy to unit-test)
# ---------------------------------------------------------------------------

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


def _compute_vs_200sma(df: pd.DataFrame) -> float:
    """Return % difference of current BTC price vs 200-period SMA.

    Positive = above (bullish), negative = below (bearish).
    Falls back to 50-period SMA when fewer than 200 candles are available.
    """
    sma = df["close"].rolling(window=200).mean()
    valid = sma.dropna()
    if valid.empty:
        sma = df["close"].rolling(window=50).mean()
        valid = sma.dropna()
        if valid.empty:
            return 0.0
    current = df["close"].iloc[-1]
    sma_val = valid.iloc[-1]
    if sma_val == 0:
        return 0.0
    return round((current - sma_val) / sma_val, 4)


def _compute_adx(df: pd.DataFrame) -> float:
    """Compute 14-period ADX for trend-strength measurement."""
    adx_indicator = ta.trend.ADXIndicator(
        high=df["high"], low=df["low"], close=df["close"], window=14
    )
    series = adx_indicator.adx()
    valid = series.dropna()
    if valid.empty:
        return 15.0  # Default: low trend strength
    return round(float(valid.iloc[-1]), 2)


def _compute_bb_width(df: pd.DataFrame) -> float:
    """Compute Bollinger Band width as (upper - lower) / middle.

    Higher values indicate elevated volatility / expanding ranges.
    """
    bb = ta.volatility.BollingerBands(close=df["close"], window=20, window_dev=2)
    upper = bb.bollinger_hband().dropna()
    lower = bb.bollinger_lband().dropna()
    middle = bb.bollinger_mavg().dropna()
    if upper.empty or lower.empty or middle.empty or middle.iloc[-1] == 0:
        return 0.04  # Default moderate width
    return round(float((upper.iloc[-1] - lower.iloc[-1]) / middle.iloc[-1]), 4)


def _classify(
    btc_vs_200sma: float,
    adx: float,
    fear_greed: float | None,
) -> RegimeLabel:
    """Map indicators to a RegimeLabel using priority-ordered rules."""
    # Priority 1: Extreme Fear overrides everything — treat as crisis
    if fear_greed is not None and fear_greed <= _FG_EXTREME_FEAR_MAX:
        return RegimeLabel.HIGH_VOL_CRISIS

    # Priority 2-3: Trend direction from price action
    if adx > _ADX_TREND_THRESHOLD:
        if btc_vs_200sma > 0:
            return RegimeLabel.TRENDING_UP
        return RegimeLabel.TRENDING_DOWN

    # Priority 4: Greed / Extreme Greed with weak ADX still signals up trend
    if fear_greed is not None and fear_greed > _FG_GREED_MAX:
        return RegimeLabel.TRENDING_UP

    return RegimeLabel.RANGE_BOUND


def _composite_score(
    btc_vs_200sma: float,
    fear_greed: float | None,
    btc_dominance: float | None,
) -> float:
    """Compute composite regime score in [-1.0, +1.0].

    Components (equal-weighted, only included when data is present):
    1. Fear & Greed: linearly mapped 0→-1.0, 50→0.0, 100→+1.0
    2. BTC vs 200 SMA: scaled 10x, clamped to [-1, +1]
    3. BTC dominance shift: dominance > 55% is risk-off → slight drag on score
       (reflects capital rotating to safety rather than risk-on alts)
    """
    components: list[float] = []

    # Fear & Greed: 0-100 → -1.0 to +1.0 linear mapping
    if fear_greed is not None:
        fg_normalised = (fear_greed - 50.0) / 50.0  # [-1, +1]
        components.append(max(-1.0, min(1.0, fg_normalised)))

    # BTC vs 200 SMA (10x sensitivity matches stock regime scorer)
    sma_signal = max(-1.0, min(1.0, btc_vs_200sma * 10.0))
    components.append(sma_signal)

    # BTC dominance: high dominance (>55%) indicates risk-off / altcoin stress
    if btc_dominance is not None:
        if btc_dominance > 55.0:
            # Scale: 55%→0.0, 70%→-0.5 (risk-off territory)
            dom_signal = max(-0.5, -((btc_dominance - 55.0) / 30.0) * 0.5)
        else:
            # Low dominance: alt-season, mildly positive
            dom_signal = min(0.3, (55.0 - btc_dominance) / 55.0 * 0.3)
        components.append(dom_signal)

    if not components:
        return 0.0

    raw = sum(components) / len(components)
    return round(max(-1.0, min(1.0, raw)), 4)
