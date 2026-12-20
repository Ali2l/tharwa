# tests/test_signals.py
import pytest
from datetime import datetime, timezone

from mrmrktkt.analysis.scorer import AnalysisResult
from mrmrktkt.analysis.regime import MarketRegime, RegimeLabel
from mrmrktkt.strategy.signals import (
    Action,
    Instrument,
    SignalStrength,
    TradeSignal,
    signal_from_score,
)


def _make_result(score: float, symbol: str = "AAPL") -> AnalysisResult:
    """Helper to create an AnalysisResult with a given final score."""
    return AnalysisResult(
        symbol=symbol,
        final_score=score,
        technical_score=score,
        fundamental_score=0.0,
        sentiment_score=0.0,
        ml_score=0.0,
        regime=MarketRegime(label=RegimeLabel.TRENDING_UP, score=0.5),
    )


def test_action_enum_values():
    assert Action.BUY == "buy"
    assert Action.SELL == "sell"
    # Ensure no short selling action exists
    assert not hasattr(Action, "SHORT")


def test_instrument_enum_values():
    assert Instrument.STOCK == "stock"
    assert Instrument.CALL == "call"
    assert Instrument.PUT == "put"
    assert Instrument.SPREAD == "spread"
    assert Instrument.IRON_CONDOR == "iron_condor"
    assert Instrument.STRADDLE == "straddle"
    assert Instrument.STRANGLE == "strangle"
    assert Instrument.COVERED_CALL == "covered_call"
    assert Instrument.CASH_SECURED_PUT == "cash_secured_put"


def test_signal_strength_enum_values():
    assert SignalStrength.STRONG_BUY == "strong_buy"
    assert SignalStrength.BUY == "buy"
    assert SignalStrength.HOLD == "hold"
    assert SignalStrength.SELL == "sell"
    assert SignalStrength.STRONG_SELL == "strong_sell"


def test_trade_signal_dataclass():
    signal = TradeSignal(
        symbol="AAPL",
        action=Action.BUY,
        instrument=Instrument.STOCK,
        conviction=0.75,
        entry_price=195.0,
        stop_loss=191.0,
        take_profit=203.0,
        position_size=25,
        reason="Strong momentum + positive sentiment",
        triggered_by=["technical", "sentiment"],
    )
    assert signal.symbol == "AAPL"
    assert signal.action == Action.BUY
    assert signal.instrument == Instrument.STOCK
    assert signal.conviction == 0.75
    assert signal.entry_price == 195.0
    assert signal.stop_loss == 191.0
    assert signal.take_profit == 203.0
    assert signal.position_size == 25
    assert len(signal.triggered_by) == 2


def test_signal_from_score_strong_buy():
    result = _make_result(0.85)
    strength = signal_from_score(result)
    assert strength == SignalStrength.STRONG_BUY


def test_signal_from_score_buy():
    result = _make_result(0.25)
    strength = signal_from_score(result)
    assert strength == SignalStrength.BUY


def test_signal_from_score_hold():
    result = _make_result(0.10)
    strength = signal_from_score(result)
    assert strength == SignalStrength.HOLD


def test_signal_from_score_sell():
    result = _make_result(-0.25)
    strength = signal_from_score(result)
    assert strength == SignalStrength.SELL


def test_signal_from_score_strong_sell():
    result = _make_result(-0.80)
    strength = signal_from_score(result)
    assert strength == SignalStrength.STRONG_SELL


def test_signal_from_score_boundary_strong_buy():
    """Score exactly at +0.35 threshold -> STRONG_BUY."""
    result = _make_result(0.35)
    strength = signal_from_score(result)
    assert strength == SignalStrength.STRONG_BUY


def test_signal_from_score_boundary_buy():
    """Score exactly at +0.12 threshold -> BUY."""
    result = _make_result(0.12)
    strength = signal_from_score(result)
    assert strength == SignalStrength.BUY


def test_signal_from_score_boundary_sell():
    """Score exactly at -0.12 threshold -> SELL."""
    result = _make_result(-0.12)
    strength = signal_from_score(result)
    assert strength == SignalStrength.SELL


def test_signal_from_score_boundary_strong_sell():
    """Score exactly at -0.35 threshold -> STRONG_SELL."""
    result = _make_result(-0.35)
    strength = signal_from_score(result)
    assert strength == SignalStrength.STRONG_SELL


def test_signal_from_score_hold_positive_below_buy():
    """Score +0.11 -> HOLD (just below buy threshold of 0.12)."""
    result = _make_result(0.11)
    strength = signal_from_score(result)
    assert strength == SignalStrength.HOLD


def test_signal_from_score_hold_negative_above_sell():
    """Score -0.11 -> HOLD (just above sell threshold of -0.12)."""
    result = _make_result(-0.11)
    strength = signal_from_score(result)
    assert strength == SignalStrength.HOLD
