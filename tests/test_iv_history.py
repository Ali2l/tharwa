"""Tests for IV history storage and retrieval."""
import pytest
from pathlib import Path
from mrmrktkt.storage.database import Database


@pytest.fixture
async def db(tmp_path):
    """Create a fresh in-memory database."""
    db = Database(tmp_path / "test.db")
    await db.initialize()
    yield db
    await db.close()


@pytest.mark.asyncio
async def test_store_and_retrieve_iv(db):
    """Store IV snapshots and retrieve history."""
    await db.store_iv_snapshot("AAPL", "2026-01-01", 0.25)
    await db.store_iv_snapshot("AAPL", "2026-01-02", 0.30)
    await db.store_iv_snapshot("AAPL", "2026-01-03", 0.28)

    history = await db.get_iv_history("AAPL")
    assert len(history) == 3
    # Most recent first
    assert history[0] == 0.28
    assert history[1] == 0.30
    assert history[2] == 0.25


@pytest.mark.asyncio
async def test_upsert_same_date(db):
    """Storing IV for same symbol+date should update, not duplicate."""
    await db.store_iv_snapshot("AAPL", "2026-01-01", 0.25)
    await db.store_iv_snapshot("AAPL", "2026-01-01", 0.30)

    history = await db.get_iv_history("AAPL")
    assert len(history) == 1
    assert history[0] == 0.30


@pytest.mark.asyncio
async def test_separate_symbols(db):
    """Each symbol has independent IV history."""
    await db.store_iv_snapshot("AAPL", "2026-01-01", 0.25)
    await db.store_iv_snapshot("MSFT", "2026-01-01", 0.20)

    aapl = await db.get_iv_history("AAPL")
    msft = await db.get_iv_history("MSFT")
    assert len(aapl) == 1
    assert len(msft) == 1
    assert aapl[0] == 0.25
    assert msft[0] == 0.20


@pytest.mark.asyncio
async def test_history_limit(db):
    """Should return at most `days` entries."""
    for i in range(10):
        await db.store_iv_snapshot("AAPL", f"2026-01-{i+1:02d}", 0.20 + i * 0.01)

    history = await db.get_iv_history("AAPL", days=5)
    assert len(history) == 5


@pytest.mark.asyncio
async def test_empty_history(db):
    """No data returns empty list."""
    history = await db.get_iv_history("AAPL")
    assert history == []
