import pytest

from mrmrktkt.strategy.signals import SignalStrength, Instrument
from mrmrktkt.strategy.options import (
    select_strategy,
    OptionsStrategyResult,
)


def test_strong_buy_low_iv_high_confidence():
    """Strong Buy + low IV + high confidence -> buy calls or debit spread."""
    result = select_strategy(
        strength=SignalStrength.STRONG_BUY,
        iv_rank=20.0,
        confidence=0.8,
    )
    assert result.instrument in (Instrument.CALL, Instrument.SPREAD)
    assert result.strategy_name is not None


def test_strong_buy_high_iv_high_confidence():
    """Strong Buy + high IV + high confidence -> bull call spread."""
    result = select_strategy(
        strength=SignalStrength.STRONG_BUY,
        iv_rank=60.0,
        confidence=0.8,

    )
    assert result.instrument == Instrument.SPREAD
    assert "bull" in result.strategy_name.lower() or "spread" in result.strategy_name.lower()


def test_buy_low_iv_medium_confidence():
    """Buy + low IV + medium confidence -> stock or calls."""
    result = select_strategy(
        strength=SignalStrength.BUY,
        iv_rank=20.0,
        confidence=0.5,

    )
    assert result.instrument in (Instrument.STOCK, Instrument.CALL)


def test_buy_high_iv_medium_confidence():
    """Buy + high IV + medium confidence -> cash-secured put."""
    result = select_strategy(
        strength=SignalStrength.BUY,
        iv_rank=60.0,
        confidence=0.5,

    )
    assert result.instrument == Instrument.CASH_SECURED_PUT


def test_hold_high_iv_low_confidence():
    """Neutral/Hold + high IV + low confidence -> iron condor."""
    result = select_strategy(
        strength=SignalStrength.HOLD,
        iv_rank=60.0,
        confidence=0.3,

    )
    assert result.instrument == Instrument.IRON_CONDOR


def test_sell_low_iv_high_confidence():
    """Sell + low IV + high confidence -> buy puts or bear put spread."""
    result = select_strategy(
        strength=SignalStrength.SELL,
        iv_rank=20.0,
        confidence=0.8,

    )
    assert result.instrument in (Instrument.PUT, Instrument.SPREAD)


def test_sell_high_iv_high_confidence():
    """Sell + high IV + high confidence -> bear put spread."""
    result = select_strategy(
        strength=SignalStrength.SELL,
        iv_rank=60.0,
        confidence=0.8,

    )
    assert result.instrument == Instrument.SPREAD


def test_hold_low_iv_returns_none():
    """Hold + low IV -> no options strategy (stay in stock or do nothing)."""
    result = select_strategy(
        strength=SignalStrength.HOLD,
        iv_rank=20.0,
        confidence=0.3,

    )
    assert result is None


def test_earnings_proximity_blocks_options():
    """No new options within 3 days of earnings."""
    result = select_strategy(
        strength=SignalStrength.STRONG_BUY,
        iv_rank=20.0,
        confidence=0.8,

        days_to_earnings=2,
    )
    assert result is None


def test_earnings_proximity_allows_far_earnings():
    """Earnings more than 3 days away -> options allowed."""
    result = select_strategy(
        strength=SignalStrength.STRONG_BUY,
        iv_rank=20.0,
        confidence=0.8,

        days_to_earnings=10,
    )
    assert result is not None


def test_earnings_proximity_no_data_allows():
    """No earnings data (None) -> options allowed."""
    result = select_strategy(
        strength=SignalStrength.STRONG_BUY,
        iv_rank=20.0,
        confidence=0.8,

        days_to_earnings=None,
    )
    assert result is not None
