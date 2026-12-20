"""Options strategy selection based on signal, IV rank, confidence, and regime.

Implements the IV-aware strategy mapping table from spec Section 6.
Earnings proximity check blocks new options within 3 days of earnings.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from mrmrktkt.strategy.signals import SignalStrength, Instrument

logger = logging.getLogger(__name__)

# IV Rank thresholds
_IV_HIGH = 50.0
_IV_LOW = 30.0

# Confidence thresholds
_CONFIDENCE_HIGH = 0.6

# Earnings proximity: no new options within this many days
_EARNINGS_BLACKOUT_DAYS = 3


@dataclass
class OptionsStrategyResult:
    """Selected options strategy with rationale."""

    instrument: Instrument
    strategy_name: str
    rationale: str


def select_strategy(
    strength: SignalStrength,
    iv_rank: float,
    confidence: float,
    days_to_earnings: int | None = None,
    has_position: bool = False,
) -> OptionsStrategyResult | None:
    """Select the optimal options strategy based on market conditions.

    Returns None if no options strategy is appropriate (e.g., HOLD with
    low IV, or within earnings blackout period).

    Args:
        strength: Signal strength from score thresholds.
        iv_rank: IV Rank (0-100). > 50 = high IV, < 30 = low IV.
        confidence: Model confidence (0.0-1.0).
        days_to_earnings: Days until next earnings. None = unknown/far.
        has_position: True if the account already holds a stock position.
            Enables covered_call and protective_put strategies.
    """
    # Earnings proximity check: no new options within 3 days of earnings
    if days_to_earnings is not None and days_to_earnings <= _EARNINGS_BLACKOUT_DAYS:
        logger.info(
            "Earnings in %d days -- blocking new options positions",
            days_to_earnings,
        )
        return None

    iv_high = iv_rank >= _IV_HIGH
    high_confidence = confidence >= _CONFIDENCE_HIGH

    # Conservative strategies (require existing stock position)
    if has_position:
        if strength in (SignalStrength.HOLD, SignalStrength.BUY) and iv_high:
            return OptionsStrategyResult(
                instrument=Instrument.COVERED_CALL,
                strategy_name="covered_call",
                rationale="Existing position + bullish/neutral + high IV: sell covered call for premium",
            )
        if strength in (SignalStrength.SELL, SignalStrength.STRONG_SELL):
            return OptionsStrategyResult(
                instrument=Instrument.PUT,
                strategy_name="protective_put",
                rationale="Existing position + bearish signal: buy protective put for downside protection",
            )

    # Strong Buy signals
    if strength == SignalStrength.STRONG_BUY:
        if iv_high and high_confidence:
            return OptionsStrategyResult(
                instrument=Instrument.SPREAD,
                strategy_name="bull_call_spread",
                rationale="Strong buy + high IV: cap cost with bull call spread",
            )
        if not iv_high and high_confidence:
            return OptionsStrategyResult(
                instrument=Instrument.CALL,
                strategy_name="buy_calls",
                rationale="Strong buy + low IV + high confidence: buy ATM/ITM calls",
            )
        # Strong buy but low confidence -- still go directional but smaller
        if iv_high:
            return OptionsStrategyResult(
                instrument=Instrument.SPREAD,
                strategy_name="bull_call_spread",
                rationale="Strong buy + high IV: bull call spread",
            )
        return OptionsStrategyResult(
            instrument=Instrument.CALL,
            strategy_name="buy_calls",
            rationale="Strong buy + low IV: buy calls",
        )

    # Buy signals
    if strength == SignalStrength.BUY:
        if iv_high:
            return OptionsStrategyResult(
                instrument=Instrument.CASH_SECURED_PUT,
                strategy_name="cash_secured_put",
                rationale="Buy + high IV: sell CSP to collect premium",
            )
        if high_confidence:
            return OptionsStrategyResult(
                instrument=Instrument.CALL,
                strategy_name="buy_calls",
                rationale="Buy + low IV + high confidence: buy calls",
            )
        # Buy + low IV + low confidence -> prefer stock
        return OptionsStrategyResult(
            instrument=Instrument.STOCK,
            strategy_name="buy_stock",
            rationale="Buy + low IV + moderate confidence: buy stock",
        )

    # Hold / Neutral signals
    if strength == SignalStrength.HOLD:
        if iv_high:
            return OptionsStrategyResult(
                instrument=Instrument.IRON_CONDOR,
                strategy_name="iron_condor",
                rationale="Neutral + high IV: harvest IV premium with iron condor",
            )
        # Hold + low IV -> no options strategy
        return None

    # Sell signals
    if strength == SignalStrength.SELL:
        if iv_high:
            return OptionsStrategyResult(
                instrument=Instrument.SPREAD,
                strategy_name="bear_put_spread",
                rationale="Sell + high IV: bear put spread",
            )
        if high_confidence:
            return OptionsStrategyResult(
                instrument=Instrument.PUT,
                strategy_name="buy_puts",
                rationale="Sell + low IV + high confidence: buy puts",
            )
        return OptionsStrategyResult(
            instrument=Instrument.SPREAD,
            strategy_name="bear_put_spread",
            rationale="Sell + low IV: bear put spread to define risk",
        )

    # Strong Sell signals
    if strength == SignalStrength.STRONG_SELL:
        if iv_high:
            return OptionsStrategyResult(
                instrument=Instrument.SPREAD,
                strategy_name="bear_put_spread",
                rationale="Strong sell + high IV: bear put spread",
            )
        return OptionsStrategyResult(
            instrument=Instrument.PUT,
            strategy_name="buy_puts",
            rationale="Strong sell + low IV: buy puts",
        )
