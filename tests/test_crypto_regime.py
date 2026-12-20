# tests/test_crypto_regime.py
"""Tests for the CryptoRegimeDetector."""
import math
import random
import pytest
from datetime import datetime, timezone, timedelta

from mrmrktkt.data.base import MarketData
from mrmrktkt.analysis.regime import MarketRegime, RegimeLabel
from mrmrktkt.analysis.crypto_regime import (
    CryptoRegimeDetector,
    _classify,
    _composite_score,
    _compute_vs_200sma,
    _compute_adx,
    _compute_bb_width,
    _to_dataframe,
    _MIN_CANDLES,
    _FG_EXTREME_FEAR_MAX,
    _FG_GREED_MAX,
    _ADX_TREND_THRESHOLD,
)


# ---------------------------------------------------------------------------
# Helpers: synthetic candle generators
# ---------------------------------------------------------------------------

def _make_btc_candles(
    n: int = 250,
    start_price: float = 60000.0,
    trend: str = "up",
    volatility: float = 1.0,
    symbol: str = "BTC/USDT",
) -> list[MarketData]:
    """Generate synthetic BTC OHLCV candles.

    trend: "up", "down", "sideways"
    volatility: multiplier for price noise (1.0 = normal, 3.0 = extreme)
    """
    candles = []
    price = start_price
    now = datetime.now(timezone.utc)

    for i in range(n):
        noise = volatility * 200.0 * math.sin(i * 0.3)
        if trend == "up":
            drift = 150.0  # strong upward bias
        elif trend == "down":
            drift = -150.0
        else:
            drift = 0.0

        change = drift + noise
        open_ = price
        close = max(100.0, price + change)
        high = max(open_, close) + abs(change) * 0.3
        low = min(open_, close) - abs(change) * 0.3
        low = max(50.0, low)
        volume = 50_000_000_000 + i * 1_000_000

        candles.append(MarketData(
            symbol=symbol,
            open=round(open_, 2),
            high=round(high, 2),
            low=round(low, 2),
            close=round(close, 2),
            volume=int(volume),
            timestamp=now - timedelta(days=n - i),
        ))
        price = close

    return candles


def _make_ranging_candles(
    n: int = 250,
    center_price: float = 60000.0,
    symbol: str = "BTC/USDT",
    seed: int = 42,
) -> list[MarketData]:
    """Generate mean-reverting candles with low ADX (< 25).

    Uses a random walk with strong mean reversion toward center_price
    so the ADX indicator reads as non-trending. Fixed seed for
    deterministic test results.
    """
    rng = random.Random(seed)
    candles = []
    now = datetime.now(timezone.utc)
    price = center_price

    for i in range(n):
        revert = (center_price - price) * 0.05
        noise = rng.gauss(0, 100)
        change = revert + noise
        close = price + change
        open_ = price
        spread = abs(change) * 0.5 + 50
        high = max(open_, close) + spread
        low = min(open_, close) - spread

        candles.append(MarketData(
            symbol=symbol,
            open=round(open_, 2),
            high=round(high, 2),
            low=round(low, 2),
            close=round(close, 2),
            volume=40_000_000_000,
            timestamp=now - timedelta(days=n - i),
        ))
        price = close

    return candles


# ---------------------------------------------------------------------------
# Tests: Regime classification
# ---------------------------------------------------------------------------

class TestCryptoRegimeTrendingUp:
    """BTC above 200 SMA with strong ADX and no extreme fear -> TRENDING_UP."""

    def test_trending_up_regime(self):
        candles = _make_btc_candles(250, start_price=40000.0, trend="up")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=55.0)

        assert isinstance(result, MarketRegime)
        assert result.label == RegimeLabel.TRENDING_UP
        assert result.score > 0, f"Score should be positive, got {result.score}"
        assert result.vix_level == 55.0  # fear_greed stored in vix_level
        assert result.spy_vs_200sma is not None
        assert result.spy_vs_200sma > 0  # BTC above its 200 SMA

    def test_trending_up_with_greed(self):
        """High greed (>75) with weak ADX still produces TRENDING_UP."""
        candles = _make_ranging_candles(250)  # Low ADX
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=80.0)

        # Priority 4: F&G > 75 with low ADX -> TRENDING_UP
        assert result.label == RegimeLabel.TRENDING_UP


class TestCryptoRegimeTrendingDown:
    """BTC below 200 SMA with strong ADX -> TRENDING_DOWN."""

    def test_trending_down_regime(self):
        candles = _make_btc_candles(250, start_price=80000.0, trend="down")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=35.0)

        assert result.label == RegimeLabel.TRENDING_DOWN
        assert result.score < 0, f"Score should be negative, got {result.score}"
        assert result.spy_vs_200sma is not None
        assert result.spy_vs_200sma < 0  # BTC below its 200 SMA

    def test_trending_down_no_fear_greed(self):
        """Without fear/greed data, still detects down trend from price action."""
        candles = _make_btc_candles(250, start_price=80000.0, trend="down")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=None)

        assert result.label == RegimeLabel.TRENDING_DOWN


class TestCryptoRegimeHighVolCrisis:
    """Extreme Fear & Greed (<= 25) overrides everything -> HIGH_VOL_CRISIS."""

    def test_high_volatility_regime(self):
        # Even an uptrend is overridden by extreme fear
        candles = _make_btc_candles(250, start_price=40000.0, trend="up")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=15.0)

        assert result.label == RegimeLabel.HIGH_VOL_CRISIS
        assert result.vix_level == 15.0

    def test_extreme_fear_boundary(self):
        """Fear & Greed exactly at 25 (boundary) triggers HIGH_VOL_CRISIS."""
        candles = _make_btc_candles(250, trend="up")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=25.0)

        assert result.label == RegimeLabel.HIGH_VOL_CRISIS

    def test_just_above_extreme_fear_not_crisis(self):
        """Fear & Greed at 26 does NOT trigger HIGH_VOL_CRISIS."""
        candles = _make_btc_candles(250, start_price=40000.0, trend="up")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=26.0)

        assert result.label != RegimeLabel.HIGH_VOL_CRISIS


class TestCryptoRegimeRangeBound:
    """Low ADX and no extreme sentiment -> RANGE_BOUND."""

    def test_range_bound_regime(self):
        candles = _make_ranging_candles(250)
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=50.0)

        assert result.label == RegimeLabel.RANGE_BOUND

    def test_range_bound_without_fear_greed(self):
        """Without fear/greed and low ADX -> RANGE_BOUND."""
        candles = _make_ranging_candles(250)
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=None)

        assert result.label == RegimeLabel.RANGE_BOUND


# ---------------------------------------------------------------------------
# Tests: Edge cases
# ---------------------------------------------------------------------------

class TestCryptoRegimeEdgeCases:
    """Edge cases and insufficient data handling."""

    def test_insufficient_data_returns_default(self):
        """Fewer than MIN_CANDLES returns RANGE_BOUND with score=0."""
        candles = _make_btc_candles(n=30, trend="up")  # < 50
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=80.0)

        assert result.label == RegimeLabel.RANGE_BOUND
        assert result.score == 0.0
        assert result.vix_level == 80.0  # fear_greed still stored

    def test_empty_candles(self):
        """Empty candle list returns safe default."""
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=[], fear_greed=50.0)

        assert result.label == RegimeLabel.RANGE_BOUND
        assert result.score == 0.0

    def test_exactly_min_candles(self):
        """Exactly MIN_CANDLES candles produces a valid regime."""
        candles = _make_btc_candles(n=_MIN_CANDLES, start_price=40000.0, trend="up")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=55.0)

        assert isinstance(result, MarketRegime)
        # Should not be the default fallback since we have enough candles
        assert result.adx is not None
        assert result.bb_width is not None

    def test_fear_greed_integration(self):
        """Verify fear_greed flows through to the regime output."""
        candles = _make_btc_candles(250, trend="up")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=42.0)

        assert result.vix_level == 42.0  # stored in vix_level field

    def test_btc_dominance_integration(self):
        """BTC dominance is accepted and influences the composite score."""
        candles = _make_btc_candles(250, start_price=40000.0, trend="up")
        detector = CryptoRegimeDetector()

        result_no_dom = detector.detect(btc_candles=candles, fear_greed=55.0)
        result_high_dom = detector.detect(
            btc_candles=candles, fear_greed=55.0, btc_dominance=65.0,
        )

        # High dominance (>55%) is risk-off, should drag score down
        assert result_high_dom.score <= result_no_dom.score

    def test_none_fear_greed_none_dominance(self):
        """All-None optional params still produce a valid result."""
        candles = _make_btc_candles(250, trend="up")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=None, btc_dominance=None)

        assert isinstance(result, MarketRegime)
        assert result.vix_level is None


# ---------------------------------------------------------------------------
# Tests: _classify helper (unit)
# ---------------------------------------------------------------------------

class TestClassifyHelper:
    """Direct tests of the _classify priority rules."""

    def test_extreme_fear_overrides_all(self):
        assert _classify(btc_vs_200sma=0.1, adx=30.0, fear_greed=10.0) == RegimeLabel.HIGH_VOL_CRISIS

    def test_trending_up_above_sma_strong_adx(self):
        assert _classify(btc_vs_200sma=0.05, adx=30.0, fear_greed=50.0) == RegimeLabel.TRENDING_UP

    def test_trending_down_below_sma_strong_adx(self):
        assert _classify(btc_vs_200sma=-0.05, adx=30.0, fear_greed=50.0) == RegimeLabel.TRENDING_DOWN

    def test_greed_weak_adx_trends_up(self):
        assert _classify(btc_vs_200sma=-0.01, adx=15.0, fear_greed=80.0) == RegimeLabel.TRENDING_UP

    def test_neutral_weak_adx_range_bound(self):
        assert _classify(btc_vs_200sma=0.01, adx=15.0, fear_greed=50.0) == RegimeLabel.RANGE_BOUND

    def test_none_fear_greed_range_bound(self):
        assert _classify(btc_vs_200sma=0.0, adx=15.0, fear_greed=None) == RegimeLabel.RANGE_BOUND


# ---------------------------------------------------------------------------
# Tests: _composite_score helper (unit)
# ---------------------------------------------------------------------------

class TestCompositeScore:
    """Direct tests of the composite score computation."""

    def test_neutral_inputs(self):
        score = _composite_score(btc_vs_200sma=0.0, fear_greed=50.0, btc_dominance=None)
        assert score == pytest.approx(0.0, abs=0.01)

    def test_max_bullish(self):
        score = _composite_score(btc_vs_200sma=0.15, fear_greed=100.0, btc_dominance=None)
        assert score > 0.5

    def test_max_bearish(self):
        score = _composite_score(btc_vs_200sma=-0.15, fear_greed=0.0, btc_dominance=None)
        assert score < -0.5

    def test_score_clamped_to_range(self):
        """Score must always be in [-1.0, +1.0]."""
        score = _composite_score(btc_vs_200sma=1.0, fear_greed=100.0, btc_dominance=30.0)
        assert -1.0 <= score <= 1.0

        score = _composite_score(btc_vs_200sma=-1.0, fear_greed=0.0, btc_dominance=70.0)
        assert -1.0 <= score <= 1.0

    def test_high_dominance_drags_score(self):
        """BTC dominance >55% adds a negative component."""
        no_dom = _composite_score(btc_vs_200sma=0.05, fear_greed=60.0, btc_dominance=None)
        hi_dom = _composite_score(btc_vs_200sma=0.05, fear_greed=60.0, btc_dominance=65.0)
        assert hi_dom < no_dom

    def test_low_dominance_slightly_positive(self):
        """BTC dominance <55% adds a mildly positive component (alt-season)."""
        no_dom = _composite_score(btc_vs_200sma=0.0, fear_greed=50.0, btc_dominance=None)
        lo_dom = _composite_score(btc_vs_200sma=0.0, fear_greed=50.0, btc_dominance=40.0)
        assert lo_dom > no_dom

    def test_no_components_returns_zero(self):
        """With no data at all (only sma signal at 0), score is 0."""
        score = _composite_score(btc_vs_200sma=0.0, fear_greed=None, btc_dominance=None)
        assert score == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Tests: MarketRegime output structure
# ---------------------------------------------------------------------------

class TestCryptoRegimeOutputStructure:
    """Verify the MarketRegime output has all expected fields populated."""

    def test_all_fields_populated(self):
        candles = _make_btc_candles(250, trend="up")
        detector = CryptoRegimeDetector()

        result = detector.detect(btc_candles=candles, fear_greed=55.0, btc_dominance=52.0)

        assert result.label in (
            RegimeLabel.TRENDING_UP,
            RegimeLabel.TRENDING_DOWN,
            RegimeLabel.RANGE_BOUND,
            RegimeLabel.HIGH_VOL_CRISIS,
        )
        assert -1.0 <= result.score <= 1.0
        assert result.vix_level == 55.0
        assert result.spy_vs_200sma is not None
        assert result.adx is not None
        assert result.adx >= 0
        assert result.bb_width is not None
        assert result.bb_width > 0

    def test_score_range_multiple_conditions(self):
        """Score stays in [-1, 1] across various input combinations."""
        detector = CryptoRegimeDetector()

        scenarios = [
            (250, "up", 90.0, 45.0),
            (250, "down", 10.0, 65.0),
            (250, "sideways", 50.0, None),
            (250, "up", None, None),
        ]
        for n, trend, fg, dom in scenarios:
            candles = _make_btc_candles(n, trend=trend)
            result = detector.detect(btc_candles=candles, fear_greed=fg, btc_dominance=dom)
            assert -1.0 <= result.score <= 1.0, (
                f"Score out of range for trend={trend}, fg={fg}, dom={dom}: {result.score}"
            )
