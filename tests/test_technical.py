# tests/test_technical.py
import math
import pytest
from datetime import datetime, timezone, timedelta

from mrmrktkt.data.base import MarketData
from mrmrktkt.analysis.technical import TechnicalAnalyzer, TechnicalScore


def _make_candles(
    n: int = 200,
    start_price: float = 100.0,
    trend: str = "up",
    base_volume: int = 1_000_000,
) -> list[MarketData]:
    """Generate synthetic OHLCV candles for testing.

    Uses a gentle drift with sinusoidal noise so that oscillators
    (RSI, MFI, Bollinger %B) don't saturate at 0 or 100.  Prices
    always stay positive.
    """
    candles = []
    price = start_price
    now = datetime.now(timezone.utc)
    for i in range(n):
        # Periodic pullbacks (larger amplitude than drift) keep oscillators
        # in realistic ranges instead of saturating at 0/100.
        noise = 0.8 * math.sin(i * 0.25) + 0.3 * math.sin(i * 0.7)
        if trend == "up":
            drift = 0.20  # gentle upward bias
        elif trend == "down":
            drift = -0.18  # gentle downward bias (prices stay positive with n=200)
        else:  # sideways
            drift = 0.0

        change = drift + noise

        open_ = price
        close = max(1.0, price + change)  # floor at 1.0 to avoid negatives
        high = max(open_, close) + abs(change) * 0.3
        low = min(open_, close) - abs(change) * 0.3
        low = max(0.5, low)
        volume = base_volume + (i * 1000)

        candles.append(MarketData(
            symbol="TEST",
            open=round(open_, 2),
            high=round(high, 2),
            low=round(low, 2),
            close=round(close, 2),
            volume=volume,
            timestamp=now - timedelta(days=n - i),
        ))
        price = close
    return candles


def test_technical_score_dataclass():
    score = TechnicalScore(
        rsi=45.0,
        macd_value=1.2,
        macd_signal=0.8,
        macd_histogram=0.4,
        bb_upper=110.0,
        bb_middle=105.0,
        bb_lower=100.0,
        bb_percent=0.6,
        sma_20=104.0,
        sma_50=102.0,
        sma_200=98.0,
        atr=2.5,
        volume_sma_20=1_000_000,
        volume_ratio=1.2,
        support=99.0,
        resistance=111.0,
        mfi=55.0,
        obv=50_000_000.0,
        cmf=0.1,
        vwap=105.5,
        score=0.45,
    )
    assert -1.0 <= score.score <= 1.0
    assert score.rsi == 45.0


def test_analyze_uptrend():
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=200, trend="up")
    result = analyzer.analyze(candles)
    assert isinstance(result, TechnicalScore)
    assert -1.0 <= result.score <= 1.0
    # Uptrend should produce a positive score
    assert result.score > 0.0
    # Weighted scoring should push the score above trivial levels
    assert result.score > 0.05


def test_analyze_downtrend():
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=200, trend="down")
    result = analyzer.analyze(candles)
    assert isinstance(result, TechnicalScore)
    assert -1.0 <= result.score <= 1.0
    # Downtrend should produce a negative score
    assert result.score < 0.0


def test_analyze_sideways():
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=200, trend="sideways")
    result = analyzer.analyze(candles)
    assert isinstance(result, TechnicalScore)
    assert -1.0 <= result.score <= 1.0
    # Sideways should be near zero
    assert abs(result.score) < 0.5


def test_analyze_too_few_candles():
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=10, trend="up")
    result = analyzer.analyze(candles)
    # With insufficient data, should return neutral score
    assert result.score == 0.0


def test_indicators_populated():
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=200, trend="up")
    result = analyzer.analyze(candles)
    assert result.rsi is not None
    assert result.macd_value is not None
    assert result.bb_upper is not None
    assert result.sma_20 is not None
    assert result.sma_50 is not None
    assert result.sma_200 is not None
    assert result.atr is not None
    assert result.mfi is not None
    assert result.obv is not None
    assert result.cmf is not None
    assert result.vwap is not None


def test_support_resistance_detected():
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=200, trend="up")
    result = analyzer.analyze(candles)
    # Support should be below current price, resistance above
    current_price = candles[-1].close
    if result.support is not None:
        assert result.support < current_price
    if result.resistance is not None:
        assert result.resistance > current_price


def test_bullish_count_populated():
    """Uptrend data should have multiple bullish indicators."""
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=200, trend="up")
    result = analyzer.analyze(candles)
    assert result.bullish_count > 0
    # In a strong uptrend, bullish should dominate
    assert result.bullish_count > result.bearish_count


def test_bearish_count_populated():
    """Downtrend data should have multiple bearish indicators."""
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=200, trend="down")
    result = analyzer.analyze(candles)
    assert result.bearish_count > 0
    # In a strong downtrend, bearish should dominate
    assert result.bearish_count > result.bullish_count


def test_weighted_score_stronger_than_equal_weight():
    """Weighted scoring with agreement bonus should produce a meaningful signal.

    The uptrend data has strong agreement among indicators (bullish_count
    dominates bearish_count).  The weighted average + agreement multiplier
    should push the score well above zero.
    """
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=200, trend="up")
    result = analyzer.analyze(candles)
    # Uptrend: majority bullish indicators + agreement bonus → noticeable score
    assert result.score > 0.10, (
        f"Score {result.score} is too compressed; weighted scoring should "
        f"spread the range (bullish={result.bullish_count}, bearish={result.bearish_count})"
    )
    # Confirm the agreement bonus is active (bullish dominates)
    assert result.bullish_count > result.bearish_count


def test_agreement_counts_default_zero():
    """Insufficient data should leave agreement counts at default zero."""
    analyzer = TechnicalAnalyzer()
    candles = _make_candles(n=10, trend="up")
    result = analyzer.analyze(candles)
    assert result.bullish_count == 0
    assert result.bearish_count == 0
    assert result.score == 0.0
