import pytest

from mrmrktkt.core.config import AnalysisWeights
from mrmrktkt.analysis.technical import TechnicalScore
from mrmrktkt.analysis.fundamental import FundamentalScore
from mrmrktkt.analysis.sentiment import SentimentScore
from mrmrktkt.analysis.ml_models import MLScore, ColdStartPhase
from mrmrktkt.analysis.regime import MarketRegime, RegimeLabel
from mrmrktkt.analysis.scorer import (
    CombinedScorer,
    AnalysisResult,
    StockType,
    classify_stock,
    detect_meme_characteristics,
    clear_dynamic_meme_cache,
    _MEME_BASELINE,
)


def _tech_bullish() -> TechnicalScore:
    return TechnicalScore(
        rsi=45.0, macd_value=1.2, macd_signal=0.8, macd_histogram=0.4,
        bb_upper=110.0, bb_middle=105.0, bb_lower=100.0, bb_percent=0.4,
        sma_20=104.0, sma_50=102.0, sma_200=98.0, atr=2.5,
        volume_sma_20=1_000_000, volume_ratio=1.2,
        support=99.0, resistance=111.0,
        mfi=55.0, obv=50_000_000.0, cmf=0.1, vwap=105.5,
        score=0.6,
    )


def _tech_bearish() -> TechnicalScore:
    return TechnicalScore(score=-0.5)


def _fund_bullish() -> FundamentalScore:
    return FundamentalScore(
        pe_score=0.5, growth_score=0.7, margin_score=0.6,
        debt_score=0.4, fcf_score=0.6, earnings_surprise_score=0.4,
        score=0.55,
    )


def _fund_bearish() -> FundamentalScore:
    return FundamentalScore(score=-0.4)


def _sent_bullish() -> SentimentScore:
    return SentimentScore(news_score=0.6, social_score=0.4, score=0.5)


def _sent_bearish() -> SentimentScore:
    return SentimentScore(news_score=-0.5, social_score=-0.3, score=-0.4)


def _ml_cold_start() -> MLScore:
    return MLScore(
        score=0.0,
        cold_start_phase=ColdStartPhase.COLLECTING,
        days_of_data=5,
    )


def _ml_ready() -> MLScore:
    return MLScore(
        score=0.3,
        cold_start_phase=ColdStartPhase.READY,
        days_of_data=60,
        confidence=0.7,
    )


def _regime_up() -> MarketRegime:
    return MarketRegime(label=RegimeLabel.TRENDING_UP, score=0.6, vix_level=14.0)


def test_analysis_result_dataclass():
    result = AnalysisResult(
        symbol="AAPL",
        final_score=0.5,
        technical_score=0.6,
        fundamental_score=0.55,
        sentiment_score=0.5,
        ml_score=0.0,
        regime=_regime_up(),
        weights_used={"technical": 0.50, "fundamental": 0.20, "sentiment": 0.15, "ml": 0.15},
    )
    assert -1.0 <= result.final_score <= 1.0


def test_normal_scoring():
    scorer = CombinedScorer(AnalysisWeights())
    result = scorer.score(
        symbol="AAPL",
        technical=_tech_bullish(),
        fundamental=_fund_bullish(),
        sentiment=_sent_bullish(),
        ml=_ml_ready(),
        regime=_regime_up(),
    )
    assert isinstance(result, AnalysisResult)
    assert -1.0 <= result.final_score <= 1.0
    assert result.final_score > 0.0  # All bullish inputs


def test_bearish_scoring():
    scorer = CombinedScorer(AnalysisWeights())
    result = scorer.score(
        symbol="FAIL",
        technical=_tech_bearish(),
        fundamental=_fund_bearish(),
        sentiment=_sent_bearish(),
        ml=MLScore(score=-0.3, cold_start_phase=ColdStartPhase.READY, days_of_data=60),
        regime=MarketRegime(label=RegimeLabel.TRENDING_DOWN, score=-0.5),
    )
    assert result.final_score < 0.0


def test_cold_start_redistribution():
    """During ML cold start, ML weight should be redistributed."""
    scorer = CombinedScorer(AnalysisWeights())
    result = scorer.score(
        symbol="AAPL",
        technical=_tech_bullish(),
        fundamental=_fund_bullish(),
        sentiment=_sent_bullish(),
        ml=_ml_cold_start(),
        regime=_regime_up(),
    )
    # ML is cold start, so its 0.15 weight should go to tech + fundamental
    weights = result.weights_used
    assert weights["ml"] == 0.0
    assert weights["technical"] > 0.50  # got some of ML's weight
    assert weights["fundamental"] > 0.20  # got some of ML's weight
    # Weights should still sum to 1.0
    total = sum(weights.values())
    assert abs(total - 1.0) < 0.01


def test_sentiment_failure_redistribution():
    """When sentiment is unavailable, its weight redistributes."""
    scorer = CombinedScorer(AnalysisWeights())
    result = scorer.score(
        symbol="AAPL",
        technical=_tech_bullish(),
        fundamental=_fund_bullish(),
        sentiment=None,
        ml=_ml_ready(),
        regime=_regime_up(),
    )
    weights = result.weights_used
    assert weights["sentiment"] == 0.0
    # Remaining weights should sum to 1.0
    total = sum(weights.values())
    assert abs(total - 1.0) < 0.01


def test_both_cold_start_and_no_sentiment():
    """Both ML cold start and sentiment failure at the same time."""
    scorer = CombinedScorer(AnalysisWeights())
    result = scorer.score(
        symbol="AAPL",
        technical=_tech_bullish(),
        fundamental=_fund_bullish(),
        sentiment=None,
        ml=_ml_cold_start(),
        regime=_regime_up(),
    )
    weights = result.weights_used
    assert weights["ml"] == 0.0
    assert weights["sentiment"] == 0.0
    total = sum(weights.values())
    assert abs(total - 1.0) < 0.01
    # Only technical and fundamental should have weight
    assert weights["technical"] > 0.50
    assert weights["fundamental"] > 0.20


def test_adaptive_meme_stock():
    """Meme stocks should get higher sentiment weight."""
    scorer = CombinedScorer(AnalysisWeights())
    result = scorer.score(
        symbol="GME",
        technical=_tech_bullish(),
        fundamental=_fund_bullish(),
        sentiment=_sent_bullish(),
        ml=_ml_ready(),
        regime=_regime_up(),
        stock_type=StockType.MEME,
    )
    weights = result.weights_used
    assert weights["sentiment"] > 0.15  # Increased from default


def test_adaptive_blue_chip():
    """Blue chips should get higher fundamental weight."""
    scorer = CombinedScorer(AnalysisWeights())
    result = scorer.score(
        symbol="AAPL",
        technical=_tech_bullish(),
        fundamental=_fund_bullish(),
        sentiment=_sent_bullish(),
        ml=_ml_ready(),
        regime=_regime_up(),
        stock_type=StockType.BLUE_CHIP,
    )
    weights = result.weights_used
    assert weights["fundamental"] > 0.20  # Increased from default


def test_adaptive_biotech():
    """Biotech stocks should get higher sentiment weight (FDA news)."""
    scorer = CombinedScorer(AnalysisWeights())
    result = scorer.score(
        symbol="MRNA",
        technical=_tech_bullish(),
        fundamental=_fund_bullish(),
        sentiment=_sent_bullish(),
        ml=_ml_ready(),
        regime=_regime_up(),
        stock_type=StockType.BIOTECH,
    )
    weights = result.weights_used
    assert weights["sentiment"] > 0.15


def test_weights_always_sum_to_one():
    """Regardless of stock type or cold start, weights must sum to 1.0."""
    scorer = CombinedScorer(AnalysisWeights())
    for stock_type in StockType:
        for ml in [_ml_cold_start(), _ml_ready()]:
            for sentiment in [_sent_bullish(), None]:
                result = scorer.score(
                    symbol="TEST",
                    technical=_tech_bullish(),
                    fundamental=_fund_bullish(),
                    sentiment=sentiment,
                    ml=ml,
                    regime=_regime_up(),
                    stock_type=stock_type,
                )
                total = sum(result.weights_used.values())
                assert abs(total - 1.0) < 0.01, (
                    f"Weights don't sum to 1.0 for stock_type={stock_type}, "
                    f"ml_phase={ml.cold_start_phase}, sentiment={'present' if sentiment else 'None'}: "
                    f"{result.weights_used}"
                )


def test_score_in_bounds():
    scorer = CombinedScorer(AnalysisWeights())
    result = scorer.score(
        symbol="AAPL",
        technical=TechnicalScore(score=1.0),
        fundamental=FundamentalScore(score=1.0),
        sentiment=SentimentScore(score=1.0),
        ml=MLScore(score=1.0, cold_start_phase=ColdStartPhase.READY, days_of_data=60),
        regime=_regime_up(),
    )
    assert -1.0 <= result.final_score <= 1.0


# ---------------------------------------------------------------------------
# Dynamic meme detection tests
# ---------------------------------------------------------------------------

def test_dynamic_meme_detection_volume_spike():
    """High volume + small cap + elevated social sentiment → MEME classification."""
    clear_dynamic_meme_cache()
    # Small cap ($10B), high volume ratio (4x normal), moderate sentiment → 2 signals
    result = classify_stock(
        symbol="NEWMEME",
        market_cap=10_000_000_000,   # $10B — small cap
        volume_ratio=4.0,             # 4x normal volume
        sentiment_score=0.5,          # |0.5| > 0.3 → small-cap signal
    )
    assert result == StockType.MEME
    clear_dynamic_meme_cache()


def test_dynamic_meme_detection_cached():
    """Once a symbol is dynamically detected as meme, subsequent calls return MEME."""
    clear_dynamic_meme_cache()
    sym = "CACHETEST"
    # First call: triggers dynamic detection (small cap + volume spike + sentiment)
    first = classify_stock(
        symbol=sym,
        market_cap=5_000_000_000,    # $5B
        volume_ratio=3.5,
        sentiment_score=0.4,
    )
    assert first == StockType.MEME

    # Second call: no signal data provided — should still return MEME from cache
    second = classify_stock(symbol=sym)
    assert second == StockType.MEME
    clear_dynamic_meme_cache()


def test_delisted_stocks_removed():
    """BBBY (delisted), WISH, CLOV, LCID, DWAC must not be in the baseline set."""
    removed = {"BBBY", "WISH", "CLOV", "LCID", "DWAC"}
    for ticker in removed:
        assert ticker not in _MEME_BASELINE, (
            f"{ticker} should have been removed from _MEME_BASELINE"
        )


def test_baseline_meme_still_works():
    """GME remains in the baseline and is classified as MEME without signal data."""
    clear_dynamic_meme_cache()
    result = classify_stock(symbol="GME")
    assert result == StockType.MEME


def test_normal_stock_not_meme():
    """AAPL with normal metrics (large cap, moderate sentiment, normal volume) → not MEME."""
    clear_dynamic_meme_cache()
    result = classify_stock(
        symbol="AAPL",
        sector="Technology",
        market_cap=3_000_000_000_000,  # $3T — blue chip
        sentiment_score=0.2,            # mild sentiment
        volume_ratio=1.1,               # normal volume
    )
    assert result != StockType.MEME
    assert result == StockType.BLUE_CHIP
    clear_dynamic_meme_cache()
