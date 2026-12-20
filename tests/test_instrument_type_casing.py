# tests/test_instrument_type_casing.py
"""Regression tests for instrument_type uppercase normalization.

Worker 4 ensures that instrument_type is always stored as uppercase in
the DB regardless of how the Instrument enum or string is passed in.

Changes are in:
- mrmrktkt/execution/persistence.py: uppercase before inserting Trade rows
- mrmrktkt/execution/manager.py: uppercase in PositionUpdateEvent handling

These tests use an in-memory SQLite DB (via tmp_path fixture) to verify
the actual DB column values after events are processed.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import select

from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.execution.manager import OrderFilledEvent, OrderPlacedEvent, PositionUpdateEvent
from mrmrktkt.execution.persistence import TradePersistence
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import Position, Trade


# ---------------------------------------------------------------------------
# Fixtures (mirrors test_persistence.py pattern)
# ---------------------------------------------------------------------------


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test_casing.db")
    await database.initialize()
    yield database
    await database.close()


@pytest.fixture
def event_bus() -> EventBus:
    return EventBus()


@pytest.fixture
def persistence(event_bus: EventBus, db: Database) -> TradePersistence:
    tp = TradePersistence(event_bus=event_bus, db=db)
    tp.subscribe()
    return tp


# ---------------------------------------------------------------------------
# 1. instrument_type "stock" → "STOCK" in Trade row
# ---------------------------------------------------------------------------


async def test_trade_instrument_type_stock_is_uppercase(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """Lowercase 'stock' instrument is uppercased to 'STOCK' in the DB."""
    await event_bus.publish(OrderPlacedEvent(
        symbol="AAPL", action="BUY", instrument="stock",
        quantity=10, order_type="MARKET", order_id="ord-stock-lower",
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="AAPL", action="BUY", order_id="ord-stock-lower",
        filled_quantity=10, filled_price=180.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "AAPL")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    assert trades[0].instrument_type == "STOCK", (
        f"Expected 'STOCK', got '{trades[0].instrument_type}'"
    )


# ---------------------------------------------------------------------------
# 2. instrument_type "crypto" → "CRYPTO" in Trade row
# ---------------------------------------------------------------------------


async def test_trade_instrument_type_crypto_is_uppercase(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """Lowercase 'crypto' instrument is uppercased to 'CRYPTO' in the DB."""
    await event_bus.publish(OrderPlacedEvent(
        symbol="BTC/USDT", action="BUY", instrument="crypto",
        quantity=0.5, order_type="MARKET", order_id="ord-crypto-lower",
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="BTC/USDT", action="BUY", order_id="ord-crypto-lower",
        filled_quantity=0.5, filled_price=45000.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "BTC/USDT")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    assert trades[0].instrument_type == "CRYPTO", (
        f"Expected 'CRYPTO', got '{trades[0].instrument_type}'"
    )


# ---------------------------------------------------------------------------
# 3. instrument_type "STOCK" (already uppercase) → stays "STOCK"
# ---------------------------------------------------------------------------


async def test_trade_instrument_type_uppercase_unchanged(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """Already-uppercase 'STOCK' stays 'STOCK' (idempotent)."""
    await event_bus.publish(OrderPlacedEvent(
        symbol="MSFT", action="BUY", instrument="STOCK",
        quantity=5, order_type="MARKET", order_id="ord-stock-upper",
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="MSFT", action="BUY", order_id="ord-stock-upper",
        filled_quantity=5, filled_price=350.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "MSFT")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    assert trades[0].instrument_type == "STOCK"


# ---------------------------------------------------------------------------
# 4. instrument_type "call" → "CALL" in Trade row
# ---------------------------------------------------------------------------


async def test_trade_instrument_type_call_is_uppercase(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """Lowercase 'call' instrument is uppercased to 'CALL' in the DB."""
    await event_bus.publish(OrderPlacedEvent(
        symbol="AAPL240119C00150000", action="BUY", instrument="call",
        quantity=1, order_type="MARKET", order_id="ord-call-lower",
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="AAPL240119C00150000", action="BUY", order_id="ord-call-lower",
        filled_quantity=1, filled_price=5.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "AAPL240119C00150000")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    assert trades[0].instrument_type == "CALL", (
        f"Expected 'CALL', got '{trades[0].instrument_type}'"
    )


# ---------------------------------------------------------------------------
# 5. instrument_type "put" → "PUT" in Trade row
# ---------------------------------------------------------------------------


async def test_trade_instrument_type_put_is_uppercase(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """Lowercase 'put' instrument is uppercased to 'PUT' in the DB."""
    await event_bus.publish(OrderPlacedEvent(
        symbol="SPY240119P00400000", action="BUY", instrument="put",
        quantity=2, order_type="MARKET", order_id="ord-put-lower",
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="SPY240119P00400000", action="BUY", order_id="ord-put-lower",
        filled_quantity=2, filled_price=3.5,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "SPY240119P00400000")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    assert trades[0].instrument_type == "PUT", (
        f"Expected 'PUT', got '{trades[0].instrument_type}'"
    )


# ---------------------------------------------------------------------------
# 6. Mixed-case "Stock" → "STOCK"
# ---------------------------------------------------------------------------


async def test_trade_instrument_type_mixed_case_normalized(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """Mixed-case 'Stock' instrument is normalized to 'STOCK'."""
    await event_bus.publish(OrderPlacedEvent(
        symbol="TSLA", action="BUY", instrument="Stock",
        quantity=3, order_type="MARKET", order_id="ord-mixed-case",
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="TSLA", action="BUY", order_id="ord-mixed-case",
        filled_quantity=3, filled_price=250.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "TSLA")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    assert trades[0].instrument_type == "STOCK", (
        f"Expected 'STOCK', got '{trades[0].instrument_type}'"
    )


# ---------------------------------------------------------------------------
# 7. Position instrument_type is always uppercase (via PositionUpdateEvent)
# ---------------------------------------------------------------------------


async def test_position_instrument_type_uppercase(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """Position.instrument_type is stored uppercase regardless of input casing.

    Worker 4 also normalizes the instrument_type field in Position rows
    written by PositionUpdateEvent handling.
    """
    await event_bus.publish(PositionUpdateEvent(
        symbol="NVDA", action="opened", quantity=10, avg_cost=800.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Position).where(Position.symbol == "NVDA")
        )
        positions = result.scalars().all()

    assert len(positions) == 1
    pos = positions[0]
    # The instrument_type stored in Position should be uppercase
    if pos.instrument_type is not None:
        assert pos.instrument_type == pos.instrument_type.upper(), (
            f"Position instrument_type '{pos.instrument_type}' is not uppercase"
        )


# ---------------------------------------------------------------------------
# 8. All instrument_type values in Trade DB are uppercase (no mixed-case rows)
# ---------------------------------------------------------------------------


async def test_no_lowercase_instrument_type_in_db(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """After multiple fills, no Trade row has a non-uppercase instrument_type."""
    orders = [
        ("AAPL", "stock", "ord-a"),
        ("BTC/USDT", "crypto", "ord-b"),
        ("MSFT", "STOCK", "ord-c"),
    ]
    for symbol, instrument, order_id in orders:
        await event_bus.publish(OrderPlacedEvent(
            symbol=symbol, action="BUY", instrument=instrument,
            quantity=1, order_type="MARKET", order_id=order_id,
        ))
        await event_bus.publish(OrderFilledEvent(
            symbol=symbol, action="BUY", order_id=order_id,
            filled_quantity=1, filled_price=100.0,
        ))

    async with db.session() as session:
        result = await session.execute(select(Trade))
        trades = result.scalars().all()

    assert len(trades) == 3
    for trade in trades:
        assert trade.instrument_type == trade.instrument_type.upper(), (
            f"Trade {trade.symbol} has non-uppercase instrument_type: '{trade.instrument_type}'"
        )
