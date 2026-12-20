"""Data archival: compress 1-minute candles to 5-minute candles.

Old 1-minute candles (beyond retention period) are aggregated into
5-minute candles using proper OHLCV logic:
  - open: first candle's open
  - high: max high across the group
  - low: min low across the group
  - close: last candle's close
  - volume: sum of all volumes

After compression, the original 1-minute rows are deleted.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta

from sqlalchemy import select, delete, func

from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import OhlcvCandle

logger = logging.getLogger(__name__)

# Number of 1-min candles per 5-min group
_GROUP_SIZE = 5


@dataclass
class ArchivalResult:
    """Result of a compression run."""
    candles_compressed: int
    candles_deleted: int
    new_5m_candles: int


async def compress_candles(
    db: Database,
    symbol: str,
    start: datetime,
    end: datetime,
) -> list[OhlcvCandle]:
    """Compress 1-minute candles in [start, end) to 5-minute candles.

    Returns the list of new 5-minute OhlcvCandle objects (not yet persisted).
    """
    async with db.session() as session:
        result = await session.execute(
            select(OhlcvCandle)
            .where(
                OhlcvCandle.symbol == symbol,
                OhlcvCandle.timeframe == "1m",
                OhlcvCandle.timestamp >= start,
                OhlcvCandle.timestamp < end,
            )
            .order_by(OhlcvCandle.timestamp)
        )
        candles = list(result.scalars().all())

    if not candles:
        return []

    compressed: list[OhlcvCandle] = []

    for i in range(0, len(candles), _GROUP_SIZE):
        group = candles[i : i + _GROUP_SIZE]
        if not group:
            continue

        compressed.append(OhlcvCandle(
            symbol=symbol,
            timeframe="5m",
            timestamp=group[0].timestamp,
            open=group[0].open,
            high=max(c.high for c in group),
            low=min(c.low for c in group),
            close=group[-1].close,
            volume=sum(c.volume for c in group),
        ))

    return compressed


async def get_archival_stats(db: Database) -> dict:
    """Return archival stats: 1m candle count, 5m candle count, oldest candle date."""
    async with db.session() as session:
        count_1m_result = await session.execute(
            select(func.count(OhlcvCandle.id)).where(
                OhlcvCandle.timeframe == "1m"
            )
        )
        count_1m = count_1m_result.scalar() or 0

        count_5m_result = await session.execute(
            select(func.count(OhlcvCandle.id)).where(
                OhlcvCandle.timeframe == "5m"
            )
        )
        count_5m = count_5m_result.scalar() or 0

        oldest_result = await session.execute(
            select(func.min(OhlcvCandle.timestamp))
        )
        oldest_date = oldest_result.scalar()

    return {
        "count_1m": count_1m,
        "count_5m": count_5m,
        "oldest_candle_date": oldest_date,
    }


async def run_archival(
    db: Database,
    retention_days: int = 30,
) -> int:
    """Archive old 1-minute candles by compressing to 5-minute.

    1. Find all 1-minute candles older than retention_days.
    2. Group by symbol.
    3. Compress each symbol's old candles to 5-minute.
    4. Insert 5-minute candles.
    5. Delete the original 1-minute rows.

    Args:
        db: Database instance.
        retention_days: Keep 1-min candles newer than this many days.

    Returns:
        Number of 1-minute candles archived (deleted).
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    total_archived = 0

    # Find distinct symbols with old 1-min candles
    async with db.session() as session:
        result = await session.execute(
            select(OhlcvCandle.symbol)
            .where(
                OhlcvCandle.timeframe == "1m",
                OhlcvCandle.timestamp < cutoff,
            )
            .distinct()
        )
        symbols = [row[0] for row in result.all()]

    if not symbols:
        logger.info("No candles to archive (cutoff: %s)", cutoff)
        return 0

    for symbol in symbols:
        # Get time range for this symbol's old candles
        async with db.session() as session:
            result = await session.execute(
                select(
                    func.min(OhlcvCandle.timestamp),
                    func.max(OhlcvCandle.timestamp),
                ).where(
                    OhlcvCandle.symbol == symbol,
                    OhlcvCandle.timeframe == "1m",
                    OhlcvCandle.timestamp < cutoff,
                )
            )
            row = result.one()
            min_ts, max_ts = row[0], row[1]

        if min_ts is None or max_ts is None:
            continue

        # Compress old candles
        end_ts = max_ts + timedelta(minutes=1)  # inclusive of last candle
        compressed = await compress_candles(db, symbol, min_ts, end_ts)

        if not compressed:
            continue

        # Insert compressed candles and delete originals in one transaction
        async with db.session() as session:
            for c in compressed:
                session.add(c)

            # Count and delete old 1-min candles
            count_result = await session.execute(
                select(func.count(OhlcvCandle.id)).where(
                    OhlcvCandle.symbol == symbol,
                    OhlcvCandle.timeframe == "1m",
                    OhlcvCandle.timestamp < cutoff,
                )
            )
            count = count_result.scalar() or 0

            await session.execute(
                delete(OhlcvCandle).where(
                    OhlcvCandle.symbol == symbol,
                    OhlcvCandle.timeframe == "1m",
                    OhlcvCandle.timestamp < cutoff,
                )
            )
            await session.commit()

        total_archived += count
        logger.info(
            "Archived %d 1-min candles for %s -> %d 5-min candles",
            count, symbol, len(compressed),
        )

    logger.info("Archival complete: %d candles archived", total_archived)
    return total_archived
