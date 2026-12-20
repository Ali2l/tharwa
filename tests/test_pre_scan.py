"""Tests for pre-scan hard filters."""
import pytest
from datetime import datetime, timezone

from mrmrktkt.data.base import FundamentalData, MarketData
from mrmrktkt.screening.pre_scan import ScanFilterResult, passes_pre_scan
from mrmrktkt.screening.pre_scan import passes_momentum_filter, MomentumFilterResult, detect_gap_up


class _FakeTechnical:
    def __init__(self, rsi=65.0, sma_20=48.0, sma_50=45.0, score=0.5):
        self.rsi = rsi
        self.sma_20 = sma_20
        self.sma_50 = sma_50
        self.score = score


def _make_candles(
    count: int, close: float = 50.0, volume: int = 2_000_000
) -> list[MarketData]:
    """Create a list of fake candles with uniform price and volume."""
    return [
        MarketData(
            symbol="TEST",
            open=close,
            high=close * 1.02,
            low=close * 0.98,
            close=close,
            volume=volume,
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        for _ in range(count)
    ]


def test_all_filters_pass():
    """All five filters pass for a healthy stock with good fundamentals.

    Historical candles (avg window) are at 1M volume; the current (last)
    candle is 3M so relative_volume = 3.0 which clears the 1.5 threshold.
    """
    # 99 historical candles at 1M + 1 current candle at 3M
    candles = _make_candles(99, close=50.0, volume=1_000_000)
    candles.append(
        MarketData(
            symbol="TEST",
            open=50.0,
            high=51.0,
            low=49.0,
            close=50.0,
            volume=3_000_000,
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
    )
    fundamentals = FundamentalData(symbol="TEST", market_cap=10_000_000_000.0)

    result = passes_pre_scan("TEST", candles, fundamentals)

    assert result.passed is True
    assert result.reason == ""
    assert result.price == 50.0
    assert result.volume == 3_000_000
    assert result.avg_volume > 0
    assert result.relative_volume > 0


def test_f1_price_too_low():
    """F1: price below minimum is rejected."""
    # $1.50 is below the default $2.00 minimum
    candles = _make_candles(100, close=1.50, volume=2_000_000)

    result = passes_pre_scan("TEST", candles)

    assert result.passed is False
    assert "price" in result.reason


def test_f2_market_cap_too_low():
    """F2: market cap below threshold is rejected."""
    # candles pass F1 ($50), F3 (2M vol), F4 (avg 2M), F5 (rel_vol=1.0 but
    # we need to beat F5 too — use 100 candles uniform so rel_vol = current/avg = 1.0,
    # which would fail F5 at default 1.5. Disable F5 to isolate F2.)
    candles = _make_candles(100, close=50.0, volume=2_000_000)
    fundamentals = FundamentalData(symbol="TEST", market_cap=100_000_000.0)  # $100M

    result = passes_pre_scan(
        "TEST", candles, fundamentals, min_relative_volume=0.0
    )

    assert result.passed is False
    assert "market_cap" in result.reason


def test_f2_skipped_when_no_fundamentals():
    """F2 is skipped entirely when fundamentals=None; symbol passes if other filters ok."""
    # 100 uniform candles at $50, 3M volume. Relative vol = 1.0 but we
    # disable F4 and F5 to isolate the F2 skip behaviour.
    candles = _make_candles(100, close=50.0, volume=2_000_000)

    result = passes_pre_scan(
        "TEST", candles, None, min_avg_volume=0.0, min_relative_volume=0.0
    )

    assert result.passed is True


def test_f2_skipped_when_market_cap_none():
    """F2 is skipped when fundamentals exist but market_cap field is None."""
    candles = _make_candles(100, close=50.0, volume=2_000_000)
    fundamentals = FundamentalData(symbol="TEST", market_cap=None)

    result = passes_pre_scan(
        "TEST", candles, fundamentals, min_avg_volume=0.0, min_relative_volume=0.0
    )

    assert result.passed is True


def test_f3_volume_too_low():
    """F3: current volume below minimum is rejected."""
    # 100 candles all with volume=100_000 — below 500K.
    # Disable F4 and F5 to isolate F3.
    candles = _make_candles(100, close=50.0, volume=100_000)

    result = passes_pre_scan(
        "TEST", candles, min_avg_volume=0.0, min_relative_volume=0.0
    )

    assert result.passed is False
    # Reason should mention "volume" but NOT "avg_volume"
    assert "volume" in result.reason
    assert "avg" not in result.reason


def test_f4_avg_volume_too_low():
    """F4: average volume below minimum is rejected."""
    # Build 100 candles where historical avg is 500K (below 1M default),
    # but make the last candle's volume high enough to pass F3.
    # candles[-91:-1] = indices 9..98 (90 candles) all at 500K → avg = 500K
    candles = _make_candles(100, close=50.0, volume=500_000)
    # Override the final candle so current volume passes F3 (>= 500K) and
    # relative_volume check is disabled.
    candles[-1] = MarketData(
        symbol="TEST",
        open=50.0,
        high=51.0,
        low=49.0,
        close=50.0,
        volume=2_000_000,  # passes F3
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )

    result = passes_pre_scan(
        "TEST", candles, min_relative_volume=0.0
    )

    assert result.passed is False
    assert "avg_volume" in result.reason


def test_f5_relative_volume_too_low():
    """F5: relative volume (current / avg) below threshold is rejected."""
    # All 100 candles at 2M volume. avg of candles[-91:-1] ≈ 2M.
    # Current (last) candle is also 2M → rel_vol ≈ 1.0 < 1.5 default.
    candles = _make_candles(100, close=50.0, volume=2_000_000)

    result = passes_pre_scan("TEST", candles)

    assert result.passed is False
    assert "rel_volume" in result.reason


def test_empty_candles():
    """Empty candle list is rejected immediately."""
    result = passes_pre_scan("TEST", [])

    assert result.passed is False
    assert "no candles" in result.reason


def test_custom_thresholds():
    """Very loose custom thresholds allow an otherwise-failing symbol through."""
    # price=$1.00 and volume=100 would fail all defaults, but with custom
    # thresholds they easily pass.
    candles = _make_candles(100, close=1.00, volume=100)

    result = passes_pre_scan(
        "TEST",
        candles,
        min_price=0.5,
        min_volume=50,
        min_avg_volume=0.0,
        min_relative_volume=0.0,
    )

    assert result.passed is True


def test_filter_order_price_first():
    """When both F1 (price) and F3 (volume) fail, F1 is reported because it is checked first."""
    # price=$1 fails F1; volume=100 would fail F3.
    # Disable F4/F5 so the only competing failure is F3.
    candles = _make_candles(100, close=1.00, volume=100)

    result = passes_pre_scan(
        "TEST", candles, min_avg_volume=0.0, min_relative_volume=0.0
    )

    assert result.passed is False
    assert "price" in result.reason


def test_result_contains_computed_values():
    """ScanFilterResult is populated with computed price, volume, avg_volume, relative_volume."""
    candles = _make_candles(100, close=50.0, volume=2_000_000)

    result = passes_pre_scan(
        "TEST", candles, min_avg_volume=0.0, min_relative_volume=0.0
    )

    assert result.price == 50.0
    assert result.volume == 2_000_000
    assert result.avg_volume > 0.0
    assert result.relative_volume > 0.0


# ---------------------------------------------------------------------------
# Momentum filter tests (T1-T6) — tests 13-21
# ---------------------------------------------------------------------------

def test_momentum_all_pass():
    """All momentum filters pass for a strong trending stock."""
    candles = _make_candles(100, close=50.0, volume=2_000_000)
    tech = _FakeTechnical(rsi=65.0, sma_20=48.0, sma_50=45.0)

    # Disable T4/T5/T6 because uniform-price candles have 0% returns and 0% volatility.
    # The goal here is to confirm T1-T3 accept the symbol when all conditions are met.
    result = passes_momentum_filter(
        "TEST", candles, tech,
        require_week_positive=False,
        require_month_positive=False,
        min_weekly_volatility=0,
    )

    assert result.passed is True
    assert result.reason == ""


def test_momentum_t1_below_sma20():
    """T1: price below SMA-20 is rejected."""
    candles = _make_candles(100, close=50.0)
    tech = _FakeTechnical(sma_20=55.0)  # price 50 < sma_20 55

    result = passes_momentum_filter("TEST", candles, tech)

    assert result.passed is False
    assert "SMA-20" in result.reason


def test_momentum_t2_below_sma50():
    """T2: price below SMA-50 is rejected (SMA-20 passes)."""
    candles = _make_candles(100, close=50.0)
    tech = _FakeTechnical(sma_20=48.0, sma_50=55.0)  # price 50 < sma_50 55

    result = passes_momentum_filter("TEST", candles, tech)

    assert result.passed is False
    assert "SMA-50" in result.reason


def test_momentum_t3_low_rsi():
    """T3: RSI below minimum is rejected."""
    candles = _make_candles(100, close=50.0)
    tech = _FakeTechnical(rsi=45.0, sma_20=48.0, sma_50=45.0)  # RSI 45 < 60

    result = passes_momentum_filter("TEST", candles, tech)

    assert result.passed is False
    assert "RSI" in result.reason


def test_momentum_t4_negative_week_return():
    """T4: negative 1-week return is rejected."""
    # candles[-6].close = 50.0 (95th candle), candles[-1].close = 45.0 (last 5 candles)
    # week_return = (45 - 50) / 50 * 100 = -10%  → fails T4
    # T4 is checked before T6 in the filter chain, so T4 fires first.
    candles = _make_candles(95, close=50.0) + _make_candles(5, close=45.0)
    # sma values must be below current price (45.0) to pass T1/T2
    tech = _FakeTechnical(rsi=65.0, sma_20=44.0, sma_50=43.0)

    result = passes_momentum_filter("TEST", candles, tech)

    assert result.passed is False
    assert "1-week" in result.reason


def test_momentum_t5_negative_month_return():
    """T5: negative 1-month return is rejected (1-week passes)."""
    # Layout: 79 @55, 16 @48, 5 @50  (total 100)
    # Index mapping (0-based):
    #   0-78   → close=55  (79 candles)
    #   79-94  → close=48  (16 candles)
    #   95-99  → close=50  (5 candles)
    # candles[-22] = index 78 → close=55
    # candles[-1]  = index 99 → close=50
    # month_return = (50 - 55) / 55 * 100 ≈ -9.1%  → fails T5
    # candles[-6]  = index 94 → close=48  (still in the 48-block)
    # week_return  = (50 - 48) / 48 * 100 ≈ +4.2%  → passes T4
    # Disable T6 (volatility) so only T5 can reject.
    candles = (
        _make_candles(79, close=55.0)
        + _make_candles(16, close=48.0)
        + _make_candles(5, close=50.0)
    )
    tech = _FakeTechnical(rsi=65.0, sma_20=49.0, sma_50=47.0)

    result = passes_momentum_filter(
        "TEST", candles, tech,
        min_weekly_volatility=0,
    )

    assert result.passed is False
    assert "1-month" in result.reason


def test_momentum_t6_low_volatility():
    """T6: near-zero weekly volatility is rejected."""
    # All candles at same price → std dev = 0%
    candles = _make_candles(100, close=50.0)
    tech = _FakeTechnical(rsi=65.0, sma_20=48.0, sma_50=45.0)

    result = passes_momentum_filter(
        "TEST", candles, tech,
        require_week_positive=False,
        require_month_positive=False,
    )

    assert result.passed is False
    assert "volatility" in result.reason


def test_momentum_sma_none_skipped():
    """When SMA values are None the SMA tier filters are skipped."""
    candles = _make_candles(100, close=50.0)
    tech = _FakeTechnical(rsi=65.0, sma_20=None, sma_50=None)

    result = passes_momentum_filter(
        "TEST", candles, tech,
        require_week_positive=False,
        require_month_positive=False,
        min_weekly_volatility=0,
    )

    assert result.passed is True


def test_momentum_disabled_via_flags():
    """Passing all-False/zero flags overrides every filter so anything passes."""
    candles = _make_candles(100, close=1.0)
    tech = _FakeTechnical(rsi=20.0, sma_20=100.0, sma_50=100.0)

    result = passes_momentum_filter(
        "TEST", candles, tech,
        require_above_sma20=False,
        require_above_sma50=False,
        min_rsi=0,
        require_week_positive=False,
        require_month_positive=False,
        min_weekly_volatility=0,
    )

    assert result.passed is True


# ---------------------------------------------------------------------------
# Gap-up detection tests — tests 22-25
# ---------------------------------------------------------------------------

def test_detect_gap_up_positive():
    """A gap of +6% from previous close is detected and returned."""
    candles = [
        MarketData(
            symbol="TEST", open=49.0, high=51.0, low=49.0, close=50.0,
            volume=1_000_000, timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ),
        MarketData(
            symbol="TEST", open=53.0, high=54.0, low=52.0, close=53.5,
            volume=2_000_000, timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
        ),
    ]

    gap = detect_gap_up("TEST", candles, min_gap_pct=2.0)

    assert gap is not None
    assert gap == pytest.approx(6.0, abs=0.1)


def test_detect_gap_up_too_small():
    """A gap of +1% is below the 2% threshold and returns None."""
    candles = [
        MarketData(
            symbol="TEST", open=50.0, high=51.0, low=49.5, close=50.0,
            volume=1_000_000, timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ),
        MarketData(
            symbol="TEST", open=50.5, high=51.0, low=50.0, close=50.5,
            volume=1_500_000, timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
        ),
    ]

    gap = detect_gap_up("TEST", candles, min_gap_pct=2.0)

    assert gap is None


def test_detect_gap_up_negative():
    """A gap-down (open below prev close) returns None."""
    candles = [
        MarketData(
            symbol="TEST", open=50.0, high=51.0, low=49.5, close=50.0,
            volume=1_000_000, timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ),
        MarketData(
            symbol="TEST", open=48.0, high=49.0, low=47.5, close=48.5,
            volume=2_000_000, timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
        ),
    ]

    gap = detect_gap_up("TEST", candles, min_gap_pct=2.0)

    assert gap is None


def test_detect_gap_up_insufficient_candles():
    """With only one candle there is no previous close — returns None."""
    candles = [
        MarketData(
            symbol="TEST", open=50.0, high=51.0, low=49.5, close=50.0,
            volume=1_000_000, timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ),
    ]

    gap = detect_gap_up("TEST", candles, min_gap_pct=2.0)

    assert gap is None
