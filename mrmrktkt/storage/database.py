import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from mrmrktkt.storage.models import Base

logger = logging.getLogger(__name__)

# Schema migrations: columns that may be missing in older databases.
# Format: (table_name, column_name, column_type, default_value_or_None)
_COLUMN_MIGRATIONS: list[tuple[str, str, str, str | None]] = [
    ("sleeve_daily", "btc_index", "REAL", None),
    ("judge_runs", "brief", "TEXT", None),
    ("trades", "score", "REAL", "0.0"),
    ("trades", "hold_duration", "TEXT", None),
    ("trades", "analysis_snapshot_id", "INTEGER", None),
    ("analysis_snapshots", "asset_class", "TEXT", None),
    ("analysis_snapshots", "raw_data_json", "TEXT", None),
    ("analysis_snapshots", "mfi", "REAL", None),
    ("analysis_snapshots", "obv", "REAL", None),
    ("analysis_snapshots", "cmf", "REAL", None),
    ("analysis_snapshots", "vwap", "REAL", None),
    ("analysis_snapshots", "volume_sma_20", "REAL", None),
]


class Database:
    """Async SQLite database with WAL mode and write batching."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._control_writers: set = set()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._engine: AsyncEngine = create_async_engine(
            f"sqlite+aiosqlite:///{db_path}",
            echo=False,
        )
        self._session_factory = async_sessionmaker(
            self._engine, expire_on_commit=False
        )

        # Register SQLite pragmas once at engine creation (not per-initialize call)
        @event.listens_for(self._engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_conn, connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

    async def initialize(self) -> None:
        """Create all tables, then run lightweight schema migrations."""
        async with self._engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        await self._run_migrations()
        logger.info("Database initialized at %s", self._db_path)

    async def _run_migrations(self) -> None:
        """Add any missing columns to existing tables.

        Uses PRAGMA table_info() to detect existing columns, then issues
        ALTER TABLE ... ADD COLUMN for each missing one.  The 'duplicate
        column' error is caught and ignored so this is idempotent.
        """
        async with self._engine.begin() as conn:
            for table, column, col_type, default in _COLUMN_MIGRATIONS:
                # Check if column already exists
                result = await conn.execute(
                    text(f"PRAGMA table_info({table})")
                )
                existing_cols = {row[1] for row in result.fetchall()}
                if column in existing_cols:
                    continue

                # Build ALTER TABLE statement
                ddl = f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"
                if default is not None:
                    ddl += f" DEFAULT {default}"

                try:
                    await conn.execute(text(ddl))
                    logger.info(
                        "Schema migration: added %s.%s (%s)",
                        table, column, col_type,
                    )
                except Exception as exc:  # noqa: BLE001 - a failed optional migration is logged
                    # Gracefully handle "duplicate column" or other errors
                    err_msg = str(exc).lower()
                    if "duplicate" in err_msg or "already exists" in err_msg:
                        pass  # Column was added between check and ALTER
                    else:
                        logger.warning(
                            "Schema migration failed for %s.%s: %s",
                            table, column, exc,
                        )

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self._session_factory() as session:
            yield session

    async def store_iv_snapshot(self, symbol: str, date_str: str, atm_iv: float) -> None:
        """Store a daily ATM IV snapshot. Upserts (replaces) on same symbol+date."""
        from sqlalchemy import select

        from mrmrktkt.storage.models import IVHistory
        async with self.session() as session:
            stmt = select(IVHistory).where(
                IVHistory.symbol == symbol,
                IVHistory.date == date_str,
            )
            result = await session.execute(stmt)
            existing = result.scalar_one_or_none()
            if existing:
                existing.atm_iv = atm_iv
            else:
                session.add(IVHistory(symbol=symbol, date=date_str, atm_iv=atm_iv))
            await session.commit()

    async def get_iv_history(self, symbol: str, days: int = 252) -> list[float]:
        """Get up to `days` most recent ATM IV values for IV Rank/Percentile."""
        from sqlalchemy import select

        from mrmrktkt.storage.models import IVHistory
        async with self.session() as session:
            stmt = (
                select(IVHistory.atm_iv)
                .where(IVHistory.symbol == symbol)
                .order_by(IVHistory.date.desc())
                .limit(days)
            )
            result = await session.execute(stmt)
            return [row[0] for row in result.fetchall()]

    async def close(self) -> None:
        # Standalone ledgers also use the single control writer. Drain it before
        # closing storage; the bot normally already drained it during shutdown.
        for writer in tuple(self._control_writers):
            await writer.stop()
        self._control_writers.clear()
        await self._engine.dispose()
