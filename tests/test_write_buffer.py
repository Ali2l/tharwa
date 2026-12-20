"""Tests for in-memory write buffer with timed flush."""
import asyncio
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select, func

from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import OhlcvCandle, EventRecord, ApiCall
from mrmrktkt.storage.write_buffer import WriteBuffer, _MAX_BUFFER_SIZE


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "test_buffer.db")
    await database.initialize()
    yield database
    await database.close()


@pytest.fixture
def buffer(db):
    return WriteBuffer(db, flush_interval=5.0)


class TestBuffering:
    def test_buffer_candle(self, buffer):
        """Buffering a candle adds it to the internal list."""
        buffer.buffer_candle(OhlcvCandle(
            symbol="AAPL", timeframe="1m",
            timestamp=datetime.now(timezone.utc),
            open=100.0, high=101.0, low=99.0, close=100.5,
            volume=1000.0,
        ))
        assert buffer.pending_count == 1

    def test_buffer_event(self, buffer):
        """Buffering an event adds it to the internal list."""
        buffer.buffer_event(EventRecord(
            source="google_news",
            headline="Test headline",
            created_at=datetime.now(timezone.utc),
        ))
        assert buffer.pending_count == 1

    def test_buffer_api_call(self, buffer):
        """Buffering an API call adds it to the internal list."""
        buffer.buffer_api_call(ApiCall(
            service="yahoo",
            endpoint="/quote",
            status_code=200,
            latency_ms=45.2,
        ))
        assert buffer.pending_count == 1

    def test_multiple_buffers(self, buffer):
        """Multiple items accumulate."""
        for i in range(10):
            buffer.buffer_candle(OhlcvCandle(
                symbol="AAPL", timeframe="1m",
                timestamp=datetime.now(timezone.utc),
                open=100.0, high=101.0, low=99.0, close=100.5,
                volume=1000.0,
            ))
        assert buffer.pending_count == 10


class TestFlushing:
    async def test_flush_writes_to_db(self, db, buffer):
        """Flush writes all buffered items to the database."""
        base_ts = datetime.now(timezone.utc)
        for i in range(5):
            buffer.buffer_candle(OhlcvCandle(
                symbol="AAPL", timeframe="1m",
                timestamp=base_ts + timedelta(minutes=i),
                open=100.0, high=101.0, low=99.0, close=100.5,
                volume=1000.0,
            ))
        buffer.buffer_event(EventRecord(
            source="test", headline="Test",
        ))
        buffer.buffer_api_call(ApiCall(
            service="test", endpoint="/test", status_code=200,
            latency_ms=10.0,
        ))

        assert buffer.pending_count == 7

        await buffer.flush()

        assert buffer.pending_count == 0

        # Verify data in DB
        async with db.session() as session:
            candle_count = await session.execute(
                select(func.count(OhlcvCandle.id))
            )
            assert candle_count.scalar() == 5

            event_count = await session.execute(
                select(func.count(EventRecord.id))
            )
            assert event_count.scalar() == 1

            api_count = await session.execute(
                select(func.count(ApiCall.id))
            )
            assert api_count.scalar() == 1

    async def test_flush_empty_buffer(self, buffer):
        """Flushing an empty buffer is a no-op."""
        await buffer.flush()
        assert buffer.pending_count == 0

    async def test_flush_clears_buffer(self, db, buffer):
        """After flush, buffer is empty."""
        buffer.buffer_candle(OhlcvCandle(
            symbol="AAPL", timeframe="1m",
            timestamp=datetime.now(timezone.utc),
            open=100.0, high=101.0, low=99.0, close=100.5,
            volume=1000.0,
        ))
        await buffer.flush()
        assert buffer.pending_count == 0

        # Flushing again should be a no-op
        await buffer.flush()


class TestAutoFlush:
    async def test_auto_flush_runs_periodically(self, db):
        """Auto-flush flushes at the configured interval."""
        buf = WriteBuffer(db, flush_interval=0.1)  # 100ms for testing
        buf.buffer_candle(OhlcvCandle(
            symbol="AAPL", timeframe="1m",
            timestamp=datetime.now(timezone.utc),
            open=100.0, high=101.0, low=99.0, close=100.5,
            volume=1000.0,
        ))

        task = asyncio.create_task(buf.auto_flush())
        await asyncio.sleep(0.3)  # wait for at least one flush cycle
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        assert buf.pending_count == 0

        async with db.session() as session:
            count = await session.execute(
                select(func.count(OhlcvCandle.id))
            )
            assert count.scalar() == 1


def _make_candle() -> OhlcvCandle:
    return OhlcvCandle(
        symbol="AAPL", timeframe="1m",
        timestamp=datetime.now(timezone.utc),
        open=100.0, high=101.0, low=99.0, close=100.5,
        volume=1000.0,
    )


class TestOverflowProtection:
    def test_buffer_overflow_drops_oldest(self, db):
        """Buffer 10,001 candles with max 10,000 — oldest is dropped."""
        buf = WriteBuffer(db, flush_interval=5.0, max_buffer_size=10_000)
        for _ in range(10_001):
            buf.buffer_candle(_make_candle())
        assert len(buf._candles) == 10_000
        assert buf.pending_count == 10_000

    def test_dropped_count_tracked(self, db):
        """dropped_count increments correctly on overflow."""
        buf = WriteBuffer(db, flush_interval=5.0, max_buffer_size=5)
        for _ in range(8):
            buf.buffer_candle(_make_candle())
        # 8 added, max 5 kept → 3 dropped
        assert buf.dropped_count == 3
        assert len(buf._candles) == 5

    def test_default_flush_interval_is_two(self, db):
        """Default flush_interval changed from 5.0 to 2.0."""
        buf = WriteBuffer(db)
        assert buf._flush_interval == 2.0

    async def test_requeue_respects_max_size(self, db):
        """Simulate flush failure on a full buffer — re-queue trims to max."""
        buf = WriteBuffer(db, flush_interval=5.0, max_buffer_size=5)

        # Fill the buffer to exactly max
        for _ in range(5):
            buf.buffer_candle(_make_candle())

        assert len(buf._candles) == 5

        # Make the DB session raise so flush fails and re-queues
        fail_ctx = MagicMock()
        fail_ctx.__aenter__ = AsyncMock(side_effect=RuntimeError("DB down"))
        fail_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch.object(buf._db, "session", return_value=fail_ctx):
            with pytest.raises(RuntimeError):
                await buf.flush()

        # After re-queue the buffer must not exceed max_buffer_size
        assert len(buf._candles) <= buf._max_buffer_size
