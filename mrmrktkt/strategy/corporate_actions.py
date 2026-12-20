"""Dividend and corporate action handling.

Handles:
- Ex-dividend stop loss adjustment (SL down by dividend amount)
- Stock split / reverse split position adjustment
- Options assignment detection (CSP, covered call, spread leg)

From spec Section 15.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

from mrmrktkt.strategy.signals import Instrument

logger = logging.getLogger(__name__)


class AssignmentType(StrEnum):
    """Type of options assignment event."""

    NONE = "none"
    CSP_ASSIGNED = "csp_assigned"
    COVERED_CALL_ASSIGNED = "covered_call_assigned"
    SPREAD_LEG_ASSIGNED = "spread_leg_assigned"


@dataclass
class SplitAdjustment:
    """Result of adjusting a position for a stock split."""

    new_quantity: float
    new_avg_cost: float
    new_stop_loss: float | None
    new_take_profit: float | None


@dataclass
class AssignmentDetection:
    """Result of detecting an options assignment."""

    assignment_type: AssignmentType
    resulting_shares: int = 0
    resulting_action: str = ""  # "buy" or "sell"
    requires_immediate_action: bool = False
    message: str = ""


def adjust_stop_loss_for_dividend(
    current_stop_loss: float,
    dividend_amount: float,
) -> float:
    """Adjust stop loss down by the dividend amount on ex-div day.

    This prevents the ex-dividend price drop from triggering an
    erroneous stop loss.
    """
    if dividend_amount <= 0:
        return current_stop_loss

    new_sl = round(current_stop_loss - dividend_amount, 2)
    logger.info(
        "Adjusted SL for ex-dividend: %.2f -> %.2f (div=%.2f)",
        current_stop_loss, new_sl, dividend_amount,
    )
    return new_sl


def adjust_position_for_split(
    quantity: int,
    avg_cost: float,
    stop_loss: float | None,
    take_profit: float | None,
    split_ratio: float,
) -> SplitAdjustment:
    """Adjust position for a stock split or reverse split.

    Args:
        quantity: Current share count.
        avg_cost: Current average cost per share.
        stop_loss: Current stop loss price (or None).
        take_profit: Current take profit price (or None).
        split_ratio: Split ratio. 2.0 = 2-for-1 split, 0.1 = 1-for-10 reverse.

    Returns:
        SplitAdjustment with new values.
    """
    new_quantity = quantity * split_ratio
    new_avg_cost = round(avg_cost / split_ratio, 4)
    new_sl = round(stop_loss / split_ratio, 4) if stop_loss is not None else None
    new_tp = round(take_profit / split_ratio, 4) if take_profit is not None else None

    logger.info(
        "Split adjustment (ratio=%.2f): qty %d->%d, cost %.2f->%.2f",
        split_ratio, quantity, new_quantity, avg_cost, new_avg_cost,
    )

    return SplitAdjustment(
        new_quantity=new_quantity,
        new_avg_cost=new_avg_cost,
        new_stop_loss=new_sl,
        new_take_profit=new_tp,
    )


def detect_assignment(
    instrument: Instrument,
    option_action: str,
    strike_price: float,
    quantity: int,
) -> AssignmentDetection:
    """Detect and classify an options assignment event.

    Args:
        instrument: The option instrument type.
        option_action: "buy" or "sell" (the original option action).
        strike_price: Strike price of the option.
        quantity: Number of contracts.

    Returns:
        AssignmentDetection with type and recommended action.
    """
    shares = quantity * 100  # each contract = 100 shares

    if instrument == Instrument.CASH_SECURED_PUT:
        return AssignmentDetection(
            assignment_type=AssignmentType.CSP_ASSIGNED,
            resulting_shares=shares,
            resulting_action="buy",
            requires_immediate_action=False,
            message=(
                f"CSP assigned: acquiring {shares} shares at"
                f" ${strike_price:.2f}. Set SL/TP and run halal check."
            ),
        )

    if instrument == Instrument.COVERED_CALL:
        return AssignmentDetection(
            assignment_type=AssignmentType.COVERED_CALL_ASSIGNED,
            resulting_shares=shares,
            resulting_action="sell",
            requires_immediate_action=False,
            message=(
                f"Covered call assigned: {shares} shares called away"
                f" at ${strike_price:.2f}. Log P&L including premium."
            ),
        )

    if instrument == Instrument.SPREAD:
        return AssignmentDetection(
            assignment_type=AssignmentType.SPREAD_LEG_ASSIGNED,
            resulting_shares=shares,
            resulting_action="review",
            requires_immediate_action=True,
            message=(
                f"Spread leg assigned: {shares} shares affected."
                f" Evaluate whether to exercise other leg or close."
            ),
        )

    # Stock or other instruments -> no assignment
    return AssignmentDetection(
        assignment_type=AssignmentType.NONE,
        message="No assignment applicable for this instrument type.",
    )


__all__ = [
    "AssignmentType",
    "SplitAdjustment",
    "AssignmentDetection",
    "adjust_stop_loss_for_dividend",
    "adjust_position_for_split",
    "detect_assignment",
]
