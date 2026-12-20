"""Strategy module -- signal generation, risk management, options, execution."""
from mrmrktkt.strategy.signals import (
    Action,
    Instrument,
    SignalStrength,
    TradeSignal,
    signal_from_score,
)
from mrmrktkt.strategy.corporate_actions import (
    adjust_stop_loss_for_dividend,
    adjust_position_for_split,
    detect_assignment,
    SplitAdjustment,
    AssignmentType,
    AssignmentDetection,
)
from mrmrktkt.strategy.watchlist import WatchlistManager, WatchlistTier
from mrmrktkt.strategy.style_selector import select_style, StyleDecision

__all__ = [
    "Action",
    "Instrument",
    "SignalStrength",
    "TradeSignal",
    "signal_from_score",
    "adjust_stop_loss_for_dividend",
    "adjust_position_for_split",
    "detect_assignment",
    "SplitAdjustment",
    "AssignmentType",
    "AssignmentDetection",
    "WatchlistManager",
    "WatchlistTier",
    "select_style",
    "StyleDecision",
]
