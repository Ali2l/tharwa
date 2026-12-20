"""Automatic trading style selection based on market conditions.

Selects day/swing/position style per-stock using:
- Market regime (VIX level, trend strength)
- Stock volatility (ATR relative to price)
- Earnings proximity
- Technical trend clarity
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from mrmrktkt.core.config import TradingStyle, TimeframeConfig
from mrmrktkt.analysis.regime import MarketRegime, RegimeLabel

logger = logging.getLogger(__name__)


@dataclass
class StyleDecision:
    """Result of automatic style selection."""
    style: TradingStyle
    reason: str
    config: TimeframeConfig


def select_style(
    regime: MarketRegime,
    atr: float | None = None,
    current_price: float = 0.0,
    days_to_earnings: int | None = None,
    adx: float | None = None,
) -> StyleDecision:
    """Select optimal trading style for current conditions.

    Decision matrix:
    - DAY: High volatility (VIX>25 or ATR/price>3%), earnings within 5 days,
           or crisis regime
    - POSITION: Low volatility (VIX<15), range-bound regime with low ADX,
                or very stable stock (ATR/price<1%)
    - SWING: Everything else (default, balanced approach)
    """
    reasons: list[str] = []
    day_score = 0
    position_score = 0

    # -- VIX / Regime Assessment --
    vix = regime.vix_level or 15.0

    if vix > 30:
        day_score += 3
        reasons.append(f"VIX={vix:.0f} (crisis)")
    elif vix > 25:
        day_score += 2
        reasons.append(f"VIX={vix:.0f} (elevated)")
    elif vix < 15:
        position_score += 2
        reasons.append(f"VIX={vix:.0f} (calm)")

    # Regime label
    if regime.label == RegimeLabel.HIGH_VOL_CRISIS:
        day_score += 2
        reasons.append("crisis regime")
    elif regime.label == RegimeLabel.RANGE_BOUND:
        position_score += 1
        reasons.append("range-bound")
    elif regime.label in (RegimeLabel.TRENDING_UP, RegimeLabel.TRENDING_DOWN):
        # Strong trends favor swing
        pass  # swing is default

    # -- Stock-Specific Volatility --
    if atr is not None and current_price > 0:
        atr_pct = atr / current_price * 100
        if atr_pct > 3.0:
            day_score += 2
            reasons.append(f"ATR={atr_pct:.1f}% (volatile)")
        elif atr_pct > 2.0:
            day_score += 1
            reasons.append(f"ATR={atr_pct:.1f}%")
        elif atr_pct < 1.0:
            position_score += 2
            reasons.append(f"ATR={atr_pct:.1f}% (stable)")
        elif atr_pct < 1.5:
            position_score += 1

    # -- Earnings Proximity --
    if days_to_earnings is not None and days_to_earnings <= 5:
        day_score += 2
        reasons.append(f"earnings in {days_to_earnings}d")

    # -- Trend Clarity (ADX) --
    if adx is not None:
        if adx > 30:
            # Strong trend -- swing is ideal
            reasons.append(f"ADX={adx:.0f} (strong trend)")
        elif adx < 15:
            position_score += 1
            reasons.append(f"ADX={adx:.0f} (no trend)")

    # -- Decision --
    if day_score >= 3:
        style = TradingStyle.DAY
        reason = f"DAY: {', '.join(reasons)}"
    elif position_score >= 3:
        style = TradingStyle.POSITION
        reason = f"POSITION: {', '.join(reasons)}"
    else:
        style = TradingStyle.SWING
        reason = f"SWING: {', '.join(reasons) or 'default balanced'}"

    config = TimeframeConfig.for_style(style)

    logger.debug("%s style selected: %s", style.value, reason)

    return StyleDecision(style=style, reason=reason, config=config)
