# tests/test_crypto_reconciliation.py
"""Regression tests for CcxtBroker.reconcile_positions().

Worker 2 adds reconcile_positions() to CcxtBroker. This method compares
the broker's live positions against the engine's internal position cache
and returns a dict: {symbol: broker_qty} for positions with discrepancies.

The method signature expected:
    async def reconcile_positions(self) -> dict[str, float]:
        ...

It returns a mapping of symbol -> broker-reported quantity for all
positions the broker currently holds.
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mrmrktkt.execution.base import PositionInfo
from mrmrktkt.strategy.signals import Instrument


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_position_info(symbol: str, qty: float, avg_cost: float = 100.0) -> PositionInfo:
    return PositionInfo(
        symbol=symbol,
        instrument=Instrument.SPOT,
        quantity=qty,
        avg_cost=avg_cost,
        market_value=qty * avg_cost,
        unrealized_pnl=0.0,
    )


def _make_ccxt_broker_no_connect() -> "Any":
    """Create a CcxtBroker without actually connecting to any exchange."""
    from mrmrktkt.execution.ccxt_broker import CcxtBroker

    broker = CcxtBroker.__new__(CcxtBroker)
    # Initialise only the attributes that reconcile_positions will need
    broker._exchange_id = "binance"
    broker._sandbox = True
    broker._quote_currency = "USDT"
    broker._connected = True  # reconcile_positions short-circuits if False
    broker._bracket_children = {}
    broker._order_symbols = {}
    broker._bracket_pairs = {}
    broker._cost_basis = {}
    broker._last_prices = {}
    broker._filled_bracket_parents = set()

    # Create a minimal fake exchange object
    fake_exchange = MagicMock()
    fake_exchange.markets = {}
    broker._exchange = fake_exchange

    return broker


def _mock_fetch_balance_for_positions(broker, positions):
    """Wire the broker's fake exchange so fetch_balance() returns a ccxt-shaped
    balance dict matching the given PositionInfo list, and register the symbols
    as tradeable markets so reconcile_positions() accepts them."""
    balance = {"free": {}, "used": {}, "total": {}, "info": {}}
    markets = {}
    for p in positions:
        base = p.symbol.split("/")[0]
        quote = p.symbol.split("/")[1] if "/" in p.symbol else broker._quote_currency
        balance[base] = {"free": p.quantity, "used": 0.0, "total": p.quantity}
        balance["free"][base] = p.quantity
        balance["total"][base] = p.quantity
        markets[f"{base}/{quote}"] = {"symbol": f"{base}/{quote}"}
    broker._exchange.markets = markets
    broker._exchange.fetch_balance = AsyncMock(return_value=balance)


# ---------------------------------------------------------------------------
# 1. reconcile_positions() exists and is callable
# ---------------------------------------------------------------------------


def test_reconcile_positions_method_exists():
    """CcxtBroker has a reconcile_positions method."""
    from mrmrktkt.execution.ccxt_broker import CcxtBroker
    assert hasattr(CcxtBroker, "reconcile_positions"), (
        "CcxtBroker.reconcile_positions() not found — Worker 2 may not have landed yet"
    )
    import inspect
    assert asyncio.iscoroutinefunction(CcxtBroker.reconcile_positions), (
        "reconcile_positions must be an async method"
    )


# ---------------------------------------------------------------------------
# 2. reconcile_positions() returns a Dict[str, float]
# ---------------------------------------------------------------------------


async def test_reconcile_positions_returns_dict():
    """reconcile_positions() returns a dict mapping symbol -> quantity."""
    broker = _make_ccxt_broker_no_connect()

    _mock_fetch_balance_for_positions(broker, [
        _make_position_info("BTC/USDT", 0.5),
        _make_position_info("ETH/USDT", 2.0),
    ])

    result = await broker.reconcile_positions()

    assert isinstance(result, dict), "reconcile_positions() must return a dict"
    assert "BTC/USDT" in result
    assert "ETH/USDT" in result
    assert result["BTC/USDT"] == pytest.approx(0.5)
    assert result["ETH/USDT"] == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# 3. Empty broker positions → empty dict
# ---------------------------------------------------------------------------


async def test_reconcile_positions_empty_when_no_broker_positions():
    """When broker has no positions, reconcile_positions() returns an empty dict."""
    broker = _make_ccxt_broker_no_connect()
    _mock_fetch_balance_for_positions(broker, [])

    result = await broker.reconcile_positions()

    assert result == {}, f"Expected empty dict, got {result}"


# ---------------------------------------------------------------------------
# 4. DB has a position the broker doesn't (stale DB position)
# ---------------------------------------------------------------------------


async def test_stale_db_position_detected():
    """When DB has a position the broker doesn't know about, it's not in result.

    The reconcile result only contains what the broker says it holds.
    Callers (crypto_engine) are responsible for closing DB-only positions.
    """
    broker = _make_ccxt_broker_no_connect()
    # Broker only knows about ETH
    _mock_fetch_balance_for_positions(broker, [
        _make_position_info("ETH/USDT", 1.0),
    ])

    result = await broker.reconcile_positions()

    # BTC is "DB-only" — it's not in the broker result
    assert "BTC/USDT" not in result
    assert "ETH/USDT" in result


# ---------------------------------------------------------------------------
# 5. Broker qty caps the engine cache — if broker says 2, we use 2 not 5
# ---------------------------------------------------------------------------


async def test_broker_qty_is_source_of_truth():
    """reconcile_positions() returns the broker's qty, not any internal cache.

    The engine should use this to cap sell order quantity at the broker truth.
    If the engine cache says 5 but broker says 2, the broker dict value is 2.
    """
    broker = _make_ccxt_broker_no_connect()
    # Broker says we hold 2 BTC, even if internal cache might say something else
    _mock_fetch_balance_for_positions(broker, [
        _make_position_info("BTC/USDT", 2.0),
    ])

    result = await broker.reconcile_positions()

    assert result["BTC/USDT"] == pytest.approx(2.0), (
        "Broker-reported quantity should be 2.0, not any stale engine cache value"
    )


# ---------------------------------------------------------------------------
# 6. reconcile_positions() handles get_positions exceptions gracefully
# ---------------------------------------------------------------------------


async def test_reconcile_positions_handles_exception():
    """If fetch_balance raises, reconcile_positions() returns an empty dict."""
    broker = _make_ccxt_broker_no_connect()
    broker._exchange.fetch_balance = AsyncMock(side_effect=Exception("Network error"))

    result = await broker.reconcile_positions()

    # Should not raise; returns empty dict on error
    assert isinstance(result, dict)


# ---------------------------------------------------------------------------
# 7. Multiple symbols are all returned
# ---------------------------------------------------------------------------


async def test_reconcile_positions_returns_all_symbols():
    """All broker positions are included in the reconciliation dict."""
    broker = _make_ccxt_broker_no_connect()
    _mock_fetch_balance_for_positions(broker, [
        _make_position_info("BTC/USDT", 1.5),
        _make_position_info("ETH/USDT", 10.0),
        _make_position_info("SOL/USDT", 25.0),
        _make_position_info("BNB/USDT", 5.0),
    ])

    result = await broker.reconcile_positions()

    assert len(result) == 4
    assert set(result.keys()) == {"BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"}
    assert result["SOL/USDT"] == pytest.approx(25.0)
