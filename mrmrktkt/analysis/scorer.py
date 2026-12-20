"""Combined scorer: weighted aggregation of all analysis components.

Takes TechnicalScore, FundamentalScore, SentimentScore, and MLScore,
applies configurable weights (with cold-start redistribution and
adaptive per-stock-type adjustment), and produces a final AnalysisResult.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum

from mrmrktkt.core.config import AnalysisWeights
from mrmrktkt.analysis.technical import TechnicalScore
from mrmrktkt.analysis.fundamental import FundamentalScore
from mrmrktkt.analysis.sentiment import SentimentScore
from mrmrktkt.analysis.ml_models import MLScore, ColdStartPhase
from mrmrktkt.analysis.regime import MarketRegime

logger = logging.getLogger(__name__)


class StockType(StrEnum):
    """Stock classification for adaptive weight adjustment."""

    DEFAULT = "default"
    MEME = "meme"  # GME, AMC -- high social volume
    BLUE_CHIP = "blue_chip"  # AAPL, MSFT -- stable, fundamental-driven
    BIOTECH = "biotech"  # Catalyst-driven, sentiment-sensitive
    CRYPTO = "crypto"


# Adaptive weight overrides per stock type (from spec)
# Keys are: technical, fundamental, sentiment, ml
# ML weight zeroed pending pipeline fix (train/serve skew, sub-baseline accuracy). Restore once model.walk_forward > P(up)+0.02.
_ADAPTIVE_WEIGHTS: dict[StockType, dict[str, float]] = {
    StockType.DEFAULT: {
        "technical": 0.6000,
        "fundamental": 0.2500,
        "sentiment": 0.1500,
        "ml": 0.0000,
    },
    StockType.MEME: {
        "technical": 0.5667,
        "fundamental": 0.1833,
        "sentiment": 0.2500,
        "ml": 0.0000,
    },
    StockType.BLUE_CHIP: {
        "technical": 0.5333,
        "fundamental": 0.3667,
        "sentiment": 0.1000,
        "ml": 0.0000,
    },
    StockType.BIOTECH: {
        "technical": 0.5167,
        "fundamental": 0.2333,
        "sentiment": 0.2500,
        "ml": 0.0000,
    },
    StockType.CRYPTO: {
        "technical": 0.55,
        "fundamental": 0.0,
        "sentiment": 0.25,
        "ml": 0.20,
    },
}


# Baseline meme stocks (manually curated, updated periodically)
# Removed: BBBY (delisted), WISH (crashed, no longer meme-driven),
#          CLOV (irrelevant), LCID (no longer meme-driven), DWAC (merged into TRUMP)
_MEME_BASELINE: set[str] = {
    "GME", "AMC", "BB", "PLTR", "SOFI",
    "RIVN", "NIO", "MARA", "RIOT", "COIN", "HOOD", "TRUMP",
}

# Dynamic meme detection: symbols added at runtime based on live signal analysis.
# Maps symbol -> UTC timestamp when it was classified as meme.
# Entries older than 24 hours are auto-evicted in classify_stock().
_dynamic_meme_symbols: dict[str, datetime] = {}

# How long a dynamic meme classification lasts before re-evaluation
_MEME_CACHE_TTL_HOURS = 24

# Biotech sectors and sub-industries
_BIOTECH_SECTORS = {"Healthcare"}
_BIOTECH_INDUSTRIES = {
    "Biotechnology", "Drug Manufacturers", "Pharmaceutical",
    "Diagnostics & Research", "Medical Devices",
}

# Blue chip: large market cap, stable sectors
_BLUE_CHIP_MIN_MARKET_CAP = 100_000_000_000  # $100B


def detect_meme_characteristics(
    symbol: str,
    sentiment_score: float | None = None,
    social_volume: float | None = None,
    volume_ratio: float | None = None,
    market_cap: float | None = None,
) -> bool:
    """Detect if a stock is exhibiting meme-like behavior.

    Criteria (any 2 of these triggers meme classification):
    1. Social sentiment is extreme (|score| > 0.7)
    2. Social volume spike (if available)
    3. Volume ratio > 3.0x normal (unusual trading activity)
    4. Small/mid cap (< $50B) with elevated social attention (|score| > 0.3)

    Returns True if stock should be classified as meme-like.
    """
    meme_signals = 0

    # High social sentiment (extreme bullish or bearish)
    if sentiment_score is not None and abs(sentiment_score) > 0.7:
        meme_signals += 1

    # Volume spike
    if volume_ratio is not None and volume_ratio > 3.0:
        meme_signals += 1

    # Small/mid cap with social attention
    if market_cap is not None and market_cap < 50_000_000_000:
        if sentiment_score is not None and abs(sentiment_score) > 0.3:
            meme_signals += 1

    return meme_signals >= 2


def classify_stock(
    symbol: str,
    sector: str = "",
    sub_industry: str = "",
    market_cap: float | None = None,
    sentiment_score: float | None = None,
    volume_ratio: float | None = None,
) -> StockType:
    """Classify a stock into a type for adaptive weight selection.

    Classification rules (checked in order):
    1. Known baseline meme symbols or cached dynamic meme symbols → MEME
    2. Dynamic meme detection based on live signals → MEME (and cache)
    3. Healthcare sector + biotech industry → BIOTECH
    4. Market cap >= $100B → BLUE_CHIP
    5. Otherwise → DEFAULT
    """
    sym = symbol.upper()

    # 0. Auto-evict stale dynamic meme entries (older than 24 hours)
    now = datetime.now(timezone.utc)
    stale = [
        s for s, ts in _dynamic_meme_symbols.items()
        if (now - ts).total_seconds() > _MEME_CACHE_TTL_HOURS * 3600
    ]
    for s in stale:
        del _dynamic_meme_symbols[s]

    # 1. Baseline + cached dynamic meme dict (fast path)
    if sym in _MEME_BASELINE or sym in _dynamic_meme_symbols:
        return StockType.MEME

    # 2. Dynamic meme detection based on current signals
    if detect_meme_characteristics(
        symbol=sym,
        sentiment_score=sentiment_score,
        volume_ratio=volume_ratio,
        market_cap=market_cap,
    ):
        _dynamic_meme_symbols[sym] = now  # Cache with timestamp
        return StockType.MEME

    # 3. Biotech (sector + industry match)
    if sector in _BIOTECH_SECTORS and any(
        ind in (sub_industry or "") for ind in _BIOTECH_INDUSTRIES
    ):
        return StockType.BIOTECH

    # 4. Blue chip (large market cap)
    if market_cap is not None and market_cap >= _BLUE_CHIP_MIN_MARKET_CAP:
        return StockType.BLUE_CHIP

    return StockType.DEFAULT


def clear_dynamic_meme_cache() -> None:
    """Clear the runtime meme detection cache.

    Call this on session resets or at the start of each trading day
    to allow re-evaluation of meme characteristics with fresh data.
    """
    _dynamic_meme_symbols.clear()


def classify_crypto(symbol: str) -> StockType:
    """Classify a crypto symbol. Always returns CRYPTO."""
    return StockType.CRYPTO


@dataclass
class AnalysisResult:
    """Final combined analysis output."""

    symbol: str
    final_score: float  # -1.0 to +1.0
    technical_score: float
    fundamental_score: float
    sentiment_score: float
    ml_score: float
    regime: MarketRegime
    weights_used: dict[str, float] = field(default_factory=dict)
    stock_type: StockType = StockType.DEFAULT


class CombinedScorer:
    """Combines all analysis scores into a single result."""

    def __init__(self, base_weights: AnalysisWeights) -> None:
        self._base_weights = base_weights

    def score(
        self,
        symbol: str,
        technical: TechnicalScore,
        fundamental: FundamentalScore,
        sentiment: SentimentScore | None,
        ml: MLScore,
        regime: MarketRegime,
        stock_type: StockType = StockType.DEFAULT,
        week_return: float | None = None,
        month_return: float | None = None,
        gap_pct: float | None = None,
    ) -> AnalysisResult:
        """Compute the combined analysis score.

        Weight adjustment flow:
        1. Start with adaptive weights for stock type (or base if DEFAULT)
        2. If ML is in cold start, redistribute its weight
        3. If sentiment is None (all sources failed), redistribute its weight
        4. Normalize remaining weights to sum to 1.0
        """
        # Step 1: Get starting weights
        weights = self._get_adaptive_weights(stock_type)

        # Step 2: Handle ML cold start
        if ml.cold_start_active:
            ml_weight = weights["ml"]
            weights["ml"] = 0.0
            # Redistribute ML weight to technical (2/3) and fundamental (1/3)
            weights["technical"] += ml_weight * (2.0 / 3.0)
            weights["fundamental"] += ml_weight * (1.0 / 3.0)
        elif ml.suggested_weight < weights["ml"]:
            # Partial cold start (training phase): reduce ML weight
            deficit = weights["ml"] - ml.suggested_weight
            weights["ml"] = ml.suggested_weight
            weights["technical"] += deficit * (2.0 / 3.0)
            weights["fundamental"] += deficit * (1.0 / 3.0)

        # Step 3: Handle sentiment failure
        if sentiment is None:
            sent_weight = weights["sentiment"]
            weights["sentiment"] = 0.0
            # Redistribute: technical gets 2/3, fundamental gets 1/3
            weights["technical"] += sent_weight * (2.0 / 3.0)
            weights["fundamental"] += sent_weight * (1.0 / 3.0)

        # Step 4: Normalize to sum to 1.0
        total = sum(weights.values())
        if total > 0 and abs(total - 1.0) > 0.001:
            for k in weights:
                weights[k] /= total

        # Round weights for display
        weights = {k: round(v, 4) for k, v in weights.items()}

        # Get component scores
        tech_score = technical.score
        fund_score = fundamental.score
        sent_score = sentiment.score if sentiment else 0.0
        ml_s = ml.score

        # Weighted sum
        final = (
            tech_score * weights["technical"]
            + fund_score * weights["fundamental"]
            + sent_score * weights["sentiment"]
            + ml_s * weights["ml"]
        )
        # ── Score amplifiers (replace former hard momentum gates) ──
        _amp = 0.0

        # RSI-based: pullback in uptrend is a bonus, overextended is a penalty
        rsi = getattr(technical, "rsi", None)
        if rsi is not None:
            anchor_bullish = hasattr(regime, "label") and "up" in str(getattr(regime, "label", "")).lower()
            if 40 <= rsi <= 60 and anchor_bullish:
                _amp += 0.05  # pullback in uptrend
            elif rsi > 70:
                _amp -= 0.05  # overextended

        # Volume: unusual activity is bullish
        # Note: technical.score already incorporates a 20% boost for high volume.
        # This amplifier adds a smaller supplementary bonus to the final score.
        vol_ratio = getattr(technical, "volume_ratio", None)
        if vol_ratio is not None:
            if vol_ratio >= 3.0:
                _amp += 0.05  # extreme volume (supplementary — tech score already boosted)
            elif vol_ratio >= 1.5:
                _amp += 0.03  # unusual activity (supplementary)

        # Period returns: positive momentum is a bonus (not a gate)
        if week_return is not None and week_return > 0:
            _amp += 0.03
        if month_return is not None and month_return > 0:
            _amp += 0.03

        # Gap up: event-driven momentum
        if gap_pct is not None:
            if gap_pct > 5.0:
                _amp += 0.12
            elif gap_pct >= 2.0:
                _amp += 0.08

        if _amp != 0.0:
            logger.debug(
                "%s: score amplifier %+.3f (rsi=%.0f vol_ratio=%.1f wk=%s mo=%s gap=%s)",
                symbol,
                _amp,
                rsi or 0,
                vol_ratio or 0,
                f"{week_return:.1f}%" if week_return is not None else "N/A",
                f"{month_return:.1f}%" if month_return is not None else "N/A",
                f"{gap_pct:.1f}%" if gap_pct is not None else "N/A",
            )

        # ── Directional cap: amplifiers cannot flip the signal direction ──
        # If base score is negative, amplifiers can only push toward zero (HOLD),
        # not flip to positive (BUY). This prevents momentum artifacts from
        # overriding analytical consensus.
        if final < 0 and _amp > 0:
            _amp = min(_amp, abs(final))  # at most neutralize to 0.0

        final += _amp
        final = round(max(-1.0, min(1.0, final)), 4)

        return AnalysisResult(
            symbol=symbol,
            final_score=final,
            technical_score=tech_score,
            fundamental_score=fund_score,
            sentiment_score=sent_score,
            ml_score=ml_s,
            regime=regime,
            weights_used=weights,
            stock_type=stock_type,
        )

    def _get_adaptive_weights(
        self, stock_type: StockType
    ) -> dict[str, float]:
        """Return weight dict for the given stock type.

        Uses the adaptive overrides if stock_type is not DEFAULT,
        otherwise uses the base weights from config.
        """
        if stock_type == StockType.DEFAULT:
            return {
                "technical": self._base_weights.technical,
                "fundamental": self._base_weights.fundamental,
                "sentiment": self._base_weights.sentiment,
                "ml": self._base_weights.ml,
            }
        return dict(_ADAPTIVE_WEIGHTS[stock_type])
