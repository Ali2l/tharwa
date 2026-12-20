# tests/test_risk.py
import pytest

from mrmrktkt.core.config import RiskConfig
from mrmrktkt.strategy.risk import (
    RiskCheck,
    PositionSizer,
    calculate_stop_loss,
    calculate_take_profit,
    check_portfolio_risk,
    PortfolioState,
)


def test_risk_check_dataclass_pass():
    check = RiskCheck(passed=True, reason="")
    assert check.passed is True


def test_risk_check_dataclass_fail():
    check = RiskCheck(passed=False, reason="Max positions exceeded")
    assert check.passed is False
    assert "Max positions" in check.reason


# ---------------------------------------------------------------------------
# PositionSizer — percentage-based sizing
# ---------------------------------------------------------------------------

def test_position_sizing_basic():
    """1% of $50,000 = $500 risk. ATR $2.50, mult 2x -> SL dist $5 -> 100 shares.
    Max position cap: 15% of $50k = $7,500 / $100 = 75 shares cap applies if
    price is high enough; here price=$4.90 so cap = 7500/4.90 = 1530 (not binding).
    """
    sizer = PositionSizer(risk_pct=1.0)
    # 1% of 50_000 = 500; 500 / (2.50 * 2.0) = 100
    size = sizer.calculate(atr=2.50, current_price=50.0, portfolio_equity=50_000.0, multiplier=2.0)
    assert size == 100  # 500 / 5.0 = 100; cap = 7500/50 = 150, not binding


def test_position_sizing_volatile_stock():
    """Volatile stock (high ATR) -> fewer shares."""
    sizer = PositionSizer(risk_pct=1.0)
    # 1% of 50_000 = 500; 500 / (10.0 * 2.0) = 25
    size = sizer.calculate(atr=10.0, current_price=50.0, portfolio_equity=50_000.0, multiplier=2.0)
    assert size == 25


def test_position_sizing_stable_stock():
    """Stable stock (low ATR) -> more shares, but capped by max_position_pct."""
    sizer = PositionSizer(risk_pct=1.0, max_position_pct=15.0)
    # 1% of 50_000 = 500; 500 / (0.50 * 2.0) = 500 shares
    # cap: 15% of 50_000 = 7_500 / $15 price = 500 shares — cap exactly matches
    size = sizer.calculate(atr=0.50, current_price=15.0, portfolio_equity=50_000.0, multiplier=2.0)
    assert size == 500


def test_position_sizing_minimum_one():
    """Even with huge ATR, minimum position size is 1."""
    sizer = PositionSizer(risk_pct=1.0)
    size = sizer.calculate(atr=1000.0, current_price=50.0, portfolio_equity=50_000.0, multiplier=2.0)
    assert size == 1


def test_position_sizing_zero_atr_returns_zero():
    """ATR of zero -> position size 0 (cannot trade)."""
    sizer = PositionSizer(risk_pct=1.0)
    size = sizer.calculate(atr=0.0, current_price=50.0, portfolio_equity=50_000.0, multiplier=2.0)
    assert size == 0


def test_position_sizing_zero_portfolio_returns_zero():
    """Zero portfolio equity -> position size 0."""
    sizer = PositionSizer(risk_pct=1.0)
    size = sizer.calculate(atr=2.50, current_price=50.0, portfolio_equity=0.0, multiplier=2.0)
    assert size == 0


def test_position_sizing_zero_price_returns_zero():
    """Zero current price -> position size 0."""
    sizer = PositionSizer(risk_pct=1.0)
    size = sizer.calculate(atr=2.50, current_price=0.0, portfolio_equity=50_000.0, multiplier=2.0)
    assert size == 0


def test_position_sizing_options_contracts():
    """For options, size is in contracts (risk / (ATR * mult * 100))."""
    sizer = PositionSizer(risk_pct=1.0)
    # 1% of 50_000 = 500; 500 / (2.50 * 2.0 * 100) = 1
    size = sizer.calculate(
        atr=2.50, current_price=50.0, portfolio_equity=50_000.0,
        multiplier=2.0, is_options=True,
    )
    assert size == 1


# ---------------------------------------------------------------------------
# New tests for percentage-based behavior
# ---------------------------------------------------------------------------

def test_position_size_scales_with_portfolio():
    """A $100K portfolio should produce twice the shares of a $50K portfolio."""
    sizer = PositionSizer(risk_pct=1.0, max_position_pct=100.0)  # disable cap
    small = sizer.calculate(atr=2.50, current_price=10.0, portfolio_equity=50_000.0, multiplier=2.0)
    large = sizer.calculate(atr=2.50, current_price=10.0, portfolio_equity=100_000.0, multiplier=2.0)
    assert large == small * 2  # 100k gives double the risk dollars -> double shares


def test_max_position_cap():
    """Position value must never exceed max_position_pct of portfolio."""
    sizer = PositionSizer(risk_pct=1.0, max_position_pct=10.0)
    price = 50.0
    equity = 100_000.0
    size = sizer.calculate(atr=0.10, current_price=price, portfolio_equity=equity, multiplier=2.0)
    # Without cap: 1% of 100k = 1000; 1000 / (0.10 * 2) = 5000 shares (way too large)
    # Cap: 10% of 100k = 10_000; 10_000 / 50 = 200 shares
    assert size <= 200
    assert size * price <= equity * 0.10 + price  # at most max_position_pct (allow rounding by 1 share)


def test_small_portfolio_conservative():
    """On a small $5K account, 1% risk ($50) should still yield a valid position."""
    sizer = PositionSizer(risk_pct=1.0, max_position_pct=15.0)
    # $50 risk / (2.0 ATR * 2.0 mult) = 12 shares; cap 15% of 5k = 750/25 = 30
    size = sizer.calculate(atr=2.0, current_price=25.0, portfolio_equity=5_000.0, multiplier=2.0)
    assert size >= 1
    risk_dollars = 5_000.0 * 0.01  # $50
    max_shares_from_risk = risk_dollars / (2.0 * 2.0)  # 12.5
    assert size <= max_shares_from_risk  # not exceeding what risk calculation says (before cap)


def test_large_portfolio_appropriate():
    """On a $1M account, 1% risk ($10,000) should yield a meaningful position."""
    sizer = PositionSizer(risk_pct=1.0, max_position_pct=15.0)
    # $10,000 risk / (2.0 ATR * 2.0 mult) = 2500 shares; cap 15% of 1M = 150k / 50 = 3000
    size = sizer.calculate(atr=2.0, current_price=50.0, portfolio_equity=1_000_000.0, multiplier=2.0)
    assert size == 2500  # risk-based result is binding (under 3000 cap)
    assert size * 50.0 <= 1_000_000.0 * 0.15  # within position cap


# ---------------------------------------------------------------------------
# Stop loss / Take profit — unchanged
# ---------------------------------------------------------------------------

def test_stop_loss_buy():
    """Stop loss for a buy: entry - (ATR * multiplier)."""
    sl = calculate_stop_loss(
        entry_price=100.0, atr=2.50, multiplier=2.0, is_buy=True
    )
    assert sl == 95.0  # 100 - (2.50 * 2.0)


def test_stop_loss_sell():
    """Stop loss for a sell (closing long): entry + (ATR * multiplier)."""
    sl = calculate_stop_loss(
        entry_price=100.0, atr=2.50, multiplier=2.0, is_buy=False
    )
    assert sl == 105.0  # 100 + (2.50 * 2.0)


def test_take_profit_buy():
    """Take profit for a buy: entry + (ATR * multiplier * reward_ratio)."""
    tp = calculate_take_profit(
        entry_price=100.0, atr=2.50, multiplier=2.0,
        reward_ratio=2.0, is_buy=True,
    )
    assert tp == 110.0  # 100 + (2.50 * 2.0 * 2.0)


def test_take_profit_sell():
    """Take profit for a sell (closing long): entry - (ATR * mult * ratio)."""
    tp = calculate_take_profit(
        entry_price=100.0, atr=2.50, multiplier=2.0,
        reward_ratio=2.0, is_buy=False,
    )
    assert tp == 90.0  # 100 - (2.50 * 2.0 * 2.0)


# ---------------------------------------------------------------------------
# Portfolio risk checks — unchanged
# ---------------------------------------------------------------------------

def test_portfolio_check_passes():
    """All checks pass: positions under limit, no sector issues."""
    config = RiskConfig()
    state = PortfolioState(
        open_positions=5,
        total_capital=100_000.0,
        deployed_capital=50_000.0,
        options_capital=5_000.0,
        sector_exposures={"Technology": 15.0},
        daily_pnl_pct=-1.0,
    )
    checks = check_portfolio_risk(
        config=config,
        state=state,
        new_trade_sector="Technology",
        new_trade_capital=5_000.0,
        new_is_options=False,
    )
    assert all(c.passed for c in checks), [c.reason for c in checks if not c.passed]


def test_portfolio_check_max_positions():
    """Fail if at max positions."""
    config = RiskConfig(max_positions=10)
    state = PortfolioState(
        open_positions=10,
        total_capital=100_000.0,
        deployed_capital=50_000.0,
        options_capital=5_000.0,
        sector_exposures={},
        daily_pnl_pct=0.0,
    )
    checks = check_portfolio_risk(
        config=config,
        state=state,
        new_trade_sector="Technology",
        new_trade_capital=5_000.0,
        new_is_options=False,
    )
    failed = [c for c in checks if not c.passed]
    assert any("position" in c.reason.lower() for c in failed)


def test_portfolio_check_sector_concentration():
    """Fail if sector would exceed 30%."""
    config = RiskConfig(max_sector_pct=30)
    state = PortfolioState(
        open_positions=3,
        total_capital=100_000.0,
        deployed_capital=40_000.0,
        options_capital=0.0,
        sector_exposures={"Technology": 28.0},
        daily_pnl_pct=0.0,
    )
    checks = check_portfolio_risk(
        config=config,
        state=state,
        new_trade_sector="Technology",
        new_trade_capital=5_000.0,  # would push to 33%
        new_is_options=False,
    )
    failed = [c for c in checks if not c.passed]
    assert any("sector" in c.reason.lower() for c in failed)


def test_portfolio_check_daily_loss_pause():
    """Fail if daily loss exceeds threshold."""
    config = RiskConfig(daily_loss_pause_pct=3)
    state = PortfolioState(
        open_positions=3,
        total_capital=100_000.0,
        deployed_capital=50_000.0,
        options_capital=0.0,
        sector_exposures={},
        daily_pnl_pct=-3.5,  # exceeds 3%
    )
    checks = check_portfolio_risk(
        config=config,
        state=state,
        new_trade_sector="Technology",
        new_trade_capital=5_000.0,
        new_is_options=False,
    )
    failed = [c for c in checks if not c.passed]
    assert any("daily loss" in c.reason.lower() for c in failed)


async def test_daily_loss_uses_previous_close_equity(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from mrmrktkt.core.trading_engine import TradingEngine
    from mrmrktkt.execution.base import AccountInfo

    engine = TradingEngine(SimpleNamespace(data_dir=tmp_path))
    broker = SimpleNamespace(get_account=AsyncMock(return_value=AccountInfo(
        account_id="FAKE", buying_power=388.0, net_liquidation=97.0,
        cash_balance=97.0, unrealized_pnl=0.0, last_equity=100.0,
    )))
    state = await engine._build_portfolio_state(broker, [])
    checks = check_portfolio_risk(
        config=RiskConfig(daily_loss_pause_pct=3),
        state=state,
        new_trade_sector="Technology",
        new_trade_capital=1.0,
        new_is_options=False,
    )

    assert state.daily_pnl_pct == pytest.approx(-3.0)
    assert any(not check.passed and "Daily loss" in check.reason for check in checks)


def test_portfolio_check_options_allocation():
    """Fail if options allocation would exceed cap."""
    config = RiskConfig(max_options_pct=20)
    state = PortfolioState(
        open_positions=3,
        total_capital=100_000.0,
        deployed_capital=50_000.0,
        options_capital=18_000.0,  # 18% used
        sector_exposures={},
        daily_pnl_pct=0.0,
    )
    checks = check_portfolio_risk(
        config=config,
        state=state,
        new_trade_sector="Technology",
        new_trade_capital=5_000.0,  # would push to 23%
        new_is_options=True,
    )
    failed = [c for c in checks if not c.passed]
    assert any("options" in c.reason.lower() for c in failed)


def test_portfolio_check_max_capital():
    """Fail if deployed capital would exceed max_capital_pct."""
    config = RiskConfig(max_capital_pct=80)
    state = PortfolioState(
        open_positions=5,
        total_capital=100_000.0,
        deployed_capital=78_000.0,  # 78% used
        options_capital=0.0,
        sector_exposures={},
        daily_pnl_pct=0.0,
    )
    checks = check_portfolio_risk(
        config=config,
        state=state,
        new_trade_sector="Technology",
        new_trade_capital=5_000.0,  # would push to 83%
        new_is_options=False,
    )
    failed = [c for c in checks if not c.passed]
    assert any("capital" in c.reason.lower() for c in failed)
