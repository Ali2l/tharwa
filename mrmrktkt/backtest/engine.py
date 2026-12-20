"""Backtesting engine with slippage, commission, and performance metrics.

Two backtesting approaches:

1. **BacktestEngine** (original) — Replays historical OHLCV data through a
   day-by-day trading loop using a simple SMA(20) momentum signal.  Useful as
   a benchmark but does NOT reflect the real analysis pipeline.

2. **SnapshotBacktester** (new) — Replays historical ``AnalysisSnapshot``
   records from the database, using the *actual* ``final_score`` produced by
   the live scoring pipeline.  This answers the question "what would the real
   system have done?"

Usage:
    # Original SMA-20 benchmark
    from mrmrktkt.backtest.engine import BacktestEngine
    engine = BacktestEngine(initial_capital=100_000.0)
    result = engine.run(data=historical_bars)

    # Pipeline-faithful replay
    from mrmrktkt.backtest.engine import SnapshotBacktester
    backtester = SnapshotBacktester(initial_capital=100_000.0)
    result = await backtester.run(db)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from mrmrktkt.data.base import MarketData

if TYPE_CHECKING:
    from mrmrktkt.storage.database import Database


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #


@dataclass
class SlippageModel:
    """Configurable slippage model.

    Defaults: 0.02% for stocks, 0.1% for options.
    Buy orders get worse fills (higher price).
    Sell orders get worse fills (lower price).
    """

    stock_pct: float = 0.0002   # 0.02%
    option_pct: float = 0.001   # 0.1%

    def apply(
        self, price: float, is_buy: bool, is_option: bool = False
    ) -> float:
        """Apply slippage to a fill price."""
        pct = self.option_pct if is_option else self.stock_pct
        if is_buy:
            return round(price * (1 + pct), 4)
        return round(price * (1 - pct), 4)


@dataclass
class CommissionModel:
    """IBKR-style commission model.

    Stocks: $0.005/share, minimum $1.00 per order.
    Options: $0.65/contract.
    """

    stock_per_share: float = 0.005
    stock_min: float = 1.0
    option_per_contract: float = 0.65

    def calculate(self, quantity: int, is_option: bool = False) -> float:
        """Calculate commission for a trade."""
        if is_option:
            return round(quantity * self.option_per_contract, 2)
        return round(max(self.stock_min, quantity * self.stock_per_share), 2)


# --------------------------------------------------------------------------- #
# Result
# --------------------------------------------------------------------------- #


@dataclass
class BacktestResult:
    """Backtest output metrics."""

    total_return: float       # percentage
    sharpe_ratio: float       # annualized
    max_drawdown: float       # ratio (negative), e.g. -0.18
    win_rate: float           # 0.0 to 1.0
    profit_factor: float      # gross_profit / gross_loss
    total_trades: int
    winning_trades: int
    losing_trades: int


# --------------------------------------------------------------------------- #
# Internal position tracker
# --------------------------------------------------------------------------- #


@dataclass
class _OpenPosition:
    """Tracks an open position during a backtest run."""

    symbol: str
    entry_price: float
    quantity: float
    entry_time: datetime
    entry_fee: float


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #


class BacktestEngine:
    """Day-by-day backtester with SMA(20) momentum signal.

    Replays a list of MarketData bars in chronological order.
    Uses PaperBroker-style simulated fills with configurable
    slippage and commission models.

    Args:
        initial_capital: Starting cash balance.
        sma_period: Lookback window for the SMA crossover signal.
        position_size_pct: Fraction of capital to allocate per trade.
        slippage_model: Custom SlippageModel (optional).
        commission_model: Custom CommissionModel (optional).
    """

    def __init__(
        self,
        initial_capital: float = 100_000.0,
        sma_period: int = 20,
        position_size_pct: float = 0.10,
        slippage_model: SlippageModel | None = None,
        commission_model: CommissionModel | None = None,
    ) -> None:
        self._initial_capital = initial_capital
        self._sma_period = sma_period
        self._position_size_pct = position_size_pct
        self._slippage = slippage_model or SlippageModel()
        self._commission = commission_model or CommissionModel()

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def run(self, data: list[MarketData]) -> BacktestResult:
        """Run the backtest on historical OHLCV data.

        Args:
            data: Chronologically ordered list of MarketData bars.

        Returns:
            BacktestResult with all performance metrics.
        """
        if not data:
            return BacktestResult(
                total_return=0.0,
                sharpe_ratio=0.0,
                max_drawdown=0.0,
                win_rate=0.0,
                profit_factor=0.0,
                total_trades=0,
                winning_trades=0,
                losing_trades=0,
            )

        capital = self._initial_capital
        position: _OpenPosition | None = None
        pnl_list: list[float] = []
        equity_curve: list[float] = [capital]

        closes = [bar.close for bar in data]

        for i in range(self._sma_period, len(data)):
            bar = data[i]
            # SMA(20) using only data visible up to this point
            sma = sum(closes[i - self._sma_period + 1 : i + 1]) / self._sma_period

            # -- Exit logic: sell when close < SMA(20) --
            if position is not None and bar.close < sma:
                exit_price = self._slippage.apply(bar.open, is_buy=False)
                exit_fee = self._commission.calculate(position.quantity)
                pnl = (exit_price - position.entry_price) * position.quantity
                pnl -= position.entry_fee + exit_fee
                pnl_list.append(pnl)
                capital += exit_price * position.quantity - exit_fee
                position = None

            # -- Entry logic: buy when close > SMA(20) and not in position --
            elif position is None and bar.close > sma:
                entry_price = self._slippage.apply(bar.open, is_buy=True)
                pos_value = capital * self._position_size_pct
                quantity = max(1.0, pos_value / entry_price)
                entry_fee = self._commission.calculate(quantity)

                total_cost = entry_price * quantity + entry_fee
                if total_cost <= capital:
                    capital -= total_cost
                    position = _OpenPosition(
                        symbol=bar.symbol,
                        entry_price=entry_price,
                        quantity=quantity,
                        entry_time=bar.timestamp,
                        entry_fee=entry_fee,
                    )

            # Track equity
            pos_value = (
                bar.close * position.quantity if position is not None else 0.0
            )
            equity_curve.append(capital + pos_value)

        # Close any remaining open position at last bar's close
        if position is not None and data:
            last_bar = data[-1]
            exit_price = self._slippage.apply(last_bar.close, is_buy=False)
            exit_fee = self._commission.calculate(position.quantity)
            pnl = (exit_price - position.entry_price) * position.quantity
            pnl -= position.entry_fee + exit_fee
            pnl_list.append(pnl)
            capital += exit_price * position.quantity - exit_fee
            position = None

        return self.calculate_metrics(
            pnl_list=pnl_list,
            equity_curve=equity_curve,
            initial_capital=self._initial_capital,
        )

    def calculate_max_drawdown(self, equity_curve: list[float]) -> float:
        """Calculate max drawdown as a ratio (negative number).

        Finds the largest peak-to-trough decline in the equity curve.

        Args:
            equity_curve: List of equity values over time.

        Returns:
            Max drawdown as a negative ratio (e.g., -0.18 for 18% drawdown).
            Returns 0.0 if equity never declines.
        """
        if len(equity_curve) < 2:
            return 0.0

        peak = equity_curve[0]
        max_dd = 0.0

        for equity in equity_curve[1:]:
            if equity > peak:
                peak = equity
            if peak > 0:
                dd = (equity - peak) / peak
                if dd < max_dd:
                    max_dd = dd

        return max_dd

    def calculate_metrics(
        self,
        pnl_list: list[float],
        equity_curve: list[float],
        initial_capital: float,
    ) -> BacktestResult:
        """Compute backtest performance metrics from trade P&L list.

        Args:
            pnl_list: List of per-trade P&L values.
            equity_curve: List of equity values over time.
            initial_capital: Starting capital.

        Returns:
            BacktestResult with computed metrics.
        """
        total_trades = len(pnl_list)

        if total_trades == 0:
            return BacktestResult(
                total_return=0.0,
                sharpe_ratio=0.0,
                max_drawdown=self.calculate_max_drawdown(equity_curve),
                win_rate=0.0,
                profit_factor=0.0,
                total_trades=0,
                winning_trades=0,
                losing_trades=0,
            )

        total_pnl = sum(pnl_list)
        total_return = (total_pnl / initial_capital) * 100.0

        wins = [p for p in pnl_list if p > 0]
        losses = [p for p in pnl_list if p <= 0]
        winning_trades = len(wins)
        losing_trades = len(losses)
        win_rate = winning_trades / total_trades

        gross_profit = sum(wins) if wins else 0.0
        gross_loss = abs(sum(losses)) if losses else 0.0
        profit_factor = (
            gross_profit / gross_loss if gross_loss > 0 else float("inf")
        )

        # Sharpe ratio (annualized, 252 trading days)
        sharpe_ratio = self._compute_sharpe(equity_curve)

        # Max drawdown
        max_drawdown = self.calculate_max_drawdown(equity_curve)

        return BacktestResult(
            total_return=round(total_return, 4),
            sharpe_ratio=round(sharpe_ratio, 4),
            max_drawdown=round(max_drawdown, 4),
            win_rate=round(win_rate, 4),
            profit_factor=round(profit_factor, 4),
            total_trades=total_trades,
            winning_trades=winning_trades,
            losing_trades=losing_trades,
        )

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _compute_sharpe(equity_curve: list[float]) -> float:
        """Compute annualized Sharpe ratio from an equity curve.

        Uses daily returns derived from the equity curve.
        Annualizes by sqrt(252).
        """
        if len(equity_curve) < 2:
            return 0.0

        daily_returns: list[float] = []
        for i in range(1, len(equity_curve)):
            if equity_curve[i - 1] > 0:
                ret = (equity_curve[i] - equity_curve[i - 1]) / equity_curve[i - 1]
                daily_returns.append(ret)

        if len(daily_returns) < 2:
            return 0.0

        avg_return = sum(daily_returns) / len(daily_returns)
        variance = sum((r - avg_return) ** 2 for r in daily_returns) / (
            len(daily_returns) - 1
        )
        std_return = math.sqrt(variance)

        if std_return == 0:
            return 0.0

        return (avg_return / std_return) * math.sqrt(252)


# --------------------------------------------------------------------------- #
# Snapshot-replay backtester (pipeline-faithful)
# --------------------------------------------------------------------------- #


@dataclass
class _SimPosition:
    """Tracks an open simulated position for SnapshotBacktester."""

    symbol: str
    quantity: float
    avg_cost: float
    cost_basis: float
    entry_time: datetime | None = None


@dataclass
class _SimTrade:
    """A completed simulated round-trip trade."""

    symbol: str
    entry_price: float
    exit_price: float
    quantity: float
    pnl: float
    entry_time: datetime | None = None
    exit_time: datetime | None = None


class SnapshotBacktester:
    """Backtester that replays historical AnalysisSnapshot records.

    Instead of generating signals from a standalone SMA strategy,
    this replays the actual scoring pipeline's historical outputs
    to evaluate what the system WOULD have done.

    Usage::

        backtester = SnapshotBacktester(initial_capital=100_000.0)
        result = await backtester.run(db)  # reads snapshots from DB
    """

    def __init__(
        self,
        initial_capital: float = 100_000.0,
        slippage: SlippageModel | None = None,
        commission: CommissionModel | None = None,
        max_positions: int = 10,
        risk_pct: float = 1.0,
    ) -> None:
        self._initial_capital = initial_capital
        self._slippage = slippage or SlippageModel()
        self._commission = commission or CommissionModel()
        self._max_positions = max_positions
        self._risk_pct = risk_pct

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    async def run(
        self,
        db: Database,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        buy_threshold: float = 0.20,
        sell_threshold: float = -0.20,
    ) -> BacktestResult:
        """Replay historical snapshots and simulate trades.

        Args:
            db: Database instance with AnalysisSnapshot data.
            start_date: Only replay snapshots on or after this time.
            end_date: Only replay snapshots on or before this time.
            buy_threshold: Minimum ``final_score`` to trigger a BUY.
            sell_threshold: Maximum ``final_score`` to trigger a SELL
                on an existing position.

        Returns:
            BacktestResult with all performance metrics.
        """
        snapshots = await self._fetch_snapshots(db, start_date, end_date)

        if not snapshots:
            return self._empty_result()

        return self._simulate(snapshots, buy_threshold, sell_threshold)

    # ------------------------------------------------------------------ #
    # Data fetching
    # ------------------------------------------------------------------ #

    @staticmethod
    async def _fetch_snapshots(
        db: Database,
        start_date: datetime | None,
        end_date: datetime | None,
    ) -> list:
        """Load AnalysisSnapshot rows from the database."""
        from mrmrktkt.storage.models import AnalysisSnapshot
        from sqlalchemy import select

        query = select(AnalysisSnapshot).order_by(AnalysisSnapshot.timestamp)
        if start_date is not None:
            query = query.where(AnalysisSnapshot.timestamp >= start_date)
        if end_date is not None:
            query = query.where(AnalysisSnapshot.timestamp <= end_date)

        async with db.session() as session:
            result = await session.execute(query)
            return list(result.scalars().all())

    # ------------------------------------------------------------------ #
    # Core simulation loop
    # ------------------------------------------------------------------ #

    def _simulate(
        self,
        snapshots: list,
        buy_threshold: float,
        sell_threshold: float,
    ) -> BacktestResult:
        """Run the event-by-event simulation over snapshot rows."""
        cash = self._initial_capital
        positions: dict[str, _SimPosition] = {}
        trades: list[_SimTrade] = []
        equity_curve: list[float] = [self._initial_capital]

        # Track latest known price per symbol for equity calculation
        latest_prices: dict[str, float] = {}

        for snap in snapshots:
            price = getattr(snap, "close_price", None)
            score = getattr(snap, "final_score", None)
            symbol = getattr(snap, "symbol", None)
            snap_time = getattr(snap, "timestamp", None)

            if price is None or price <= 0 or score is None or symbol is None:
                continue

            latest_prices[symbol] = price

            # -- SELL: held position with score below sell threshold --
            if symbol in positions and score <= sell_threshold:
                pos = positions.pop(symbol)
                sell_price = self._slippage.apply(price, is_buy=False)
                sell_commission = self._commission.calculate(pos.quantity)
                proceeds = sell_price * pos.quantity - sell_commission
                pnl = proceeds - pos.cost_basis
                cash += proceeds
                trades.append(_SimTrade(
                    symbol=symbol,
                    entry_price=pos.avg_cost,
                    exit_price=sell_price,
                    quantity=pos.quantity,
                    pnl=pnl,
                    entry_time=pos.entry_time,
                    exit_time=snap_time,
                ))

            # -- BUY: no position and score above buy threshold --
            elif symbol not in positions and score >= buy_threshold:
                if len(positions) < self._max_positions:
                    size = self._compute_position_size(snap, cash, price)
                    if size >= 1:
                        buy_price = self._slippage.apply(price, is_buy=True)
                        buy_commission = self._commission.calculate(size)
                        total_cost = buy_price * size + buy_commission

                        if total_cost <= cash:
                            cash -= total_cost
                            positions[symbol] = _SimPosition(
                                symbol=symbol,
                                quantity=size,
                                avg_cost=buy_price,
                                cost_basis=total_cost,
                                entry_time=snap_time,
                            )

            # -- Track equity --
            equity = cash
            for sym, pos in positions.items():
                px = latest_prices.get(sym, pos.avg_cost)
                equity += pos.quantity * px
            equity_curve.append(equity)

        # Close remaining positions at last known prices
        for symbol, pos in list(positions.items()):
            last_px = latest_prices.get(symbol, pos.avg_cost)
            sell_price = self._slippage.apply(last_px, is_buy=False)
            sell_commission = self._commission.calculate(pos.quantity)
            proceeds = sell_price * pos.quantity - sell_commission
            pnl = proceeds - pos.cost_basis
            cash += proceeds
            trades.append(_SimTrade(
                symbol=symbol,
                entry_price=pos.avg_cost,
                exit_price=sell_price,
                quantity=pos.quantity,
                pnl=pnl,
                entry_time=pos.entry_time,
                exit_time=None,
            ))
        positions.clear()

        return self._compute_metrics(trades, equity_curve)

    # ------------------------------------------------------------------ #
    # Position sizing
    # ------------------------------------------------------------------ #

    def _compute_position_size(
        self, snap: object, cash: float, price: float
    ) -> float:
        """ATR-based position sizing (2x ATR stop distance)."""
        risk_amount = cash * self._risk_pct / 100.0
        atr = getattr(snap, "atr", None)
        if atr is None or atr <= 0:
            atr = price * 0.02  # fallback: 2% of price
        raw_size = risk_amount / (atr * 2.0)
        return max(1.0, raw_size)

    # ------------------------------------------------------------------ #
    # Metrics
    # ------------------------------------------------------------------ #

    def _compute_metrics(
        self,
        trades: list[_SimTrade],
        equity_curve: list[float],
    ) -> BacktestResult:
        """Compute BacktestResult from completed trades and equity curve."""
        if not trades:
            return self._empty_result()

        winning = [t for t in trades if t.pnl > 0]
        losing = [t for t in trades if t.pnl <= 0]

        total_pnl = sum(t.pnl for t in trades)
        total_return = total_pnl / self._initial_capital if self._initial_capital > 0 else 0.0

        win_rate = len(winning) / len(trades)

        gross_profit = sum(t.pnl for t in winning) if winning else 0.0
        gross_loss = abs(sum(t.pnl for t in losing)) if losing else 0.0
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else (
            float("inf") if gross_profit > 0 else 0.0
        )

        sharpe = self._compute_sharpe(trades)
        max_dd = self._max_drawdown(equity_curve)

        return BacktestResult(
            total_return=round(total_return, 4),
            sharpe_ratio=round(sharpe, 4),
            max_drawdown=round(max_dd, 4),
            win_rate=round(win_rate, 4),
            profit_factor=round(profit_factor, 4),
            total_trades=len(trades),
            winning_trades=len(winning),
            losing_trades=len(losing),
        )

    @staticmethod
    def _compute_sharpe(trades: list[_SimTrade]) -> float:
        """Annualised Sharpe from per-trade returns."""
        returns = [
            t.pnl / (t.quantity * t.entry_price)
            for t in trades
            if t.entry_price > 0 and t.quantity > 0
        ]
        if len(returns) < 2:
            return 0.0

        avg = sum(returns) / len(returns)
        var = sum((r - avg) ** 2 for r in returns) / (len(returns) - 1)
        std = math.sqrt(var)
        if std == 0:
            return 0.0
        return (avg / std) * math.sqrt(252)

    @staticmethod
    def _max_drawdown(equity_curve: list[float]) -> float:
        """Compute max peak-to-trough drawdown ratio (negative number)."""
        if len(equity_curve) < 2:
            return 0.0
        peak = equity_curve[0]
        max_dd = 0.0
        for eq in equity_curve[1:]:
            if eq > peak:
                peak = eq
            if peak > 0:
                dd = (eq - peak) / peak
                if dd < max_dd:
                    max_dd = dd
        return max_dd

    @staticmethod
    def _empty_result() -> BacktestResult:
        return BacktestResult(
            total_return=0.0,
            sharpe_ratio=0.0,
            max_drawdown=0.0,
            win_rate=0.0,
            profit_factor=0.0,
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
        )
