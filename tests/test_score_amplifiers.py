"""Tests for score amplifiers in CombinedScorer.score().

Covers:
- RSI pullback bonus (40-60 in bullish regime)
- RSI overextended penalty (> 70)
- Volume bonus (>= 1.5x and >= 3.0x)
- Week / month return bonus (positive only)
- Gap-up bonus (2-5% and > 5%)
- Stacking of all amplifiers
- Clamping to [-1, +1]
"""
import pytest

from mrmrktkt.analysis.scorer import CombinedScorer, AnalysisResult, StockType
from mrmrktkt.core.config import AnalysisWeights


# ---------------------------------------------------------------------------
# Minimal duck-typed fakes — no real Score objects needed
# ---------------------------------------------------------------------------

class _FakeTechnical:
    def __init__(self, score=0.0, rsi=50.0, volume_ratio=1.0):
        self.score = score
        self.rsi = rsi
        self.volume_ratio = volume_ratio


class _FakeFundamental:
    def __init__(self, score=0.0):
        self.score = score


class _FakeSentiment:
    def __init__(self, score=0.0):
        self.score = score


class _FakeML:
    def __init__(self, score=0.0, cold_start_active=False, suggested_weight=0.15):
        self.score = score
        self.cold_start_active = cold_start_active
        self.suggested_weight = suggested_weight


class _FakeRegime:
    def __init__(self, label="TRENDING_UP"):
        self.label = label


# ---------------------------------------------------------------------------
# Convenience wrapper
# ---------------------------------------------------------------------------

def _score(
    rsi=50.0,
    volume_ratio=1.0,
    tech_score=0.0,
    week_return=None,
    month_return=None,
    gap_pct=None,
    regime_label="TRENDING_UP",
) -> AnalysisResult:
    scorer = CombinedScorer(AnalysisWeights())
    return scorer.score(
        symbol="TEST",
        technical=_FakeTechnical(score=tech_score, rsi=rsi, volume_ratio=volume_ratio),
        fundamental=_FakeFundamental(),
        sentiment=_FakeSentiment(),
        ml=_FakeML(),
        regime=_FakeRegime(label=regime_label),
        week_return=week_return,
        month_return=month_return,
        gap_pct=gap_pct,
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_baseline_no_amplifiers():
    """No amplifiers when RSI normal, volume normal, no returns."""
    # RSI=50 in RANGE_BOUND (not bullish) → no RSI bonus
    # volume_ratio=1.0 < 1.5 → no volume bonus
    # no returns, no gap
    result = _score(rsi=50.0, volume_ratio=1.0, regime_label="RANGE_BOUND")
    assert result.final_score == pytest.approx(0.0, abs=0.01)


def test_rsi_pullback_bonus():
    """RSI 40-60 in bullish regime gets +0.05."""
    result = _score(rsi=50.0, volume_ratio=1.0, regime_label="TRENDING_UP")
    assert result.final_score == pytest.approx(0.05, abs=0.01)


def test_rsi_pullback_no_bonus_bearish_regime():
    """RSI 40-60 in bearish regime gets no bonus."""
    result = _score(rsi=50.0, volume_ratio=1.0, regime_label="TRENDING_DOWN")
    assert result.final_score == pytest.approx(0.0, abs=0.01)


def test_rsi_overextended_penalty():
    """RSI > 70 gets -0.05 penalty."""
    result = _score(rsi=75.0, volume_ratio=1.0, regime_label="RANGE_BOUND")
    assert result.final_score == pytest.approx(-0.05, abs=0.01)


def test_high_volume_bonus():
    """Volume ratio >= 1.5 gets +0.03 (supplementary — tech score already boosted)."""
    # RSI 65 in non-bullish regime → no RSI amplifier
    result = _score(rsi=65.0, volume_ratio=2.0, regime_label="RANGE_BOUND")
    assert result.final_score == pytest.approx(0.03, abs=0.01)


def test_extreme_volume_bonus():
    """Volume ratio >= 3.0 gets +0.05 (supplementary — tech score already boosted)."""
    result = _score(rsi=65.0, volume_ratio=4.0, regime_label="RANGE_BOUND")
    assert result.final_score == pytest.approx(0.05, abs=0.01)


def test_positive_returns_bonus():
    """Positive week and month returns each add +0.03."""
    result = _score(
        rsi=65.0,
        volume_ratio=1.0,
        week_return=5.0,
        month_return=10.0,
        regime_label="RANGE_BOUND",
    )
    assert result.final_score == pytest.approx(0.06, abs=0.01)


def test_negative_returns_no_bonus():
    """Negative returns give no bonus (and no penalty)."""
    result = _score(
        rsi=65.0,
        volume_ratio=1.0,
        week_return=-5.0,
        month_return=-10.0,
        regime_label="RANGE_BOUND",
    )
    assert result.final_score == pytest.approx(0.0, abs=0.01)


def test_gap_up_small_bonus():
    """Gap 2-5% gets +0.08."""
    result = _score(rsi=65.0, volume_ratio=1.0, gap_pct=3.0, regime_label="RANGE_BOUND")
    assert result.final_score == pytest.approx(0.08, abs=0.01)


def test_gap_up_large_bonus():
    """Gap > 5% gets +0.12 (supersedes the +0.08 tier)."""
    result = _score(rsi=65.0, volume_ratio=1.0, gap_pct=7.0, regime_label="RANGE_BOUND")
    assert result.final_score == pytest.approx(0.12, abs=0.01)


def test_all_amplifiers_stack():
    """All amplifiers stack additively.

    Expected amplifier total:
      RSI 50 in TRENDING_UP  → +0.05
      volume_ratio 2.0        → +0.03 (reduced — tech already boosts)
      week_return > 0         → +0.03
      month_return > 0        → +0.03
      gap_pct 3.0 (2-5%)      → +0.08
                                ------
                                +0.22
    """
    result = _score(
        rsi=50.0,
        volume_ratio=2.0,
        week_return=5.0,
        month_return=10.0,
        gap_pct=3.0,
        regime_label="TRENDING_UP",
    )
    assert result.final_score == pytest.approx(0.22, abs=0.02)


def test_amplifiers_clamped_to_1():
    """Score with amplifiers is still clamped to [-1, +1]."""
    # tech_score=0.9 already near max; all amplifiers on top
    result = _score(
        tech_score=0.9,
        rsi=50.0,
        volume_ratio=4.0,
        week_return=10.0,
        month_return=20.0,
        gap_pct=8.0,
        regime_label="TRENDING_UP",
    )
    assert result.final_score <= 1.0
