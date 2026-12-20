"""Tests for the backtesting engine.

TDD: tests written first, implementation follows.
Covers: SlippageModel, CommissionModel, BacktestResult,
BacktestEngine with synthetic price data, max drawdown calculation,
and SnapshotBacktester with mocked DB snapshots.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from mrmrktkt.backtest.engine import (
    BacktestEngine,
    BacktestResult,
    CommissionModel,
    SlippageModel,
    SnapshotBacktester,
)
from mrmrktkt.data.base import MarketData


# --------------------------------------------------------------------------- #
# Synthetic price data helpers
# --------------------------------------------------------------------------- #


def _make_market_data(
    symbol: str = "AAPL",
    n_days: int = 60,
    start_price: float = 150.0,
    trend: float = 0.001,
) -> list[MarketData]:
    """Generate synthetic daily OHLCV bars with slight uptrend."""
    rng = np.random.default_rng(42)

    bars: list[MarketData] = []
    price = start_price
    base_time = datetime(2025, 1, 2, 14, 30, tzinfo=timezone.utc)

    for i in range(n_days):
        change_pct = rng.normal(trend, 0.02)
        open_price = price
        close_price = price * (1 + change_pct)
        high = max(open_price, close_price) * (1 + rng.uniform(0, 0.01))
        low = min(open_price, close_price) * (1 - rng.uniform(0, 0.01))
        volume = int(rng.integers(1_000_000, 10_000_000))

        bars.append(
            MarketData(
                symbol=symbol,
                open=round(open_price, 2),
                high=round(high, 2),
                low=round(low, 2),
                close=round(close_price, 2),
                volume=volume,
                timestamp=base_time + timedelta(days=i),
            )
        )
        price = close_price

    return bars


def _make_trending_up_data(
    symbol: str = "AAPL",
    n_days: int = 60,
    start_price: float = 100.0,
) -> list[MarketData]:
    """Generate data that trends strongly upward to guarantee buy signals."""
    bars: list[MarketData] = []
    base_time = datetime(2025, 1, 2, 14, 30, tzinfo=timezone.utc)

    for i in range(n_days):
        # Steady 0.5% daily increase ensures close > SMA(20) after warmup
        price = start_price * (1.005 ** i)
        open_price = price * 0.999
        close_price = price
        high = price * 1.002
        low = price * 0.998
        volume = 5_000_000

        bars.append(
            MarketData(
                symbol=symbol,
                open=round(open_price, 2),
                high=round(high, 2),
                low=round(low, 2),
                close=round(close_price, 2),
                volume=volume,
                timestamp=base_time + timedelta(days=i),
            )
        )

    return bars


# --------------------------------------------------------------------------- #
# SlippageModel tests
# --------------------------------------------------------------------------- #


class TestSlippageModel:
    def test_stock_slippage_buy(self):
        """Buy slippage should increase the price (worse fill for buyer)."""
        sm = SlippageModel(stock_pct=0.0002, option_pct=0.001)
        slipped = sm.apply(100.0, is_buy=True, is_option=False)
        assert slipped > 100.0
        assert slipped == pytest.approx(100.02, abs=0.01)

    def test_stock_slippage_sell(self):
        """Sell slippage should decrease the price (worse fill for seller)."""
        sm = SlippageModel(stock_pct=0.0002, option_pct=0.001)
        slipped = sm.apply(100.0, is_buy=False, is_option=False)
        assert slipped < 100.0

    def test_option_slippage_wider(self):
        """Option slippage should be proportionally larger than stock."""
        sm = SlippageModel(stock_pct=0.0002, option_pct=0.001)
        stock_slip = sm.apply(5.0, is_buy=True, is_option=False)
        option_slip = sm.apply(5.0, is_buy=True, is_option=True)
        stock_diff = stock_slip - 5.0
        option_diff = option_slip - 5.0
        assert option_diff > stock_diff

    def test_default_slippage_values(self):
        """Default slippage: 0.02% stocks, 0.1% options."""
        sm = SlippageModel()
        assert sm.stock_pct == pytest.approx(0.0002)
        assert sm.option_pct == pytest.approx(0.001)


# --------------------------------------------------------------------------- #
# CommissionModel tests
# --------------------------------------------------------------------------- #


class TestCommissionModel:
    def test_stock_commission_normal(self):
        """200 shares at $0.005/share = $1.00."""
        cm = CommissionModel(
            stock_per_share=0.005, stock_min=1.0, option_per_contract=0.65
        )
        commission = cm.calculate(quantity=200, is_option=False)
        assert commission == 1.0

    def test_stock_commission_minimum(self):
        """10 shares at $0.005/share = $0.05, but min is $1.00."""
        cm = CommissionModel(
            stock_per_share=0.005, stock_min=1.0, option_per_contract=0.65
        )
        commission = cm.calculate(quantity=10, is_option=False)
        assert commission == 1.0

    def test_option_commission(self):
        """5 contracts at $0.65/contract = $3.25."""
        cm = CommissionModel(
            stock_per_share=0.005, stock_min=1.0, option_per_contract=0.65
        )
        commission = cm.calculate(quantity=5, is_option=True)
        assert commission == pytest.approx(3.25)

    def test_default_ibkr_rates(self):
        """Default rates should match IBKR pricing."""
        cm = CommissionModel()
        assert cm.stock_per_share == 0.005
        assert cm.stock_min == 1.0
        assert cm.option_per_contract == 0.65


# --------------------------------------------------------------------------- #
# BacktestResult tests
# --------------------------------------------------------------------------- #


class TestBacktestResult:
    def test_creation_with_metrics(self):
        result = BacktestResult(
            total_return=15.5,
            sharpe_ratio=1.2,
            max_drawdown=-8.3,
            win_rate=0.62,
            profit_factor=1.8,
            total_trades=45,
            winning_trades=28,
            losing_trades=17,
        )
        assert result.total_return == 15.5
        assert result.sharpe_ratio == 1.2
        assert result.max_drawdown == -8.3
        assert result.win_rate == 0.62
        assert result.profit_factor == 1.8
        assert result.total_trades == 45
        assert result.winning_trades == 28
        assert result.losing_trades == 17

    def test_zero_trades_result(self):
        result = BacktestResult(
            total_return=0.0,
            sharpe_ratio=0.0,
            max_drawdown=0.0,
            win_rate=0.0,
            profit_factor=0.0,
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
        )
        assert result.total_trades == 0
        assert result.sharpe_ratio == 0.0


# --------------------------------------------------------------------------- #
# BacktestEngine tests
# --------------------------------------------------------------------------- #


class TestBacktestEngine:
    def test_run_empty_data(self):
        """Engine should handle empty data gracefully."""
        engine = BacktestEngine(initial_capital=100_000.0)
        result = engine.run(data=[])
        assert result.total_trades == 0
        assert result.total_return == 0.0

    def test_run_synthetic_data_no_error(self):
        """Engine should run through synthetic data without raising."""
        data = _make_market_data(n_days=60)
        engine = BacktestEngine(initial_capital=100_000.0)
        result = engine.run(data=data)
        assert isinstance(result, BacktestResult)
        assert result.max_drawdown <= 0.0

    def test_engine_produces_trades_from_momentum(self):
        """Strongly trending data should produce at least one trade."""
        data = _make_trending_up_data(n_days=60)
        engine = BacktestEngine(initial_capital=100_000.0)
        result = engine.run(data=data)
        assert result.total_trades >= 1
        assert result.winning_trades + result.losing_trades == result.total_trades

    def test_max_drawdown_calculation(self):
        """Max drawdown should be computed correctly from equity curve."""
        engine = BacktestEngine(initial_capital=100_000.0)
        # Equity: 100k -> 110k -> 90k -> 95k
        # Peak = 110k, trough = 90k, drawdown = (90k-110k)/110k = -18.18%
        equity_curve = [100_000.0, 110_000.0, 90_000.0, 95_000.0]
        dd = engine.calculate_max_drawdown(equity_curve)
        expected = (90_000.0 - 110_000.0) / 110_000.0  # -0.1818...
        assert dd == pytest.approx(expected, abs=0.001)

    def test_max_drawdown_no_drawdown(self):
        """Monotonically increasing equity has zero drawdown."""
        engine = BacktestEngine(initial_capital=100_000.0)
        equity_curve = [100_000.0, 105_000.0, 110_000.0, 115_000.0]
        dd = engine.calculate_max_drawdown(equity_curve)
        assert dd == 0.0

    def test_calculate_metrics_known_trades(self):
        """Metric calculation with known win/loss data."""
        engine = BacktestEngine(initial_capital=100_000.0)
        wins = [500.0, 300.0, 800.0]
        losses = [-200.0, -100.0]
        all_pnl = wins + losses

        result = engine.calculate_metrics(
            pnl_list=all_pnl,
            equity_curve=[100_000.0, 100_500.0, 100_800.0, 101_600.0, 101_400.0, 101_300.0],
            initial_capital=100_000.0,
        )
        assert result.total_trades == 5
        assert result.winning_trades == 3
        assert result.losing_trades == 2
        assert result.win_rate == pytest.approx(3.0 / 5.0)
        assert result.profit_factor == pytest.approx(
            sum(wins) / abs(sum(losses)), abs=0.001
        )

    def test_slippage_model_integration(self):
        """Engine should accept custom slippage model."""
        data = _make_trending_up_data(n_days=40)
        slippage = SlippageModel(stock_pct=0.001, option_pct=0.005)
        engine = BacktestEngine(
            initial_capital=100_000.0,
            slippage_model=slippage,
        )
        result = engine.run(data=data)
        assert isinstance(result, BacktestResult)

    def test_commission_model_integration(self):
        """Engine should accept custom commission model."""
        data = _make_trending_up_data(n_days=40)
        commission = CommissionModel(
            stock_per_share=0.01, stock_min=2.0, option_per_contract=1.0
        )
        engine = BacktestEngine(
            initial_capital=100_000.0,
            commission_model=commission,
        )
        result = engine.run(data=data)
        assert isinstance(result, BacktestResult)


# --------------------------------------------------------------------------- #
# SnapshotBacktester helpers
# --------------------------------------------------------------------------- #


def _make_fake_snapshot(
    symbol: str = "AAPL",
    final_score: float = 0.5,
    close_price: float = 150.0,
    atr: float = 3.0,
    timestamp: datetime | None = None,
) -> SimpleNamespace:
    """Create a lightweight mock of an AnalysisSnapshot row."""
    return SimpleNamespace(
        symbol=symbol,
        final_score=final_score,
        close_price=close_price,
        atr=atr,
        timestamp=timestamp or datetime(2025, 6, 1, 14, 30, tzinfo=timezone.utc),
    )


def _mock_db_returning(snapshots: list) -> MagicMock:
    """Build a mock Database whose session().execute() returns *snapshots*."""
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = snapshots

    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_result)

    db = MagicMock()

    @asynccontextmanager
    async def _session():
        yield mock_session

    db.session = _session
    return db


# --------------------------------------------------------------------------- #
# SnapshotBacktester tests
# --------------------------------------------------------------------------- #


class TestSnapshotBacktester:
    @pytest.mark.asyncio
    async def test_snapshot_backtester_no_data(self):
        """Empty DB returns zero-metric result."""
        db = _mock_db_returning([])
        bt = SnapshotBacktester(initial_capital=100_000.0)
        result = await bt.run(db)

        assert result.total_trades == 0
        assert result.total_return == 0.0
        assert result.sharpe_ratio == 0.0
        assert result.max_drawdown == 0.0
        assert result.win_rate == 0.0
        assert result.profit_factor == 0.0

    @pytest.mark.asyncio
    async def test_snapshot_backtester_buy_and_sell(self):
        """High score then low score triggers buy -> sell round-trip."""
        base = datetime(2025, 6, 1, 14, 30, tzinfo=timezone.utc)
        snapshots = [
            # Day 1: strong buy signal
            _make_fake_snapshot(
                symbol="AAPL", final_score=0.60, close_price=150.0,
                atr=3.0, timestamp=base,
            ),
            # Day 2: price rose, but score collapsed -> sell
            _make_fake_snapshot(
                symbol="AAPL", final_score=-0.40, close_price=155.0,
                atr=3.0, timestamp=base + timedelta(days=1),
            ),
        ]
        db = _mock_db_returning(snapshots)

        bt = SnapshotBacktester(initial_capital=100_000.0)
        result = await bt.run(db, buy_threshold=0.20, sell_threshold=-0.20)

        assert result.total_trades == 1
        # The trade was profitable (bought ~150, sold ~155)
        assert result.total_return > 0
        assert result.winning_trades == 1
        assert result.losing_trades == 0

    @pytest.mark.asyncio
    async def test_snapshot_backtester_max_positions(self):
        """Respects the max_positions limit."""
        base = datetime(2025, 6, 1, 14, 30, tzinfo=timezone.utc)
        symbols = ["AAPL", "MSFT", "GOOG", "AMZN", "META"]
        snapshots = [
            _make_fake_snapshot(
                symbol=sym, final_score=0.80, close_price=100.0,
                atr=2.0, timestamp=base + timedelta(seconds=i),
            )
            for i, sym in enumerate(symbols)
        ]
        db = _mock_db_returning(snapshots)

        bt = SnapshotBacktester(initial_capital=100_000.0, max_positions=3)
        result = await bt.run(db, buy_threshold=0.20)

        # Should open at most 3 positions (remaining 2 symbols rejected)
        # All 3 get closed at end -> 3 trades
        assert result.total_trades == 3

    @pytest.mark.asyncio
    async def test_snapshot_backtester_commission_applied(self):
        """Commission reduces net returns."""
        base = datetime(2025, 6, 1, 14, 30, tzinfo=timezone.utc)
        snapshots = [
            _make_fake_snapshot(
                symbol="AAPL", final_score=0.60, close_price=100.0,
                atr=2.0, timestamp=base,
            ),
            _make_fake_snapshot(
                symbol="AAPL", final_score=-0.40, close_price=100.0,
                atr=2.0, timestamp=base + timedelta(days=1),
            ),
        ]

        # Run with zero commission
        db_zero = _mock_db_returning(snapshots)
        bt_zero = SnapshotBacktester(
            initial_capital=100_000.0,
            commission=CommissionModel(stock_per_share=0.0, stock_min=0.0),
            slippage=SlippageModel(stock_pct=0.0, option_pct=0.0),
        )
        result_zero = await bt_zero.run(db_zero)

        # Run with high commission
        db_high = _mock_db_returning(snapshots)
        bt_high = SnapshotBacktester(
            initial_capital=100_000.0,
            commission=CommissionModel(stock_per_share=0.50, stock_min=50.0),
            slippage=SlippageModel(stock_pct=0.0, option_pct=0.0),
        )
        result_high = await bt_high.run(db_high)

        # High commission should produce worse returns
        assert result_high.total_return < result_zero.total_return

    @pytest.mark.asyncio
    async def test_snapshot_backtester_win_rate(self):
        """Verify win rate with known winning and losing trades."""
        base = datetime(2025, 6, 1, 14, 30, tzinfo=timezone.utc)
        snapshots = [
            # Trade 1: AAPL buy at 100, sell at 110 -> win
            _make_fake_snapshot("AAPL", 0.60, 100.0, 2.0, base),
            _make_fake_snapshot("AAPL", -0.40, 110.0, 2.0, base + timedelta(days=1)),
            # Trade 2: MSFT buy at 200, sell at 190 -> loss
            _make_fake_snapshot("MSFT", 0.60, 200.0, 4.0, base + timedelta(days=2)),
            _make_fake_snapshot("MSFT", -0.40, 190.0, 4.0, base + timedelta(days=3)),
        ]
        db = _mock_db_returning(snapshots)
        bt = SnapshotBacktester(initial_capital=100_000.0)
        result = await bt.run(db)

        assert result.total_trades == 2
        assert result.winning_trades == 1
        assert result.losing_trades == 1
        assert result.win_rate == pytest.approx(0.5)

    @pytest.mark.asyncio
    async def test_snapshot_backtester_skips_invalid_rows(self):
        """Snapshots with None price or score are silently skipped."""
        base = datetime(2025, 6, 1, 14, 30, tzinfo=timezone.utc)
        snapshots = [
            _make_fake_snapshot("AAPL", None, 100.0, 2.0, base),
            _make_fake_snapshot("AAPL", 0.60, None, 2.0, base + timedelta(days=1)),
            _make_fake_snapshot("AAPL", 0.60, -5.0, 2.0, base + timedelta(days=2)),
        ]
        db = _mock_db_returning(snapshots)
        bt = SnapshotBacktester(initial_capital=100_000.0)
        result = await bt.run(db)

        assert result.total_trades == 0

    def test_existing_backtest_engine_unchanged(self):
        """Original SMA-20 BacktestEngine still works correctly."""
        data = _make_trending_up_data(n_days=60)
        engine = BacktestEngine(initial_capital=100_000.0)
        result = engine.run(data=data)

        assert isinstance(result, BacktestResult)
        assert result.total_trades >= 1
        assert result.winning_trades + result.losing_trades == result.total_trades
        assert result.max_drawdown <= 0.0
