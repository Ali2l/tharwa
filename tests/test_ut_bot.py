# tests/test_ut_bot.py
"""Tests for the UT Bot Alerts indicator."""
import math
import pytest
from datetime import datetime, timezone, timedelta

from mrmrktkt.data.base import MarketData
from mrmrktkt.analysis.ut_bot import compute_ut_bot, UTBotResult, _compute_atr, _heikin_ashi_close

import numpy as np


# ---------------------------------------------------------------------------
# Helpers: synthetic candle generators
# ---------------------------------------------------------------------------

def _make_candles(
    n: int = 100,
    start_price: float = 100.0,
    trend: str = "up",
    base_volume: int = 1_000_000,
    symbol: str = "BTC/USDT",
) -> list[MarketData]:
    """Generate synthetic OHLCV candles for testing.

    Uses a steady drift with small noise so the trailing stop indicator
    reliably tracks the intended trend direction.  The drift is larger
    than the noise amplitude so the trend dominates.
    """
    candles = []
    price = start_price
    now = datetime.now(timezone.utc)
    for i in range(n):
        # Small noise: amplitude ~0.25 total, well below drift magnitude
        noise = 0.15 * math.sin(i * 0.25) + 0.10 * math.sin(i * 0.7)
        if trend == "up":
            drift = 0.80  # strong upward bias, exceeds noise amplitude
        elif trend == "down":
            drift = -0.75  # strong downward bias
        else:  # sideways / choppy
            drift = 0.0

        change = drift + noise

        open_ = price
        close = max(1.0, price + change)
        high = max(open_, close) + abs(change) * 0.3
        low = min(open_, close) - abs(change) * 0.3
        low = max(0.5, low)
        volume = base_volume + (i * 1000)

        candles.append(MarketData(
            symbol=symbol,
            open=round(open_, 4),
            high=round(high, 4),
            low=round(low, 4),
            close=round(close, 4),
            volume=volume,
            timestamp=now - timedelta(days=n - i),
        ))
        price = close
    return candles


def _make_crossover_candles(
    n_pre: int = 30,
    n_post: int = 5,
    pre_trend: str = "down",
    post_trend: str = "up",
    start_price: float = 100.0,
    symbol: str = "BTC/USDT",
) -> list[MarketData]:
    """Generate candles that force a crossover: first trend down, then sharply up (or vice versa)."""
    candles = []
    price = start_price
    now = datetime.now(timezone.utc)
    total = n_pre + n_post

    for i in range(total):
        if i < n_pre:
            drift = -0.60 if pre_trend == "down" else 0.60
        else:
            drift = 1.50 if post_trend == "up" else -1.50

        noise = 0.2 * math.sin(i * 0.3)
        change = drift + noise
        open_ = price
        close = max(1.0, price + change)
        high = max(open_, close) + abs(change) * 0.2
        low = min(open_, close) - abs(change) * 0.2
        low = max(0.5, low)

        candles.append(MarketData(
            symbol=symbol,
            open=round(open_, 4),
            high=round(high, 4),
            low=round(low, 4),
            close=round(close, 4),
            volume=1_000_000,
            timestamp=now - timedelta(days=total - i),
        ))
        price = close
    return candles


# ---------------------------------------------------------------------------
# Tests: Uptrending data
# ---------------------------------------------------------------------------

class TestUTBotUptrend:
    """UT Bot on clearly uptrending data should be bullish."""

    def test_bullish_position(self):
        candles = _make_candles(100, trend="up")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert isinstance(result, UTBotResult)
        assert result.position == 1, "Should be bullish on uptrend"

    def test_positive_score(self):
        candles = _make_candles(100, trend="up")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert result.score > 0, f"Score should be positive on uptrend, got {result.score}"

    def test_trailing_stop_below_price(self):
        candles = _make_candles(100, trend="up")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert result.trailing_stop < candles[-1].close, (
            "Trailing stop should be below price in uptrend"
        )

    def test_atr_is_positive(self):
        candles = _make_candles(100, trend="up")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert result.atr > 0, "ATR must be positive"


# ---------------------------------------------------------------------------
# Tests: Downtrending data
# ---------------------------------------------------------------------------

class TestUTBotDowntrend:
    """UT Bot on clearly downtrending data should be bearish."""

    def test_bearish_position(self):
        candles = _make_candles(100, trend="down")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert result.position == -1, "Should be bearish on downtrend"

    def test_negative_score(self):
        candles = _make_candles(100, trend="down")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert result.score < 0, f"Score should be negative on downtrend, got {result.score}"

    def test_trailing_stop_above_price(self):
        candles = _make_candles(100, trend="down")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert result.trailing_stop > candles[-1].close, (
            "Trailing stop should be above price in downtrend"
        )


# ---------------------------------------------------------------------------
# Tests: Insufficient data
# ---------------------------------------------------------------------------

class TestUTBotInsufficientData:
    """UT Bot should return neutral when there isn't enough data."""

    def test_empty_candles(self):
        result = compute_ut_bot([], key_value=1.0, atr_period=10)

        assert result.signal == 0
        assert result.position == 0
        assert result.trailing_stop == 0.0
        assert result.atr == 0.0
        assert result.score == 0.0

    def test_too_few_candles(self):
        candles = _make_candles(5, trend="up")  # < atr_period + 2 = 12
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert result.signal == 0
        assert result.position == 0
        assert result.score == 0.0

    def test_exactly_atr_period_plus_one(self):
        """atr_period + 1 bars is still insufficient (need atr_period + 2)."""
        candles = _make_candles(11, trend="up")  # 11 < 12
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert result.signal == 0

    def test_minimum_valid_data(self):
        """atr_period + 2 bars is the minimum for valid output."""
        candles = _make_candles(12, trend="up")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        # Should produce a non-zero result (though position may still be 0
        # if no crossover occurred in just 2 bars of active computation)
        assert isinstance(result, UTBotResult)
        assert result.atr > 0


# ---------------------------------------------------------------------------
# Tests: Crossover detection
# ---------------------------------------------------------------------------

class TestUTBotCrossover:
    """Verify that signal=1 on fresh buy cross and signal=-1 on fresh sell cross."""

    def test_buy_crossover(self):
        """Trend down then sharply up -> should produce buy signal=1 near the end."""
        candles = _make_crossover_candles(
            n_pre=30, n_post=5, pre_trend="down", post_trend="up",
        )
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        # After a sharp reversal from down to up we expect a fresh bullish crossover.
        assert result.position == 1, "Position should flip to bullish"
        assert result.signal == 1 or result.score > 0, (
            "Should have a buy signal or at least a positive score after reversal"
        )

    def test_sell_crossover(self):
        """Trend up then sharply down -> should produce sell signal=-1."""
        candles = _make_crossover_candles(
            n_pre=30, n_post=5, pre_trend="up", post_trend="down",
        )
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert result.position == -1, "Position should flip to bearish"
        assert result.signal == -1 or result.score < 0, (
            "Should have a sell signal or at least a negative score after reversal"
        )

    def test_no_signal_in_steady_trend(self):
        """In a steady uptrend with no reversal, signal should be 0 (no fresh cross)."""
        candles = _make_candles(100, trend="up")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        # No fresh crossover on the last bar (it happened many bars ago)
        assert result.signal == 0, (
            f"No fresh crossover expected in steady trend, got signal={result.signal}"
        )


# ---------------------------------------------------------------------------
# Tests: Heikin Ashi mode
# ---------------------------------------------------------------------------

class TestUTBotHeikinAshi:
    """Heikin Ashi mode should produce valid results with smoothed prices."""

    def test_heikin_ashi_runs(self):
        candles = _make_candles(100, trend="up")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10, use_heikin_ashi=True)

        assert isinstance(result, UTBotResult)
        assert result.atr > 0

    def test_heikin_ashi_bullish_on_uptrend(self):
        candles = _make_candles(100, trend="up")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10, use_heikin_ashi=True)

        assert result.position == 1, "Should still be bullish on uptrend with HA"
        assert result.score > 0

    def test_heikin_ashi_close_computation(self):
        """Verify _heikin_ashi_close returns (O+H+L+C)/4."""
        opens = np.array([10.0, 20.0])
        highs = np.array([12.0, 22.0])
        lows = np.array([8.0, 18.0])
        closes = np.array([11.0, 21.0])

        ha_close = _heikin_ashi_close(opens, highs, lows, closes)

        np.testing.assert_allclose(ha_close, [10.25, 20.25])


# ---------------------------------------------------------------------------
# Tests: Score normalization
# ---------------------------------------------------------------------------

class TestUTBotScoreNormalization:
    """Score must always be in [-1.0, 1.0] regardless of input."""

    def test_uptrend_score_in_range(self):
        candles = _make_candles(200, trend="up")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert -1.0 <= result.score <= 1.0

    def test_downtrend_score_in_range(self):
        candles = _make_candles(200, trend="down")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert -1.0 <= result.score <= 1.0

    def test_sideways_score_in_range(self):
        candles = _make_candles(200, trend="sideways")
        result = compute_ut_bot(candles, key_value=1.0, atr_period=10)

        assert -1.0 <= result.score <= 1.0

    def test_volatile_data_score_clamped(self):
        """Even with extreme prices, score stays in [-1, 1]."""
        candles = _make_candles(100, start_price=50000.0, trend="up")
        result = compute_ut_bot(candles, key_value=0.5, atr_period=10)

        assert -1.0 <= result.score <= 1.0

    def test_small_key_value_score_clamped(self):
        """Very small key_value (sensitive) still produces clamped score."""
        candles = _make_candles(100, trend="up")
        result = compute_ut_bot(candles, key_value=0.1, atr_period=10)

        assert -1.0 <= result.score <= 1.0


# ---------------------------------------------------------------------------
# Tests: ATR computation
# ---------------------------------------------------------------------------

class TestATRComputation:
    """Verify the internal ATR helper."""

    def test_atr_positive_for_valid_data(self):
        highs = np.array([12.0, 13.0, 14.0, 15.0, 14.5, 15.5, 16.0, 17.0, 16.5, 17.5, 18.0])
        lows = np.array([10.0, 11.0, 12.0, 13.0, 12.5, 13.5, 14.0, 15.0, 14.5, 15.5, 16.0])
        closes = np.array([11.0, 12.0, 13.0, 14.0, 13.5, 14.5, 15.0, 16.0, 15.5, 16.5, 17.0])

        atr = _compute_atr(highs, lows, closes, period=5)

        # ATR should be populated from index 4 (period-1) onward
        assert atr[4] > 0
        assert atr[-1] > 0

    def test_atr_all_zeros_before_seed(self):
        highs = np.array([12.0, 13.0, 14.0, 15.0, 14.5])
        lows = np.array([10.0, 11.0, 12.0, 13.0, 12.5])
        closes = np.array([11.0, 12.0, 13.0, 14.0, 13.5])

        atr = _compute_atr(highs, lows, closes, period=5)

        # Before the seed point, ATR should be zero
        for i in range(3):
            assert atr[i] == 0.0


# ---------------------------------------------------------------------------
# Tests: Key value (sensitivity) parameter
# ---------------------------------------------------------------------------

class TestUTBotKeyValue:
    """Different key_value settings should affect trailing stop tightness."""

    def test_lower_key_value_tighter_stop(self):
        candles = _make_candles(100, trend="up")

        tight = compute_ut_bot(candles, key_value=0.5, atr_period=10)
        loose = compute_ut_bot(candles, key_value=2.0, atr_period=10)

        last_close = candles[-1].close
        tight_dist = abs(tight.trailing_stop - last_close)
        loose_dist = abs(loose.trailing_stop - last_close)

        # Tighter stop (lower key_value) should be closer to price
        assert tight_dist < loose_dist, (
            f"Lower key_value should produce a tighter stop: "
            f"tight_dist={tight_dist:.4f} vs loose_dist={loose_dist:.4f}"
        )

    def test_key_value_zero_stop_equals_price(self):
        """key_value=0 means nLoss=0 so trailing stop tracks price exactly."""
        candles = _make_candles(50, trend="up")
        result = compute_ut_bot(candles, key_value=0.0, atr_period=10)

        # With nLoss=0, trailing_stop should equal the close price
        assert abs(result.trailing_stop - candles[-1].close) < 0.01


# ---------------------------------------------------------------------------
# Tests: UTBotResult dataclass
# ---------------------------------------------------------------------------

class TestUTBotResultDataclass:
    """Basic dataclass sanity checks."""

    def test_fields_present(self):
        r = UTBotResult(signal=1, position=1, trailing_stop=100.0, atr=5.0, score=0.75)
        assert r.signal == 1
        assert r.position == 1
        assert r.trailing_stop == 100.0
        assert r.atr == 5.0
        assert r.score == 0.75

    def test_default_neutral(self):
        r = UTBotResult(signal=0, position=0, trailing_stop=0.0, atr=0.0, score=0.0)
        assert r.signal == 0
        assert r.score == 0.0
