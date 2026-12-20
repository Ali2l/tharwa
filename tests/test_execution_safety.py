"""Tests for execution-layer safety fixes.

Covers:
  Bug #3 — Sell validation: reject SELL with no position or excess quantity
  Bug #4 — Negative position guard: PaperBroker clamps oversells
  Bug #5 — Pending order persistence: bracket orders survive restart
  Bug #8 — Training wheels: counter, logging, graduation
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from mrmrktkt.core.config import ExecutionConfig, OptionsConfig, RiskConfig
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.data.base import Quote
from mrmrktkt.execution.base import (
    AccountInfo,
    Broker,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
    PositionInfo,
)
from mrmrktkt.execution.manager import OrderManager, ValidationError
from mrmrktkt.execution.paper import PaperBroker
from mrmrktkt.strategy.signals import Action, Instrument, TradeSignal
from mrmrktkt.strategy.engine import StrategyEngine


# ------------------------------------------------------------------ #
# Helpers
# ------------------------------------------------------------------ #

def _make_signal(
    symbol: str = "AAPL",
    action: Action = Action.BUY,
    entry_price: float = 195.0,
    position_size: float = 100,
    stop_loss: float = 191.0,
    take_profit: float = 203.0,
) -> TradeSignal:
    return TradeSignal(
        symbol=symbol,
        action=action,
        instrument=Instrument.STOCK,
        conviction=0.7,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        position_size=position_size,
        reason="test signal",
    )


def _paper_broker(tmp_path: Path | None = None) -> PaperBroker:
    state_file = tmp_path / "paper_state.json" if tmp_path else None
    broker = PaperBroker(
        initial_balance=100_000.0,
        slippage_bps=5,
        state_file=state_file,
    )
    return broker


def _mock_broker(
    buying_power: float = 100_000.0,
    positions: list[PositionInfo] | None = None,
) -> AsyncMock:
    """Create a mock broker with configurable account and positions."""
    broker = AsyncMock(spec=Broker)
    broker.get_account.return_value = AccountInfo(
        account_id="MOCK-001",
        buying_power=buying_power,
        net_liquidation=buying_power,
        cash_balance=buying_power,
    )
    broker.get_positions.return_value = positions or []
    broker.place_order.return_value = OrderResult(
        order_id="MOCK-ORD-001",
        status=OrderStatus.FILLED,
        filled_quantity=100,
        filled_price=195.0,
    )
    return broker


def _order_manager(
    broker: AsyncMock | PaperBroker,
    event_bus: EventBus | None = None,
    mode: str = "paper",
    training_wheels: bool = False,
    training_wheel_count: int = 10,
) -> OrderManager:
    return OrderManager(
        broker=broker,
        event_bus=event_bus or EventBus(),
        execution_config=ExecutionConfig(
            mode=mode,
            live_training_wheels=training_wheels,
            training_wheel_count=training_wheel_count,
        ),
        risk_config=RiskConfig(max_positions=10),
    )


def test_conflicts_keep_highest_conviction_per_symbol():
    strategy = StrategyEngine(RiskConfig(), OptionsConfig())
    lower = _make_signal("AAPL")
    lower.conviction = 0.8
    highest = _make_signal("AAPL")
    highest.conviction = 0.9
    other = _make_signal("MSFT")

    assert strategy.resolve_conflicts(
        [lower, other, highest], max_signals=2
    ) == [highest, other]


@pytest.mark.parametrize(
    ("limit_price", "caller_price", "expected_notional"),
    [("40", 99.0, 320.0), (None, 50.0, 400.0), (None, None, 480.0)],
)
async def test_pending_buys_reserve_symbols_and_deployed_capital(
    tmp_path, limit_price, caller_price, expected_notional
):
    from mrmrktkt.core.trading_engine import TradingEngine, _has_position_or_pending_buy
    from mrmrktkt.execution.alpaca import AlpacaBroker

    # Construct without creating a trading client: every SDK call is local.
    broker = AlpacaBroker.__new__(AlpacaBroker)
    broker._last_prices = {"AAPL": 60.0}
    broker._client = SimpleNamespace(get_orders=MagicMock(return_value=[
        SimpleNamespace(side="buy", symbol="AAPL", qty="10", filled_qty="2", limit_price=limit_price),
        SimpleNamespace(side="buy", symbol="AAPL", qty="2", filled_qty="0", limit_price="5"),
        SimpleNamespace(side="sell", symbol="MSFT", qty="50", filled_qty="0", limit_price="100"),
        SimpleNamespace(side="buy", symbol="GOOG", qty="3", filled_qty="3", limit_price="100"),
    ]))
    broker.get_account = AsyncMock(return_value=AccountInfo(
        account_id="FAKE", buying_power=1000.0, net_liquidation=1000.0, cash_balance=800.0,
    ))
    engine = TradingEngine(SimpleNamespace(data_dir=tmp_path))
    if caller_price is not None:
        engine._last_prices["AAPL"] = caller_price
    positions = [PositionInfo(
        symbol="MSFT", instrument=Instrument.STOCK, quantity=2,
        avg_cost=100.0, market_value=200.0, unrealized_pnl=0.0,
    )]

    pending = await engine._get_open_buy_orders(broker, positions)
    portfolio = await engine._build_portfolio_state(broker, positions, pending)

    assert pending == [("AAPL", expected_notional), ("AAPL", 10.0)]
    assert not _has_position_or_pending_buy("AAPL", positions)
    assert _has_position_or_pending_buy("AAPL", positions, pending)
    assert _has_position_or_pending_buy("MSFT", positions, pending)
    assert not _has_position_or_pending_buy("GOOG", positions, pending)
    assert portfolio.deployed_capital == 200.0 + expected_notional + 10.0
    assert portfolio.open_positions == 2


# ================================================================== #
# Bug #3: Sell Validation
# ================================================================== #

class TestSellValidation:
    """OrderManager._validate rejects invalid SELL signals."""

    async def test_sell_validation_rejects_no_position(self):
        """SELL signal for a symbol with no position is rejected."""
        broker = _mock_broker(positions=[])
        mgr = _order_manager(broker)

        signal = _make_signal(symbol="TSLA", action=Action.SELL)
        result = await mgr.execute_signal(signal)

        assert result is None  # rejected by validation

    async def test_sell_validation_rejects_excess_quantity(self):
        """SELL 100 shares when only 50 held is rejected."""
        held = PositionInfo(
            symbol="AAPL",
            instrument=Instrument.STOCK,
            quantity=50,
            avg_cost=190.0,
            market_value=9750.0,
            unrealized_pnl=250.0,
        )
        broker = _mock_broker(positions=[held])
        mgr = _order_manager(broker)

        signal = _make_signal(
            symbol="AAPL", action=Action.SELL, position_size=100,
        )
        result = await mgr.execute_signal(signal)

        assert result is None  # rejected: 100 > 50

    async def test_sell_validation_allows_valid_sell(self):
        """SELL when position exists with sufficient quantity succeeds."""
        held = PositionInfo(
            symbol="AAPL",
            instrument=Instrument.STOCK,
            quantity=100,
            avg_cost=190.0,
            market_value=19500.0,
            unrealized_pnl=500.0,
        )
        broker = _mock_broker(positions=[held])
        mgr = _order_manager(broker)

        signal = _make_signal(
            symbol="AAPL", action=Action.SELL, position_size=100,
        )
        result = await mgr.execute_signal(signal)

        assert result is not None
        assert result.status == OrderStatus.FILLED

    async def test_buy_validation_checks_buying_power(self):
        """BUY validation rejects when insufficient buying power."""
        broker = _mock_broker(buying_power=1_000.0)  # only $1k
        mgr = _order_manager(broker)

        # Try to buy 100 shares @ $195 = $19,500 — way over $1k
        signal = _make_signal(
            action=Action.BUY, position_size=100, entry_price=195.0,
        )
        result = await mgr.execute_signal(signal)

        assert result is None  # rejected: insufficient buying power

    async def test_buy_validation_checks_max_positions(self):
        """BUY rejected when max positions already reached."""
        # 10 existing positions, max_positions=10
        positions = [
            PositionInfo(
                symbol=f"SYM{i}",
                instrument=Instrument.STOCK,
                quantity=10,
                avg_cost=100.0,
                market_value=1000.0,
                unrealized_pnl=0.0,
            )
            for i in range(10)
        ]
        broker = _mock_broker(buying_power=100_000.0, positions=positions)
        mgr = _order_manager(broker)

        signal = _make_signal(action=Action.BUY, position_size=10)
        result = await mgr.execute_signal(signal)

        assert result is None


# ================================================================== #
# Bug #4: Negative Position Guard (PaperBroker)
# ================================================================== #

class TestNegativePositionGuard:
    """PaperBroker._execute_fill clamps sell qty to prevent negative positions."""

    async def test_paper_broker_clamps_oversell(self, tmp_path: Path):
        """Sell 100 when holding 50: only 50 sold, position deleted."""
        broker = _paper_broker(tmp_path)
        await broker.connect()

        quote = Quote(symbol="AAPL", bid=194.90, ask=195.10, last=195.0, volume=1000)
        broker.update_quote(quote)

        # Buy 50 shares
        buy = Order(
            symbol="AAPL", action=Action.BUY,
            instrument=Instrument.STOCK,
            order_type=OrderType.MARKET, quantity=50,
        )
        buy_result = await broker.place_order(buy)
        assert buy_result.status == OrderStatus.FILLED

        cash_after_buy = broker._cash

        # Try to sell 100 (only 50 held) — should clamp to 50
        sell = Order(
            symbol="AAPL", action=Action.SELL,
            instrument=Instrument.STOCK,
            order_type=OrderType.MARKET, quantity=100,
        )
        sell_result = await broker.place_order(sell)
        assert sell_result.status == OrderStatus.FILLED

        # Position should be fully closed (deleted)
        positions = await broker.get_positions()
        assert len(positions) == 0

        # Cash increased by only 50 shares worth (clamped), not 100
        fill_price = sell_result.filled_price
        expected_cash_increase = fill_price * 50  # clamped qty
        assert abs(broker._cash - (cash_after_buy + expected_cash_increase)) < 0.01

    async def test_paper_broker_normal_sell(self, tmp_path: Path):
        """Sell exact quantity held: position cleanly closed."""
        broker = _paper_broker(tmp_path)
        await broker.connect()

        broker.update_quote(
            Quote(symbol="MSFT", bid=399.90, ask=400.10, last=400.0, volume=500)
        )

        # Buy 25
        buy = Order(
            symbol="MSFT", action=Action.BUY,
            instrument=Instrument.STOCK,
            order_type=OrderType.MARKET, quantity=25,
        )
        await broker.place_order(buy)

        # Sell exactly 25
        sell = Order(
            symbol="MSFT", action=Action.SELL,
            instrument=Instrument.STOCK,
            order_type=OrderType.MARKET, quantity=25,
        )
        result = await broker.place_order(sell)

        assert result.status == OrderStatus.FILLED
        positions = await broker.get_positions()
        assert len(positions) == 0
        assert "MSFT" not in broker._positions

    async def test_paper_broker_sell_no_position(self, tmp_path: Path):
        """Sell with no position: no crash, no cash change."""
        broker = _paper_broker(tmp_path)
        await broker.connect()

        broker.update_quote(
            Quote(symbol="GOOG", bid=149.90, ask=150.10, last=150.0, volume=200)
        )

        initial_cash = broker._cash

        # Sell without any position — should be a no-op (log warning)
        sell = Order(
            symbol="GOOG", action=Action.SELL,
            instrument=Instrument.STOCK,
            order_type=OrderType.MARKET, quantity=10,
        )
        result = await broker.place_order(sell)

        # Order still "fills" at broker level (market order) but _execute_fill
        # ignores the sell when no position exists
        assert result.status == OrderStatus.FILLED
        assert broker._cash == initial_cash  # no cash change
        positions = await broker.get_positions()
        assert len(positions) == 0


# ================================================================== #
# Bug #5: Pending Order Persistence
# ================================================================== #

class TestPendingOrderPersistence:
    """Bracket (SL/TP) pending orders are saved and restored across restarts."""

    async def test_pending_orders_saved_to_state(self, tmp_path: Path):
        """Place bracket order, save state, verify pending_orders in file.

        Note: _save_state must be called explicitly after bracket creation
        because _execute_fill saves before _create_bracket_orders runs.
        This test verifies that the pending_orders serialization works.
        """
        state_file = tmp_path / "paper_state.json"
        broker = PaperBroker(
            initial_balance=100_000.0,
            slippage_bps=5,
            state_file=state_file,
        )
        await broker.connect()

        broker.update_quote(
            Quote(symbol="AAPL", bid=194.90, ask=195.10, last=195.0, volume=1000)
        )

        order = Order(
            symbol="AAPL", action=Action.BUY,
            instrument=Instrument.STOCK,
            order_type=OrderType.MARKET, quantity=100,
            stop_loss=191.0, take_profit=203.0,
        )
        await broker.place_order(order)

        # Bracket orders are created in memory — verify they exist
        pending = broker.get_pending_orders()
        assert len(pending) == 2

        # Explicitly save state (includes pending orders)
        broker._save_state()

        assert state_file.exists()
        state = json.loads(state_file.read_text())

        assert "pending_orders" in state
        assert len(state["pending_orders"]) == 2  # SL + TP

        # Verify SL and TP are in the serialized pending orders
        orders_data = list(state["pending_orders"].values())
        stop_prices = [
            o["order"].get("stop_price")
            for o in orders_data
            if o["order"].get("stop_price") is not None
        ]
        limit_prices = [
            o["order"].get("limit_price")
            for o in orders_data
            if o["order"].get("limit_price") is not None
        ]
        assert 191.0 in stop_prices
        assert 203.0 in limit_prices

    async def test_pending_orders_restored_from_state(self, tmp_path: Path):
        """Save state with pending orders, create new broker, verify restored."""
        state_file = tmp_path / "paper_state.json"

        # Write a state file with a pending SL order
        state = {
            "cash": 80_000.0,
            "realized_pnl": 500.0,
            "positions": {
                "AAPL": {
                    "symbol": "AAPL",
                    "instrument": "stock",
                    "quantity": 100,
                    "avg_cost": 195.0,
                    "highest_price": 195.0,
                    "trailing_atr": 0.0,
                },
            },
            "quotes": {
                "AAPL": {
                    "symbol": "AAPL",
                    "bid": 194.9,
                    "ask": 195.1,
                    "last": 195.0,
                    "volume": 1000,
                },
            },
            "pending_orders": {
                "PAPER-SL-001": {
                    "order_id": "PAPER-SL-001",
                    "status": "submitted",
                    "parent_id": "PAPER-PARENT-001",
                    "linked_ids": ["PAPER-TP-001"],
                    "order": {
                        "symbol": "AAPL",
                        "action": "sell",
                        "instrument": "stock",
                        "order_type": "stop",
                        "quantity": 100,
                        "limit_price": None,
                        "stop_price": 191.0,
                        "stop_loss": None,
                        "take_profit": None,
                    },
                },
                "PAPER-TP-001": {
                    "order_id": "PAPER-TP-001",
                    "status": "submitted",
                    "parent_id": "PAPER-PARENT-001",
                    "linked_ids": ["PAPER-SL-001"],
                    "order": {
                        "symbol": "AAPL",
                        "action": "sell",
                        "instrument": "stock",
                        "order_type": "limit",
                        "quantity": 100,
                        "limit_price": 203.0,
                        "stop_price": None,
                        "stop_loss": None,
                        "take_profit": None,
                    },
                },
            },
        }
        state_file.write_text(json.dumps(state))

        # Create new broker — should restore pending orders
        broker = PaperBroker(
            initial_balance=100_000.0,
            slippage_bps=5,
            state_file=state_file,
        )

        assert broker._cash == 80_000.0
        assert "AAPL" in broker._positions
        assert broker._positions["AAPL"].quantity == 100

        # Pending orders restored
        pending = broker.get_pending_orders()
        assert len(pending) == 2

        sl_orders = [o for o in pending if o.stop_price == 191.0]
        tp_orders = [o for o in pending if o.limit_price == 203.0]
        assert len(sl_orders) == 1
        assert len(tp_orders) == 1

    async def test_pending_orders_survive_restart(self, tmp_path: Path):
        """Full round-trip: place bracket, save, new broker, load, verify SL/TP."""
        state_file = tmp_path / "paper_state.json"

        # Phase 1: Create broker, place bracket order
        broker1 = PaperBroker(
            initial_balance=100_000.0,
            slippage_bps=5,
            state_file=state_file,
        )
        await broker1.connect()

        broker1.update_quote(
            Quote(symbol="NVDA", bid=899.90, ask=900.10, last=900.0, volume=200)
        )

        order = Order(
            symbol="NVDA", action=Action.BUY,
            instrument=Instrument.STOCK,
            order_type=OrderType.MARKET, quantity=10,
            stop_loss=880.0, take_profit=930.0,
        )
        result = await broker1.place_order(order)
        assert result.status == OrderStatus.FILLED

        pending1 = broker1.get_pending_orders()
        assert len(pending1) == 2  # SL + TP

        # Explicitly persist including the bracket pending orders
        broker1._save_state()

        # Phase 2: Create a brand-new broker from the same state file
        broker2 = PaperBroker(
            initial_balance=100_000.0,
            slippage_bps=5,
            state_file=state_file,
        )

        # Positions restored
        assert "NVDA" in broker2._positions
        assert broker2._positions["NVDA"].quantity == 10

        # Pending orders restored
        pending2 = broker2.get_pending_orders()
        assert len(pending2) == 2

        sl_orders = [o for o in pending2 if o.stop_price is not None]
        tp_orders = [o for o in pending2 if o.limit_price is not None]
        assert len(sl_orders) == 1
        assert len(tp_orders) == 1
        assert sl_orders[0].stop_price == 880.0
        assert tp_orders[0].limit_price == 930.0

        # Phase 3: Verify the restored SL actually triggers
        broker2.update_quote(
            Quote(symbol="NVDA", bid=875.0, ask=875.20, last=875.0, volume=200)
        )
        filled = broker2.check_pending_orders()
        assert len(filled) >= 1
        assert filled[0].status == OrderStatus.FILLED


# ================================================================== #
# Bug #8: Training Wheels
# ================================================================== #

class TestTrainingWheels:
    """Training wheels mode for first N live trades."""

    async def test_training_wheels_logs_warning(self, caplog):
        """When training wheels active, log contains training wheels message."""
        held = PositionInfo(
            symbol="AAPL",
            instrument=Instrument.STOCK,
            quantity=100,
            avg_cost=190.0,
            market_value=19500.0,
            unrealized_pnl=500.0,
        )
        broker = _mock_broker(buying_power=100_000.0, positions=[held])
        mgr = _order_manager(
            broker,
            mode="live",
            training_wheels=True,
            training_wheel_count=10,
        )

        assert mgr.training_wheels_active is True

        signal = _make_signal(action=Action.BUY, position_size=10, entry_price=195.0)

        with caplog.at_level(logging.WARNING, logger="mrmrktkt.execution.manager"):
            await mgr.execute_signal(signal)

        assert any("TRAINING WHEELS" in record.message for record in caplog.records)

    async def test_training_wheels_counter_increments(self):
        """After a fill, the live trades counter increases."""
        broker = _mock_broker(buying_power=100_000.0)
        mgr = _order_manager(
            broker,
            mode="live",
            training_wheels=True,
            training_wheel_count=5,
        )

        assert mgr._live_trades_executed == 0

        signal = _make_signal(action=Action.BUY, position_size=10, entry_price=50.0)
        result = await mgr.execute_signal(signal)

        assert result is not None
        assert result.status == OrderStatus.FILLED
        assert mgr._live_trades_executed == 1
        assert mgr.training_wheel_trades_remaining == 4

    async def test_training_wheels_graduates(self):
        """After N fills, training_wheels_active becomes False."""
        n = 3
        broker = _mock_broker(buying_power=1_000_000.0)
        mgr = _order_manager(
            broker,
            mode="live",
            training_wheels=True,
            training_wheel_count=n,
        )

        assert mgr.training_wheels_active is True

        for i in range(n):
            signal = _make_signal(
                action=Action.BUY,
                position_size=1,
                entry_price=10.0,
            )
            await mgr.execute_signal(signal)

        assert mgr._live_trades_executed == n
        assert mgr.training_wheels_active is False
        assert mgr.training_wheel_trades_remaining == 0

    async def test_training_wheels_inactive_in_paper_mode(self):
        """Training wheels are NOT active in paper mode, even if configured."""
        broker = _mock_broker()
        mgr = _order_manager(
            broker,
            mode="paper",
            training_wheels=True,
            training_wheel_count=10,
        )

        assert mgr.training_wheels_active is False
