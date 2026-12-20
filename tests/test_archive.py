"""Tests for data archival: 1-min to 5-min candle compression."""
from datetime import datetime, timezone, timedelta

import pytest
from sqlalchemy import select, func

from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import OhlcvCandle
from mrmrktkt.storage.archive import run_archival, compress_candles


@pytest.fixture
async def db(tmp_path):
    """Create a test database with OHLCV candles."""
    database = Database(tmp_path / "test_archive.db")
    await database.initialize()
    yield database
    await database.close()


async def _insert_candles(
    db: Database,
    symbol: str,
    n_minutes: int,
    base_time: datetime,
    timeframe: str = "1m",
) -> None:
    """Insert n_minutes worth of 1-minute candles."""
    async with db.session() as session:
        for i in range(n_minutes):
            ts = base_time + timedelta(minutes=i)
            candle = OhlcvCandle(
                symbol=symbol,
                timeframe=timeframe,
                timestamp=ts,
                open=100.0 + i * 0.01,
                high=100.5 + i * 0.01,
                low=99.5 + i * 0.01,
                close=100.2 + i * 0.01,
                volume=1000.0 + i,
            )
            session.add(candle)
        await session.commit()


async def _count_candles(
    db: Database, symbol: str, timeframe: str
) -> int:
    """Count candles for a symbol/timeframe."""
    async with db.session() as session:
        result = await session.execute(
            select(func.count(OhlcvCandle.id)).where(
                OhlcvCandle.symbol == symbol,
                OhlcvCandle.timeframe == timeframe,
            )
        )
        return result.scalar() or 0


class TestCompressCandles:
    async def test_compress_5_one_minute_candles(self, db):
        """5 one-minute candles compress to 1 five-minute candle."""
        base = datetime(2025, 1, 1, 10, 0, tzinfo=timezone.utc)
        await _insert_candles(db, "AAPL", 5, base)

        compressed = await compress_candles(
            db, "AAPL", base, base + timedelta(minutes=5)
        )
        assert len(compressed) == 1
        c = compressed[0]
        assert c.timeframe == "5m"
        assert c.open == 100.0  # first candle's open
        assert c.volume == pytest.approx(
            sum(1000.0 + i for i in range(5))
        )

    async def test_compress_10_one_minute_candles(self, db):
        """10 one-minute candles compress to 2 five-minute candles."""
        base = datetime(2025, 1, 1, 10, 0, tzinfo=timezone.utc)
        await _insert_candles(db, "AAPL", 10, base)

        compressed = await compress_candles(
            db, "AAPL", base, base + timedelta(minutes=10)
        )
        assert len(compressed) == 2

    async def test_compress_partial_group(self, db):
        """7 candles = 1 full group of 5 + 1 partial group of 2."""
        base = datetime(2025, 1, 1, 10, 0, tzinfo=timezone.utc)
        await _insert_candles(db, "AAPL", 7, base)

        compressed = await compress_candles(
            db, "AAPL", base, base + timedelta(minutes=7)
        )
        # 5-min group + partial 2-min group
        assert len(compressed) == 2

    async def test_ohlcv_aggregation(self, db):
        """Verify OHLCV aggregation: open=first, close=last, high=max, low=min."""
        base = datetime(2025, 1, 1, 10, 0, tzinfo=timezone.utc)
        # Insert candles with known values
        async with db.session() as session:
            for i, (o, h, l, c, v) in enumerate([
                (100, 105, 98, 102, 1000),
                (102, 108, 101, 104, 2000),
                (104, 106, 99, 103, 1500),
                (103, 107, 100, 105, 1800),
                (105, 110, 102, 108, 2200),
            ]):
                session.add(OhlcvCandle(
                    symbol="AAPL", timeframe="1m",
                    timestamp=base + timedelta(minutes=i),
                    open=float(o), high=float(h), low=float(l),
                    close=float(c), volume=float(v),
                ))
            await session.commit()

        compressed = await compress_candles(
            db, "AAPL", base, base + timedelta(minutes=5)
        )
        assert len(compressed) == 1
        c = compressed[0]
        assert c.open == 100.0   # first open
        assert c.high == 110.0   # max high
        assert c.low == 98.0     # min low
        assert c.close == 108.0  # last close
        assert c.volume == 8500.0  # sum of volumes


class TestRunArchival:
    async def test_archives_old_candles(self, db):
        """Candles older than retention_days get compressed and deleted."""
        now = datetime.now(timezone.utc)
        old_time = now - timedelta(days=35)

        # Insert 10 old 1-min candles
        await _insert_candles(db, "AAPL", 10, old_time)
        # Insert 5 recent 1-min candles
        recent_time = now - timedelta(hours=1)
        await _insert_candles(db, "AAPL", 5, recent_time)

        assert await _count_candles(db, "AAPL", "1m") == 15

        await run_archival(db, retention_days=30)

        # Old 1-min candles should be deleted
        remaining_1m = await _count_candles(db, "AAPL", "1m")
        assert remaining_1m == 5  # only recent ones remain

        # 5-min candles should exist
        count_5m = await _count_candles(db, "AAPL", "5m")
        assert count_5m == 2  # 10 candles -> 2 five-minute candles

    async def test_no_archival_when_nothing_old(self, db):
        """If all candles are recent, nothing happens."""
        now = datetime.now(timezone.utc)
        await _insert_candles(db, "AAPL", 10, now - timedelta(hours=1))

        await run_archival(db, retention_days=30)

        assert await _count_candles(db, "AAPL", "1m") == 10
        assert await _count_candles(db, "AAPL", "5m") == 0

    async def test_skips_non_1m_candles(self, db):
        """Only 1-minute candles are archived, not 5m or 1d."""
        now = datetime.now(timezone.utc)
        old_time = now - timedelta(days=35)
        await _insert_candles(db, "AAPL", 10, old_time, timeframe="5m")

        await run_archival(db, retention_days=30)

        # 5m candles should be untouched
        assert await _count_candles(db, "AAPL", "5m") == 10
