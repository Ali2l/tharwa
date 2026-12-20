"""Risk management: position sizing, stop loss / take profit, portfolio checks.

ATR-based position sizing automatically sizes smaller for volatile stocks
and larger for stable ones. Portfolio-level safety checks enforce guardrails
from RiskConfig: max positions, sector concentration, daily loss pause,
weekly loss pause, max drawdown, options allocation cap, and max capital
deployed.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

from mrmrktkt.core.config import RiskConfig

logger = logging.getLogger(__name__)


@dataclass
class RiskCheck:
    """Result of a single risk check."""

    passed: bool
    reason: str = ""


@dataclass
class PortfolioState:
    """Current portfolio state for risk checks."""

    open_positions: int
    total_capital: float
    deployed_capital: float
    options_capital: float
    sector_exposures: dict[str, float]  # sector -> % of portfolio
    daily_pnl_pct: float  # today's P&L as % of portfolio (negative = loss)
    peak_equity: float = 0.0  # all-time high equity for drawdown calculation
    weekly_pnl_pct: float = 0.0  # this week's P&L as % of portfolio (negative = loss)


class PositionSizer:
    """ATR-based position sizing with percentage-of-portfolio risk.

    risk_amount = portfolio_equity * risk_pct / 100
    position_size = risk_amount / (ATR * multiplier)

    An optional max_position_pct cap prevents any single position from
    exceeding that percentage of total portfolio equity.
    """

    def __init__(self, risk_pct: float, max_position_pct: float = 15.0, max_position_value: float = 0.0) -> None:
        self._risk_pct = risk_pct
        self._max_position_pct = max_position_pct
        self._max_position_value = max_position_value

    def calculate(
        self,
        atr: float,
        current_price: float,
        portfolio_equity: float,
        multiplier: float = 2.0,
        is_options: bool = False,
        min_quantity: float = 1.0,
        is_crypto: bool = False,
    ) -> float:
        """Calculate position size (shares or contracts).

        Args:
            atr: Average True Range of the asset.
            current_price: Current price (for max position cap).
            portfolio_equity: Total portfolio value.
            multiplier: ATR multiplier for stop distance.
            is_options: True if sizing for options contracts.
            min_quantity: Minimum position size (default 1.0).
            is_crypto: True for crypto assets (allows fractional sizes).
                       When False the result is floored to an integer
                       because IBKR rejects fractional stock orders.

        Returns:
            Number of shares/contracts/units. 0 if ATR, price, or equity is zero.
        """
        if atr <= 0 or portfolio_equity <= 0 or current_price <= 0:
            return 0

        # Dollar risk derived from portfolio percentage
        risk_amount = portfolio_equity * self._risk_pct / 100.0

        stop_distance = atr * multiplier
        if is_options:
            stop_distance *= 100  # options contract multiplier

        raw_size = risk_amount / stop_distance

        # Apply max single-position value cap (percentage-based)
        max_position_value = portfolio_equity * self._max_position_pct / 100.0
        # Apply hard dollar cap if configured
        if self._max_position_value > 0:
            max_position_value = min(max_position_value, self._max_position_value)
        if is_options:
            # Options: position value = premium * 100 * contracts
            max_shares = max_position_value / (current_price * 100)
        else:
            max_shares = max_position_value / current_price
        size = min(raw_size, max_shares) if max_shares > 0 else raw_size

        # Floor to integer for non-crypto assets (IBKR rejects fractional stock orders)
        if not is_crypto:
            size = math.floor(size)

        # Enforce minimum quantity, but NOT if even 1 unit exceeds risk limits
        if size < min_quantity:
            single_unit_value = current_price * min_quantity
            if is_options:
                single_unit_value = current_price * min_quantity * 100
            if single_unit_value > max_position_value:
                logger.warning(
                    "Single unit $%.2f exceeds max position value $%.2f, skipping",
                    single_unit_value,
                    max_position_value,
                )
                return 0
            size = min_quantity

        return size


def _price_precision(price: float) -> int:
    """Return appropriate decimal places for rounding based on price magnitude.

    Sub-cent tokens (e.g. SHIB at $0.00001234) need more decimal places
    to avoid rounding SL/TP to $0.00.
    """
    if price >= 1.0:
        return 2
    if price >= 0.01:
        return 4
    if price >= 0.0001:
        return 6
    return 8


def calculate_stop_loss(
    entry_price: float,
    atr: float,
    multiplier: float = 2.0,
    is_buy: bool = True,
    volatility_factor: float = 1.0,
) -> float:
    """Calculate stop loss price using ATR.

    Buy: SL = entry - (ATR * multiplier * volatility_factor)
    Sell (closing long): SL = entry + (ATR * multiplier * volatility_factor)

    The ``volatility_factor`` scales the ATR distance:
      * 1.0 → normal (default, backward compatible)
      * >1.0 → wider stops (high predicted volatility / low conviction)
      * <1.0 → tighter stops (low predicted volatility / high conviction)

    Decimal precision adapts to the price magnitude so sub-cent
    crypto tokens are not rounded to zero.
    """
    decimals = _price_precision(entry_price)
    distance = atr * multiplier * volatility_factor
    # Minimum distance of 0.5% of entry price prevents SL = entry for
    # low-volatility assets (e.g. stablecoins with near-zero ATR).
    min_distance = entry_price * 0.005
    distance = max(distance, min_distance)
    if is_buy:
        return max(0.01, round(entry_price - distance, decimals))
    return round(entry_price + distance, decimals)


def calculate_take_profit(
    entry_price: float,
    atr: float,
    multiplier: float = 2.0,
    reward_ratio: float = 2.0,
    is_buy: bool = True,
    volatility_factor: float = 1.0,
) -> float:
    """Calculate take profit price using ATR and reward ratio.

    Buy: TP = entry + (ATR * multiplier * reward_ratio * volatility_factor)
    Sell (closing long): TP = entry - (ATR * multiplier * reward_ratio * volatility_factor)

    The ``volatility_factor`` scales the ATR distance (see
    :func:`calculate_stop_loss` for semantics).

    Decimal precision adapts to the price magnitude so sub-cent
    crypto tokens are not rounded to zero.
    """
    decimals = _price_precision(entry_price)
    distance = atr * multiplier * reward_ratio * volatility_factor
    # Minimum distance of 0.5% of entry price (scaled by reward_ratio)
    min_distance = entry_price * 0.005 * reward_ratio
    distance = max(distance, min_distance)
    if is_buy:
        return round(entry_price + distance, decimals)
    return max(0.01, round(entry_price - distance, decimals))


def check_portfolio_risk(
    config: RiskConfig,
    state: PortfolioState,
    new_trade_sector: str,
    new_trade_capital: float,
    new_is_options: bool,
) -> list[RiskCheck]:
    """Run all portfolio-level safety checks before opening a new trade.

    Returns a list of RiskCheck results. All must pass for the trade
    to proceed.
    """
    checks: list[RiskCheck] = []

    # 1. Max positions check
    if state.open_positions >= config.max_positions:
        checks.append(RiskCheck(
            passed=False,
            reason=(
                f"Max positions reached: {state.open_positions}"
                f"/{config.max_positions}"
            ),
        ))
    else:
        checks.append(RiskCheck(passed=True, reason="Positions within limit"))

    # 2. Max capital deployed check
    new_deployed_pct = (
        (state.deployed_capital + new_trade_capital)
        / state.total_capital * 100
    ) if state.total_capital > 0 else 100.0

    if new_deployed_pct > config.max_capital_pct:
        checks.append(RiskCheck(
            passed=False,
            reason=(
                f"Capital deployment would be {new_deployed_pct:.1f}%"
                f" > max {config.max_capital_pct}%"
            ),
        ))
    else:
        checks.append(RiskCheck(passed=True, reason="Capital within limit"))

    # 3. Sector concentration check
    current_sector_pct = state.sector_exposures.get(new_trade_sector, 0.0)
    new_sector_pct = current_sector_pct + (
        new_trade_capital / state.total_capital * 100
        if state.total_capital > 0 else 100.0
    )
    if new_sector_pct > config.max_sector_pct:
        checks.append(RiskCheck(
            passed=False,
            reason=(
                f"Sector '{new_trade_sector}' would be {new_sector_pct:.1f}%"
                f" > max {config.max_sector_pct}%"
            ),
        ))
    else:
        checks.append(RiskCheck(passed=True, reason="Sector within limit"))

    # 4. Daily loss pause check
    if abs(state.daily_pnl_pct) >= config.daily_loss_pause_pct and state.daily_pnl_pct < 0:
        checks.append(RiskCheck(
            passed=False,
            reason=(
                f"Daily loss {state.daily_pnl_pct:.1f}% exceeds"
                f" pause threshold {config.daily_loss_pause_pct}%"
            ),
        ))
    else:
        checks.append(RiskCheck(passed=True, reason="Daily P&L within limit"))

    # 5. Options allocation cap check
    if new_is_options:
        new_options_pct = (
            (state.options_capital + new_trade_capital)
            / state.total_capital * 100
        ) if state.total_capital > 0 else 100.0

        if new_options_pct > config.max_options_pct:
            checks.append(RiskCheck(
                passed=False,
                reason=(
                    f"Options allocation would be {new_options_pct:.1f}%"
                    f" > max {config.max_options_pct}%"
                ),
            ))
        else:
            checks.append(RiskCheck(
                passed=True, reason="Options allocation within limit"
            ))

    # 6. Max drawdown check (from peak equity)
    if state.peak_equity > 0 and state.total_capital < state.peak_equity:
        drawdown_pct = (
            (state.peak_equity - state.total_capital)
            / state.peak_equity * 100
        )
        if drawdown_pct >= config.max_drawdown_pct:
            checks.append(RiskCheck(
                passed=False,
                reason=(
                    f"Portfolio drawdown {drawdown_pct:.1f}% from peak"
                    f" exceeds max {config.max_drawdown_pct}%"
                ),
            ))
        else:
            checks.append(RiskCheck(
                passed=True, reason="Drawdown within limit"
            ))
    else:
        checks.append(RiskCheck(passed=True, reason="Drawdown within limit"))

    # 7. Weekly loss pause check
    if state.weekly_pnl_pct < 0 and abs(state.weekly_pnl_pct) >= config.weekly_loss_pause_pct:
        checks.append(RiskCheck(
            passed=False,
            reason=(
                f"Weekly loss {state.weekly_pnl_pct:.1f}% exceeds"
                f" pause threshold {config.weekly_loss_pause_pct}%"
            ),
        ))
    else:
        checks.append(RiskCheck(passed=True, reason="Weekly P&L within limit"))

    return checks
