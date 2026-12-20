"""Tests for the trailing stop ratchet system.

Covers:
- RiskConfig default and custom values for ratchet fields
- AlpacaBroker.ratchet_trailing_stops() logic (mocked Alpaca client)
- TradingEngine._seed_trailing_state() seeding and cleanup

All tests mock the alpaca-py SDK; no real API credentials or network
access are required.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_position(symbol: str, qty: float, avg_entry: float, current_price: float) -> MagicMock:
    """Return a MagicMock mimicking an Alpaca position object."""
    pos = MagicMock()
    pos.symbol = symbol
    pos.qty = str(qty)
    pos.avg_entry_price = str(avg_entry)
    pos.current_price = str(current_price)
    return pos


def _make_alpaca_order(
    symbol: str,
    order_type: str,
    side: str,
    stop_price: float | None = None,
    limit_price: float | None = None,
    order_id: str = "order-001",
    status_value: str = "new",
) -> MagicMock:
    """Return a MagicMock mimicking an Alpaca order object."""
    order = MagicMock()
    order.symbol = symbol
    order.id = order_id
    order.type = MagicMock()
    order.type.value = order_type
    order.side = MagicMock()
    order.side.value = side
    order.stop_price = stop_price
    order.limit_price = limit_price
    order.status = MagicMock()
    order.status.value = status_value
    # Default to no nested legs so the flatten helper short-circuits.
    order.legs = None
    return order


def _make_oco_parent_with_legs(
    symbol: str,
    sl_price: float,
    tp_price: float,
    parent_id: str = "oco-parent",
) -> MagicMock:
    """Return a MagicMock OCO parent order with two child legs (SL + TP).

    Mirrors the shape Alpaca returns when ``nested=True`` is passed to
    ``GetOrdersRequest``: the parent has type=limit / side=sell / no
    stop_price, and the SL leg lives under ``parent.legs``.
    """
    parent = _make_alpaca_order(
        symbol, "limit", "sell",
        stop_price=None, limit_price=tp_price,
        order_id=f"{parent_id}-parent",
    )
    sl_leg = _make_alpaca_order(
        symbol, "stop", "sell",
        stop_price=sl_price, limit_price=None,
        order_id=f"{parent_id}-sl",
    )
    tp_leg = _make_alpaca_order(
        symbol, "limit", "sell",
        stop_price=None, limit_price=tp_price,
        order_id=f"{parent_id}-tp",
    )
    parent.legs = [sl_leg, tp_leg]
    return parent


def _build_broker(client_instance: MagicMock) -> "AlpacaBroker":  # type: ignore[name-defined]
    """Build an AlpacaBroker with a patched SDK client."""
    with (
        patch("alpaca.trading.client.TradingClient", return_value=client_instance),
        patch("mrmrktkt.execution.alpaca._alpaca_available", return_value=True),
    ):
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415

        broker = AlpacaBroker(api_key="test-key", api_secret="test-secret", paper=True)
        broker._client = client_instance
        broker._connected = True
    return broker


# ---------------------------------------------------------------------------
# asyncio.to_thread / wait_for passthrough (autouse for all tests)
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
async def mock_async_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make asyncio.to_thread and wait_for run synchronously."""

    async def _direct_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    async def _direct_wait_for(coro, *, timeout=None):
        return await coro

    monkeypatch.setattr(asyncio, "to_thread", _direct_to_thread)
    monkeypatch.setattr(asyncio, "wait_for", _direct_wait_for)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def alpaca_client() -> MagicMock:
    """Bare Alpaca client mock; configure per-test."""
    return MagicMock()


@pytest.fixture
def broker(alpaca_client: MagicMock) -> "AlpacaBroker":  # type: ignore[name-defined]
    return _build_broker(alpaca_client)


# ---------------------------------------------------------------------------
# Config Tests
# ---------------------------------------------------------------------------


class TestTrailingRatchetConfig:
    """RiskConfig ratchet fields have correct defaults and accept overrides."""

    def test_trailing_ratchet_config_defaults(self) -> None:
        """Verify every ratchet default matches the documented spec."""
        from mrmrktkt.core.config import RiskConfig

        cfg = RiskConfig()
        assert cfg.trailing_ratchet_enabled is False
        assert cfg.trailing_ratchet_atr_multiplier == 1.5
        assert cfg.trailing_ratchet_reward_ratio == 2.0
        assert cfg.trailing_ratchet_min_profit_pct == 1.0

    def test_trailing_ratchet_config_from_yaml(self) -> None:
        """Custom values round-trip correctly through Pydantic."""
        from mrmrktkt.core.config import RiskConfig

        cfg = RiskConfig(
            trailing_ratchet_enabled=False,
            trailing_ratchet_atr_multiplier=2.5,
            trailing_ratchet_reward_ratio=3.0,
            trailing_ratchet_min_profit_pct=2.0,
        )
        assert cfg.trailing_ratchet_enabled is False
        assert cfg.trailing_ratchet_atr_multiplier == 2.5
        assert cfg.trailing_ratchet_reward_ratio == 3.0
        assert cfg.trailing_ratchet_min_profit_pct == 2.0


# ---------------------------------------------------------------------------
# Ratchet Logic Tests
# ---------------------------------------------------------------------------


class TestRatchetTrailingStops:
    """AlpacaBroker.ratchet_trailing_stops() core decision logic."""

    def _setup_client(
        self,
        client: MagicMock,
        positions: list,
        orders: list,
    ) -> None:
        """Wire get_all_positions and get_orders return values."""
        client.get_all_positions.return_value = positions
        client.get_orders.return_value = orders

    async def test_ratchet_skips_unprofitable_position(
        self, broker, alpaca_client: MagicMock
    ) -> None:
        """A position below min_profit_pct should not trigger any ratchet."""
        pos = _make_position("MSFT", 10, 300.00, 302.00)  # +0.67% — below 1%
        stop = _make_alpaca_order("MSFT", "stop", "sell", stop_price=290.00)
        self._setup_client(alpaca_client, [pos], [stop])

        highest = {"MSFT": 302.00}
        trailing = {"MSFT": 5.0}

        actions = await broker.ratchet_trailing_stops(
            highest, trailing, atr_multiplier=1.5, min_profit_pct=1.0
        )

        assert actions == []
        alpaca_client.cancel_order_by_id.assert_not_called()
        alpaca_client.submit_order.assert_not_called()

    async def test_ratchet_raises_sl_for_profitable_position(
        self, broker, alpaca_client: MagicMock
    ) -> None:
        """A position above the profit threshold should get a higher SL/TP."""
        # +2% profit — clearly above the 1% threshold
        pos = _make_position("AAPL", 10, 150.00, 153.00)
        stop = _make_alpaca_order(
            "AAPL", "stop", "sell", stop_price=140.00, order_id="stop-001"
        )
        # Simulate cancel-confirm: first call returns status "canceled"
        cancelled_order = MagicMock()
        cancelled_order.status = "canceled"
        alpaca_client.get_order_by_id.return_value = cancelled_order

        self._setup_client(alpaca_client, [pos], [stop])

        highest = {"AAPL": 153.00}
        trailing = {"AAPL": 3.0}

        actions = await broker.ratchet_trailing_stops(
            highest, trailing, atr_multiplier=1.5, min_profit_pct=1.0
        )

        assert len(actions) == 1
        result = actions[0]
        assert result["symbol"] == "AAPL"
        assert result["action"] == "ratcheted"
        # Profit is exactly +2.0% so the entry floor applies:
        #   raw new_sl = 153.00 - (3.0 * 1.5) = 148.50
        #   floor      = 150.00 * 1.001       = 150.15
        #   new_sl     = max(148.50, 150.15)   = 150.15
        assert result["new_sl"] == pytest.approx(150.15, abs=0.01)
        assert result["old_sl"] == pytest.approx(140.00, abs=0.01)
        alpaca_client.submit_order.assert_called_once()

    async def test_ratchet_only_moves_sl_upward(
        self, broker, alpaca_client: MagicMock
    ) -> None:
        """If the calculated new_sl is not higher than current_sl, skip."""
        # Position is profitable (+2%), but highest_price is low enough that
        # new_sl would be BELOW the already-tight current stop.
        pos = _make_position("NVDA", 5, 500.00, 510.00)  # +2%
        # current stop at 509.00 — already very tight
        stop = _make_alpaca_order(
            "NVDA", "stop", "sell", stop_price=509.00, order_id="stop-002"
        )
        self._setup_client(alpaca_client, [pos], [stop])

        # new_sl = 510.00 - (1.0 * 1.5) = 508.50 < 509.00 (current) → no ratchet
        highest = {"NVDA": 510.00}
        trailing = {"NVDA": 1.0}

        actions = await broker.ratchet_trailing_stops(
            highest, trailing, atr_multiplier=1.5, min_profit_pct=1.0
        )

        assert actions == []
        alpaca_client.cancel_order_by_id.assert_not_called()

    async def test_ratchet_updates_highest_price(
        self, broker, alpaca_client: MagicMock
    ) -> None:
        """highest_prices dict is updated in-place when current_price exceeds stored high."""
        pos = _make_position("TSLA", 2, 200.00, 215.00)  # current price beats stored high
        # Low stop so ratchet doesn't fire (below 1% profit threshold by stored high)
        # Actually profit is +7.5% so we need a stop to exist
        stop = _make_alpaca_order(
            "TSLA", "stop", "sell", stop_price=190.00, order_id="stop-003"
        )
        cancelled_order = MagicMock()
        cancelled_order.status = "canceled"
        alpaca_client.get_order_by_id.return_value = cancelled_order

        self._setup_client(alpaca_client, [pos], [stop])

        # Stored high is stale — current price (215) exceeds it (210)
        highest = {"TSLA": 210.00}
        trailing = {"TSLA": 3.0}

        await broker.ratchet_trailing_stops(
            highest, trailing, atr_multiplier=1.5, min_profit_pct=1.0
        )

        # highest_prices should be updated to 215.00 in-place
        assert highest["TSLA"] == pytest.approx(215.00, abs=0.01)

    async def test_ratchet_floors_sl_at_entry_when_very_profitable(
        self, broker, alpaca_client: MagicMock
    ) -> None:
        """At >=2% profit, SL must never be placed below entry price."""
        # +5% profit, large ATR that would put new_sl below entry
        pos = _make_position("GOOG", 1, 100.00, 105.00)
        stop = _make_alpaca_order(
            "GOOG", "stop", "sell", stop_price=85.00, order_id="stop-004"
        )
        cancelled_order = MagicMock()
        cancelled_order.status = "canceled"
        alpaca_client.get_order_by_id.return_value = cancelled_order

        self._setup_client(alpaca_client, [pos], [stop])

        # ATR=20 → trail_distance=30 → raw new_sl = 105.00 - 30 = 75 < entry(100)
        # Floor kicks in: new_sl should be max(75, 100.10)
        highest = {"GOOG": 105.00}
        trailing = {"GOOG": 20.0}

        actions = await broker.ratchet_trailing_stops(
            highest, trailing, atr_multiplier=1.5, min_profit_pct=1.0
        )

        # new_sl = max(75.00, 100.10) = 100.10 — and 100.10 > 85.00 (current) → ratchet fires
        assert len(actions) == 1
        result = actions[0]
        assert result["action"] == "ratcheted"
        # Floor: entry * 1.001 = 100.10
        assert result["new_sl"] >= 100.10

    async def test_ratchet_skips_when_no_atr_data(
        self, broker, alpaca_client: MagicMock
    ) -> None:
        """Positions without a trailing_atr entry should be silently skipped."""
        pos = _make_position("META", 3, 400.00, 420.00)  # +5%, should ratchet
        stop = _make_alpaca_order(
            "META", "stop", "sell", stop_price=380.00
        )
        self._setup_client(alpaca_client, [pos], [stop])

        # No ATR data for META
        highest = {"META": 420.00}
        trailing: dict = {}

        actions = await broker.ratchet_trailing_stops(
            highest, trailing, atr_multiplier=1.5, min_profit_pct=1.0
        )

        assert actions == []
        alpaca_client.cancel_order_by_id.assert_not_called()

    async def test_ratchet_cancel_verify_timeout_skips_oco(
        self, broker, alpaca_client: MagicMock
    ) -> None:
        """If cancel verification never confirms, the OCO must not be placed."""
        pos = _make_position("AMZN", 2, 180.00, 185.00)  # +2.78%
        stop = _make_alpaca_order(
            "AMZN", "stop", "sell", stop_price=170.00, order_id="stop-005"
        )
        # get_order_by_id always returns a non-cancelled status so polling never confirms
        unconfirmed = MagicMock()
        unconfirmed.status = "new"  # never contains "cancel"
        alpaca_client.get_order_by_id.return_value = unconfirmed

        self._setup_client(alpaca_client, [pos], [stop])

        highest = {"AMZN": 185.00}
        trailing = {"AMZN": 2.0}

        # Patch asyncio.sleep to avoid real delays in the polling loop
        async def _instant_sleep(_):
            pass

        with patch("asyncio.sleep", _instant_sleep):
            actions = await broker.ratchet_trailing_stops(
                highest, trailing, atr_multiplier=1.5, min_profit_pct=1.0
            )

        assert len(actions) == 1
        result = actions[0]
        assert result["symbol"] == "AMZN"
        assert result["action"] == "oco_skipped"
        alpaca_client.submit_order.assert_not_called()

    async def test_ratchet_passes_nested_true_to_get_orders(
        self, broker, alpaca_client: MagicMock
    ) -> None:
        """The ratchet MUST request nested orders so OCO/bracket child legs
        (the actual SL stop orders) are visible. Without nested=True the
        parent reports type=limit and the SL leg is invisible — silently
        breaking the ratchet for every Alpaca position."""
        pos = _make_position("AAPL", 10, 150.00, 153.00)
        stop = _make_alpaca_order("AAPL", "stop", "sell", stop_price=140.00)
        self._setup_client(alpaca_client, [pos], [stop])
        cancelled = MagicMock(); cancelled.status = "canceled"
        alpaca_client.get_order_by_id.return_value = cancelled

        await broker.ratchet_trailing_stops(
            {"AAPL": 153.00}, {"AAPL": 5.0},
            atr_multiplier=1.5, min_profit_pct=1.0,
        )

        # Inspect the GetOrdersRequest passed to get_orders
        get_orders_calls = alpaca_client.get_orders.call_args_list
        assert get_orders_calls, "get_orders must be invoked"
        request = get_orders_calls[-1].kwargs.get("filter") or get_orders_calls[-1].args[0]
        assert getattr(request, "nested", False) is True, (
            "ratchet_trailing_stops must pass nested=True to GetOrdersRequest"
        )

    async def test_ratchet_walks_oco_parent_legs(
        self, broker, alpaca_client: MagicMock
    ) -> None:
        """When Alpaca returns an OCO parent with legs (the production shape
        for OCO orders placed via ensure_bracket_protection), the ratchet
        must inspect the SL leg's stop_price — not skip the position."""
        pos = _make_position("GOOGL", 10, 300.00, 345.00)  # +15% — definitely ratchets
        oco_parent = _make_oco_parent_with_legs(
            "GOOGL", sl_price=285.00, tp_price=330.00, parent_id="oco-googl"
        )
        # Production: only the parent appears at top level; legs are nested.
        self._setup_client(alpaca_client, [pos], [oco_parent])
        cancelled = MagicMock(); cancelled.status = "canceled"
        alpaca_client.get_order_by_id.return_value = cancelled

        actions = await broker.ratchet_trailing_stops(
            {"GOOGL": 345.00}, {"GOOGL": 10.0},
            atr_multiplier=1.5, min_profit_pct=1.0,
        )

        # SL must be raised (current_sl=$285 → new_sl > $285)
        ratcheted = [a for a in actions if a.get("action") == "ratcheted"]
        assert len(ratcheted) == 1, f"expected one ratchet action, got: {actions}"
        assert ratcheted[0]["symbol"] == "GOOGL"
        assert ratcheted[0]["old_sl"] == 285.00
        assert ratcheted[0]["new_sl"] > 285.00


# ---------------------------------------------------------------------------
# Seeding Tests (TradingEngine._seed_trailing_state)
# ---------------------------------------------------------------------------


def _make_engine() -> "TradingEngine":  # type: ignore[name-defined]
    """Build a TradingEngine with a minimal mock bootstrap."""
    from unittest.mock import MagicMock
    from mrmrktkt.core.trading_engine import TradingEngine

    bootstrap = MagicMock()
    bootstrap.data_dir = MagicMock()
    bootstrap.data_dir.__truediv__ = lambda self, other: MagicMock(
        exists=lambda: False,
        read_text=lambda: "",
    )
    # Provide a sensible atr_sl_multiplier so _seed_trailing_state can derive ATR
    bootstrap.config.timeframe.risk.atr_sl_multiplier = 2.0

    engine = TradingEngine(bootstrap)
    return engine


def _make_position_info(
    symbol: str,
    avg_cost: float,
    quantity: float = 10.0,
    market_value: float | None = None,
) -> MagicMock:
    """Return a MagicMock mimicking a PositionInfo object."""
    pos = MagicMock()
    pos.symbol = symbol
    pos.avg_cost = avg_cost
    pos.quantity = quantity
    pos.market_value = market_value if market_value is not None else avg_cost * quantity
    return pos


def _make_internal_order(symbol: str, stop_price: float) -> MagicMock:
    """Return a MagicMock mimicking an internal Order with action=SELL."""
    from mrmrktkt.strategy.signals import Action

    order = MagicMock()
    order.symbol = symbol
    order.stop_price = stop_price
    order.action = Action.SELL
    return order


class TestSeedTrailingState:
    """TradingEngine._seed_trailing_state() seeding and cleanup logic."""

    async def test_seed_trailing_state_new_position(self) -> None:
        """New positions should get highest_price and trailing_atr seeded."""
        engine = _make_engine()

        pos = _make_position_info("AAPL", avg_cost=150.00, quantity=10, market_value=1520.00)
        sl_order = _make_internal_order("AAPL", stop_price=144.00)

        broker_mock = engine._b.broker
        broker_mock.get_pending_orders.return_value = [sl_order]

        await engine._seed_trailing_state([pos])

        # highest_price should be seeded (current_price=152 vs avg_cost=150 → 152)
        assert "AAPL" in engine._highest_prices
        assert engine._highest_prices["AAPL"] >= 150.00

        # trailing_atr = sl_distance / 2.0 = (150 - 144) / 2 = 3.0
        assert "AAPL" in engine._trailing_atrs
        assert engine._trailing_atrs["AAPL"] == pytest.approx(3.0, abs=0.01)

    async def test_seed_trailing_state_cleans_closed(self) -> None:
        """Symbols no longer in positions should be removed from tracking dicts."""
        engine = _make_engine()

        # Pre-populate with a symbol that is no longer held
        engine._highest_prices["GONE"] = 500.00
        engine._trailing_atrs["GONE"] = 5.0

        broker_mock = engine._b.broker
        broker_mock.get_pending_orders.return_value = []

        # No positions passed — GONE should be cleaned up
        await engine._seed_trailing_state([])

        assert "GONE" not in engine._highest_prices
        assert "GONE" not in engine._trailing_atrs

    async def test_seed_trailing_state_does_not_overwrite_existing(self) -> None:
        """Symbols already in tracking dicts should not have their state overwritten."""
        engine = _make_engine()

        # Already tracked with a higher high-water mark
        engine._highest_prices["MSFT"] = 320.00
        engine._trailing_atrs["MSFT"] = 4.0

        pos = _make_position_info("MSFT", avg_cost=300.00, quantity=5, market_value=1550.00)
        broker_mock = engine._b.broker
        broker_mock.get_pending_orders.return_value = []

        await engine._seed_trailing_state([pos])

        # Values should be unchanged — no new_symbols to seed
        assert engine._highest_prices["MSFT"] == pytest.approx(320.00, abs=0.01)
        assert engine._trailing_atrs["MSFT"] == pytest.approx(4.0, abs=0.01)

    async def test_seed_trailing_state_no_atr_when_no_sl_order(self) -> None:
        """Without a matching SL order, trailing_atr should NOT be seeded."""
        engine = _make_engine()

        pos = _make_position_info("NFLX", avg_cost=600.00, quantity=2, market_value=1220.00)
        broker_mock = engine._b.broker
        broker_mock.get_pending_orders.return_value = []  # No SL orders

        await engine._seed_trailing_state([pos])

        # highest_price IS seeded (we always track the high), but no ATR without SL
        assert "NFLX" in engine._highest_prices
        assert "NFLX" not in engine._trailing_atrs

    async def test_seed_trailing_state_retries_atr_on_next_cycle(self) -> None:
        """A symbol already in highest_prices but missing trailing_atr should
        retry ATR extraction every cycle until the SL leg becomes visible.

        Reproduces the production race: a new BUY fills at market open, the
        bracket OCO child legs haven't activated yet at Alpaca, so the first
        seed call adds the symbol to highest_prices but cannot derive an ATR.
        Without retry the symbol is stuck forever and the ratchet skips it
        on every cycle with "no seed data (atr=False, hp=True)".
        """
        engine = _make_engine()
        pos = _make_position_info("AVGO", avg_cost=415.00, quantity=10, market_value=4180.00)
        broker_mock = engine._b.broker

        # Cycle 1: SL leg not visible yet (Alpaca hasn't activated children)
        broker_mock.get_pending_orders.return_value = []
        await engine._seed_trailing_state([pos])

        assert "AVGO" in engine._highest_prices, "highest_price must be seeded"
        assert "AVGO" not in engine._trailing_atrs, "no ATR yet (no SL order)"
        first_high = engine._highest_prices["AVGO"]

        # Cycle 2: now Alpaca has surfaced the SL child leg
        sl_order = _make_internal_order("AVGO", stop_price=400.00)
        broker_mock.get_pending_orders.return_value = [sl_order]
        await engine._seed_trailing_state([pos])

        # Retry path must populate trailing_atr WITHOUT resetting highest_price
        assert "AVGO" in engine._trailing_atrs, "ATR must be backfilled on retry"
        assert engine._trailing_atrs["AVGO"] == pytest.approx(
            (415.00 - 400.00) / 2.0, abs=0.01
        )
        assert engine._highest_prices["AVGO"] == pytest.approx(first_high, abs=0.01), (
            "highest_price must NOT be overwritten on the ATR-retry path"
        )
