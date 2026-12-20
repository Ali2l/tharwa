import pytest
from pathlib import Path
from sqlalchemy import inspect, text

from mrmrktkt.storage.database import Database
from mrmrktkt.storage import models


async def test_database_creates_tables(tmp_data_dir: Path):
    db = Database(tmp_data_dir / "test.db")
    await db.initialize()

    async with db.session() as session:
        result = await session.execute(
            text("SELECT name FROM sqlite_master WHERE type='table'")
        )
        tables = {row[0] for row in result.fetchall()}

    expected_tables = {
        "trades", "signals", "analysis_snapshots", "halal_screening",
        "events", "positions", "daily_performance", "ohlcv_candles",
        "api_calls", "ai_decisions", "config_changes",
        "performance_snapshots", "system_log",
    }
    assert expected_tables.issubset(tables)
    await db.close()


async def test_database_wal_mode(tmp_data_dir: Path):
    db = Database(tmp_data_dir / "test.db")
    await db.initialize()

    async with db.session() as session:
        result = await session.execute(text("PRAGMA journal_mode"))
        mode = result.scalar()

    assert mode == "wal"
    await db.close()


async def test_insert_and_query_trade(tmp_data_dir: Path):
    db = Database(tmp_data_dir / "test.db")
    await db.initialize()

    async with db.session() as session:
        trade = models.Trade(
            symbol="AAPL",
            instrument_type="STOCK",
            action="BUY",
            quantity=50,
            entry_price=195.20,
            stop_loss=191.0,
            take_profit=203.0,
            status="open",
            strategy_name="momentum",
            conviction_score=0.68,
            entry_reason="Strong momentum + positive sentiment",
        )
        session.add(trade)
        await session.commit()

        result = await session.execute(
            text("SELECT symbol, quantity, entry_price FROM trades WHERE symbol = 'AAPL'")
        )
        row = result.fetchone()

    assert row is not None
    assert row[0] == "AAPL"
    assert row[1] == 50
    assert row[2] == 195.20
    await db.close()


async def test_insert_system_log(tmp_data_dir: Path):
    db = Database(tmp_data_dir / "test.db")
    await db.initialize()

    async with db.session() as session:
        log = models.SystemLog(
            level="INFO",
            component="core",
            message="System started",
        )
        session.add(log)
        await session.commit()

        result = await session.execute(
            text("SELECT level, component, message FROM system_log")
        )
        row = result.fetchone()

    assert row[0] == "INFO"
    assert row[1] == "core"
    assert row[2] == "System started"
    await db.close()
