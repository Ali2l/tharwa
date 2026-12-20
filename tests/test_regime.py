import pytest
from datetime import datetime, timezone, timedelta

from mrmrktkt.data.base import MarketData
from mrmrktkt.analysis.regime import (
    RegimeDetector,
    MarketRegime,
    RegimeLabel,
    RegimeInputs,
)


def _make_spy_candles(
    n: int = 250, trend: str = "up", start_price: float = 450.0
) -> list[MarketData]:
    """Generate synthetic SPY candles."""
    candles = []
    price = start_price
    now = datetime.now(timezone.utc)
    for i in range(n):
        if trend == "up":
            change = 0.8
        elif trend == "down":
            change = -0.8
        else:  # sideways
            change = 0.2 * (1 if i % 2 == 0 else -1)

        open_ = price
        close = price + change
        high = max(open_, close) + 1.0
        low = min(open_, close) - 1.0
        candles.append(MarketData(
            symbol="SPY",
            open=round(open_, 2),
            high=round(high, 2),
            low=round(low, 2),
            close=round(close, 2),
            volume=50_000_000,
            timestamp=now - timedelta(days=n - i),
        ))
        price = close
    return candles


def test_regime_labels():
    assert RegimeLabel.TRENDING_UP == "trending_up"
    assert RegimeLabel.TRENDING_DOWN == "trending_down"
    assert RegimeLabel.RANGE_BOUND == "range_bound"
    assert RegimeLabel.HIGH_VOL_CRISIS == "high_vol_crisis"


def test_market_regime_dataclass():
    regime = MarketRegime(
        label=RegimeLabel.TRENDING_UP,
        score=0.7,
        vix_level=15.0,
        spy_vs_200sma=0.05,
        adx=30.0,
        bb_width=0.04,
    )
    assert regime.label == RegimeLabel.TRENDING_UP
    assert -1.0 <= regime.score <= 1.0


def test_detect_trending_up():
    detector = RegimeDetector()
    spy_candles = _make_spy_candles(n=250, trend="up")
    inputs = RegimeInputs(
        spy_candles=spy_candles,
        vix_level=14.0,
    )
    result = detector.detect(inputs)
    assert isinstance(result, MarketRegime)
    assert result.label == RegimeLabel.TRENDING_UP
    assert result.score > 0.0


def test_detect_trending_down():
    detector = RegimeDetector()
    spy_candles = _make_spy_candles(n=250, trend="down")
    inputs = RegimeInputs(
        spy_candles=spy_candles,
        vix_level=22.0,
    )
    result = detector.detect(inputs)
    assert isinstance(result, MarketRegime)
    assert result.label == RegimeLabel.TRENDING_DOWN
    assert result.score < 0.0


def test_detect_high_vol_crisis():
    detector = RegimeDetector()
    spy_candles = _make_spy_candles(n=250, trend="down")
    inputs = RegimeInputs(
        spy_candles=spy_candles,
        vix_level=35.0,
    )
    result = detector.detect(inputs)
    assert result.label == RegimeLabel.HIGH_VOL_CRISIS
    assert result.score < -0.5


def test_detect_range_bound():
    detector = RegimeDetector()
    spy_candles = _make_spy_candles(n=250, trend="sideways")
    inputs = RegimeInputs(
        spy_candles=spy_candles,
        vix_level=16.0,
    )
    result = detector.detect(inputs)
    assert result.label == RegimeLabel.RANGE_BOUND


def test_composite_score_with_all_inputs():
    detector = RegimeDetector()
    spy_candles = _make_spy_candles(n=250, trend="up")
    inputs = RegimeInputs(
        spy_candles=spy_candles,
        vix_level=14.0,
        put_call_ratio=0.8,
        advance_decline_ratio=1.5,
        new_highs=200,
        new_lows=30,
    )
    result = detector.detect(inputs)
    assert -1.0 <= result.score <= 1.0
    assert result.vix_level == 14.0


def test_insufficient_data():
    detector = RegimeDetector()
    spy_candles = _make_spy_candles(n=10, trend="up")
    inputs = RegimeInputs(spy_candles=spy_candles, vix_level=15.0)
    result = detector.detect(inputs)
    # Should default to range-bound with neutral score
    assert result.label == RegimeLabel.RANGE_BOUND
    assert result.score == 0.0
