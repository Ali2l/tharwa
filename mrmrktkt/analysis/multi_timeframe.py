"""Multi-timeframe analysis: anchor/context/execution tier orchestration.

Professional 3-tier architecture:
  ANCHOR  -- trend direction filter (never trade against)
  CONTEXT -- setup/pattern identification (main scoring)
  EXECUTION -- precise entry timing and SL/TP placement
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

from mrmrktkt.analysis.technical import TechnicalScore, TechnicalAnalyzer
from mrmrktkt.data.base import MarketData

logger = logging.getLogger(__name__)


class TimeframeTier(StrEnum):
    ANCHOR = "anchor"
    CONTEXT = "context"
    EXECUTION = "execution"


class AnchorTrend(StrEnum):
    BULLISH = "bullish"
    BEARISH = "bearish"
    NEUTRAL = "neutral"


@dataclass
class TierAnalysis:
    """Analysis result for one timeframe tier."""

    tier: TimeframeTier
    interval: str
    technical: TechnicalScore
    candle_count: int = 0


@dataclass
class MultiTimeframeResult:
    """Combined multi-timeframe analysis output."""

    anchor: TierAnalysis
    context: TierAnalysis
    execution: TierAnalysis
    anchor_trend: AnchorTrend = AnchorTrend.NEUTRAL
    gate_passed: bool = True
    confluence_score: float = 0.0
    effective_atr: float | None = None  # ATR from execution tier for SL/TP


# Confluence weights
_ANCHOR_WEIGHT = 0.2
_CONTEXT_WEIGHT = 0.5
_EXECUTION_WEIGHT = 0.3


def determine_anchor_trend(score: TechnicalScore) -> AnchorTrend:
    """Determine trend direction from anchor timeframe technical analysis.

    Uses SMA alignment + MACD histogram + RSI for robust classification:
    - Bullish: price above SMA mid AND (MACD histogram > 0 OR RSI > 55)
    - Bearish: price below SMA mid AND (MACD histogram < 0 OR RSI < 45)
    - Neutral: mixed signals
    """
    bullish_signals = 0
    bearish_signals = 0

    # SMA alignment (most important)
    if score.sma_20 is not None and score.sma_50 is not None:
        if score.sma_20 > score.sma_50:
            bullish_signals += 2  # double weight
        elif score.sma_20 < score.sma_50:
            bearish_signals += 2

    # MACD histogram direction
    if score.macd_histogram is not None:
        if score.macd_histogram > 0:
            bullish_signals += 1
        elif score.macd_histogram < 0:
            bearish_signals += 1

    # RSI level
    if score.rsi is not None:
        if score.rsi > 55:
            bullish_signals += 1
        elif score.rsi < 45:
            bearish_signals += 1

    # Overall composite score direction
    if score.score > 0.1:
        bullish_signals += 1
    elif score.score < -0.1:
        bearish_signals += 1

    if bullish_signals >= 3 and bullish_signals > bearish_signals:
        return AnchorTrend.BULLISH
    elif bearish_signals >= 3 and bearish_signals > bullish_signals:
        return AnchorTrend.BEARISH
    return AnchorTrend.NEUTRAL


def check_gate(anchor_trend: AnchorTrend, context_score: float) -> bool:
    """Gate rule: higher timeframe trend filters counter-trend signals.

    Softened gate: only blocks STRONG counter-trend signals.
    Mild counter-trend is allowed (stock may have relative strength).

    - Anchor bullish + context strongly negative (< -0.30) -> BLOCKED
    - Anchor bearish + context strongly positive (> 0.30) -> BLOCKED
    - Anchor bearish + context mildly positive (0 to 0.30) -> ALLOWED
    - Anchor neutral -> ALLOWED

    Returns True if the signal passes the gate.
    """
    if anchor_trend == AnchorTrend.BULLISH and context_score < -0.30:
        return False  # strong bearish signal vetoed by bullish anchor
    if anchor_trend == AnchorTrend.BEARISH and context_score > 0.30:
        return False  # strong bullish signal vetoed by bearish anchor
    return True


def compute_confluence(
    anchor: TechnicalScore,
    context: TechnicalScore,
    execution: TechnicalScore,
    valid_tiers: dict[str, bool] | None = None,
) -> float:
    """Compute weighted confluence score across all 3 timeframes.

    If *valid_tiers* is provided, tiers with no data have their weight
    redistributed proportionally among valid tiers. This avoids treating
    missing data as a neutral (0.0) signal, which would dilute the score.

    Returns -1.0 to +1.0. Higher absolute value = stronger agreement.
    """
    weights: dict[str, float] = {
        "anchor": _ANCHOR_WEIGHT,
        "context": _CONTEXT_WEIGHT,
        "execution": _EXECUTION_WEIGHT,
    }
    scores: dict[str, float] = {
        "anchor": anchor.score,
        "context": context.score,
        "execution": execution.score,
    }

    if valid_tiers is not None:
        # Zero out weights for tiers with no data
        invalid_weight = 0.0
        for tier_name in list(weights):
            if not valid_tiers.get(tier_name, True):
                invalid_weight += weights[tier_name]
                weights[tier_name] = 0.0

        # Redistribute among valid tiers proportionally
        valid_total = sum(weights.values())
        if valid_total > 0 and invalid_weight > 0:
            for tier_name in weights:
                if weights[tier_name] > 0:
                    weights[tier_name] += invalid_weight * (
                        weights[tier_name] / valid_total
                    )

    score = sum(scores[t] * weights[t] for t in weights)
    return round(max(-1.0, min(1.0, score)), 4)


def analyze_tiers(
    anchor_candles: list[MarketData],
    context_candles: list[MarketData],
    execution_candles: list[MarketData],
    anchor_analyzer: TechnicalAnalyzer,
    context_analyzer: TechnicalAnalyzer,
    execution_analyzer: TechnicalAnalyzer,
    anchor_interval: str = "1wk",
    context_interval: str = "1d",
    execution_interval: str = "1h",
) -> MultiTimeframeResult:
    """Run technical analysis on all 3 timeframe tiers and compute confluence.

    Returns a MultiTimeframeResult with gate check and confluence score.
    Falls back gracefully if any tier has insufficient data. When a tier
    has no candles, its weight is redistributed to valid tiers rather than
    treating it as a neutral (0.0) signal.
    """
    # Track which tiers have valid candle data
    valid_tiers: dict[str, bool] = {
        "anchor": bool(anchor_candles),
        "context": bool(context_candles),
        "execution": bool(execution_candles),
    }

    # Log warnings for missing tiers
    for tier_name, has_data in valid_tiers.items():
        if not has_data:
            logger.warning(
                "Multi-timeframe: %s tier has no candle data — "
                "redistributing its weight to other tiers",
                tier_name,
            )

    # Analyze each tier
    anchor_tech = (
        anchor_analyzer.analyze(anchor_candles)
        if anchor_candles
        else TechnicalScore()
    )
    context_tech = (
        context_analyzer.analyze(context_candles)
        if context_candles
        else TechnicalScore()
    )
    exec_tech = (
        execution_analyzer.analyze(execution_candles)
        if execution_candles
        else TechnicalScore()
    )

    anchor_analysis = TierAnalysis(
        tier=TimeframeTier.ANCHOR,
        interval=anchor_interval,
        technical=anchor_tech,
        candle_count=len(anchor_candles),
    )
    context_analysis = TierAnalysis(
        tier=TimeframeTier.CONTEXT,
        interval=context_interval,
        technical=context_tech,
        candle_count=len(context_candles),
    )
    exec_analysis = TierAnalysis(
        tier=TimeframeTier.EXECUTION,
        interval=execution_interval,
        technical=exec_tech,
        candle_count=len(execution_candles),
    )

    # Determine anchor trend (only meaningful if anchor has data)
    trend = determine_anchor_trend(anchor_tech)

    # Gate check
    gate = check_gate(trend, context_tech.score)

    # Confluence (redistribute weights for missing tiers)
    confluence = compute_confluence(
        anchor_tech, context_tech, exec_tech, valid_tiers=valid_tiers,
    )

    # Effective ATR for SL/TP (prefer execution, fallback to context)
    effective_atr = (
        exec_tech.atr
        if exec_tech.atr and exec_tech.atr > 0
        else context_tech.atr
    )

    return MultiTimeframeResult(
        anchor=anchor_analysis,
        context=context_analysis,
        execution=exec_analysis,
        anchor_trend=trend,
        gate_passed=gate,
        confluence_score=confluence,
        effective_atr=effective_atr,
    )
