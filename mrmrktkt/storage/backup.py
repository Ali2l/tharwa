"""Verified daily SQLite backups shared by the notification clock and ops CLI."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import text

from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import EventRecord, NotificationState

STATE_KEY = "console:backup"
BACKUP_ERROR = "The database backup could not be saved."
_NAME = re.compile(r"mrmrktkt-\d{8}\.db\Z")


def _now(value: datetime | None) -> datetime:
    value = value or datetime.now(UTC)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _files(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    return sorted((path for path in folder.iterdir()
                   if _NAME.fullmatch(path.name) and path.is_file() and not path.is_symlink()),
                  key=lambda path: path.name, reverse=True)


def _inventory(folder: Path) -> tuple[float | None, int, bool]:
    timestamps = []
    try:
        for path in _files(folder):
            try:
                timestamps.append(path.stat().st_mtime)
            except FileNotFoundError:
                continue  # A concurrent successful backup pruned this file.
    except OSError:
        return None, 0, True
    # Calendar names identify the newest backup. Touching an older retained
    # file must not make the latest backup appear fresh.
    return timestamps[0] if timestamps else None, len(timestamps), False


def _copy(source: Path, now: datetime, timezone: str) -> None:
    day = now.astimezone(ZoneInfo(timezone)).strftime("%Y%m%d")
    folder = source.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = folder / f"mrmrktkt-{day}.db"
    fd, temporary_name = tempfile.mkstemp(prefix=".backup-", suffix=".db", dir=folder)
    os.close(fd)
    temporary = Path(temporary_name)
    started = time.monotonic()

    def progress(_status, _remaining, _total):
        if time.monotonic() - started > 60:
            raise TimeoutError("Database backup timed out")

    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True,
                                     timeout=5)) as original:
            original.execute("PRAGMA busy_timeout=5000")
            with closing(sqlite3.connect(temporary, timeout=5)) as copied:
                original.backup(copied, pages=256, progress=progress)
                if copied.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise sqlite3.DatabaseError("Backup integrity check failed")
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        os.utime(temporary, (now.timestamp(), now.timestamp()))
        os.replace(temporary, destination)
        for old in _files(folder)[30:]:
            old.unlink(missing_ok=True)
    finally:
        temporary.unlink(missing_ok=True)


async def _save_state(db, *, now: datetime, failed: bool, timezone: str = "Asia/Riyadh") -> None:
    async with db.session() as session:
        await session.execute(text("BEGIN IMMEDIATE"))
        row = await session.get(NotificationState, STATE_KEY)
        payload = dict(row.payload or {}) if row is not None else {}
        payload["last_error"] = BACKUP_ERROR if failed else None
        payload["last_attempt_at"] = now.isoformat()
        if not failed:
            payload["last_at"] = now.isoformat()
        if row is None:
            session.add(NotificationState(key=STATE_KEY, payload=payload))
        else:
            row.payload = payload
        if not failed:
            day = now.astimezone(ZoneInfo(timezone)).date().isoformat()
            session.add(EventRecord(source="v2-console", event_type="backup_completed",
                                    headline=day, content_snippet=json.dumps({"day": day}),
                                    acted_on=True, created_at=now))
        await session.commit()


async def backup_status(db: Database | Path, *, data_dir: Path | None = None,
                        location: Literal["bot", "mirror"] = "bot") -> dict:
    """Inventory this instance's retained copies, using only local error state."""
    owned = not isinstance(db, Database)
    if owned:
        db = Database(Path(db))
        await db.initialize()
    try:
        payload = {}
        if location == "bot":
            async with db.session() as session:
                row = await session.get(NotificationState, STATE_KEY)
                payload = dict(row.payload or {}) if row is not None else {}
        # A mirror's database moves between immutable snapshots. Its retained
        # daily copies always belong to the explicit mirror data directory.
        root = Path(data_dir) if data_dir is not None else db._db_path.parent
        folder = root / ("daily" if location == "mirror" else "backups")
        latest, count, unreadable = await asyncio.to_thread(_inventory, folder)
        return {
            "last_at": datetime.fromtimestamp(latest, UTC).isoformat() if latest is not None else None,
            "count": count, "last_error": BACKUP_ERROR if unreadable else payload.get("last_error"),
        }
    finally:
        if owned:
            await db.close()


async def run_backup(db: Database | Path, *, now: datetime | None = None,
                     timezone: str = "Asia/Riyadh") -> dict:
    """Back up without holding a writer transaction; persist a safe failure."""
    now = _now(now)
    ZoneInfo(timezone)
    owned = not isinstance(db, Database)
    if owned:
        db = Database(Path(db))
        await db.initialize()
    try:
        try:
            await asyncio.to_thread(_copy, db._db_path, now, timezone)
        except (OSError, sqlite3.Error, TimeoutError):
            await _save_state(db, now=now, failed=True)
            raise
        await _save_state(db, now=now, failed=False, timezone=timezone)
        return await backup_status(db)
    finally:
        if owned:
            await db.close()
