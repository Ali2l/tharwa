"""Manual readiness facts, separate from the gates calculated from bot records."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy import text as sql_text

from mrmrktkt.dashboard.console import clean_text
from mrmrktkt.storage.models import ReadinessItem

GROUPS = ("machine", "strategies", "evidence", "owner")
STATES = ("done", "not_yet", "attention")
COMPUTED_KEYS = frozenset({
    "uptime", "daily_checks", "records_match", "backups", "problems",
    "hold_rebalances", "hold_record", "hunting_runs", "hunting_record",
    "crypto_checks", "crypto_orders", "safety",
})


def _manual_key(value: str) -> str:
    key = clean_text(value, 200, required=True)
    if key in COMPUTED_KEYS:
        raise ValueError("Computed readiness items cannot be changed manually")
    return key


def _utc(value: datetime | None = None) -> datetime:
    value = value or datetime.now(UTC)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def item_dict(row: ReadinessItem) -> dict:
    return {
        "key": row.key, "group": row.grp, "title": row.title,
        "state": row.state, "detail": row.detail, "progress": None,
        "source": row.source, "sort": row.sort,
        "updated_at": _utc(row.updated_at).isoformat(),
    }


async def set_item(db, *, key: str, group: str, title: str, state: str,
                   detail: str = "", sort: int = 0, now: datetime | None = None) -> dict:
    key = _manual_key(key)
    if group not in GROUPS:
        raise ValueError("Invalid readiness group")
    if state not in STATES:
        raise ValueError("Invalid readiness state")
    if type(sort) is not int or not -(2 ** 63) <= sort < 2 ** 63:
        raise ValueError("Readiness sort must be a SQLite integer")
    title = clean_text(title, 100, required=True)
    detail = clean_text(detail, 600)
    async with db.session() as session:
        # The CLI and bot can share one database without racing on a new key.
        await session.execute(sql_text("BEGIN IMMEDIATE"))
        row = await session.get(ReadinessItem, key)
        if row is None:
            row = ReadinessItem(key=key)
            session.add(row)
        row.grp, row.title, row.state = group, title, state
        row.detail, row.sort, row.source = detail, sort, "manual"
        row.updated_at = _utc(now)
        await session.commit()
        return item_dict(row)


async def remove_item(db, key: str) -> bool:
    key = _manual_key(key)
    async with db.session() as session:
        await session.execute(sql_text("BEGIN IMMEDIATE"))
        row = await session.get(ReadinessItem, key)
        if row is not None:
            await session.delete(row)
        await session.commit()
        return row is not None


async def list_items(db) -> list[dict]:
    async with db.session() as session:
        rows = (await session.scalars(select(ReadinessItem))).all()
        return sorted((item_dict(row) for row in rows),
                      key=lambda item: (GROUPS.index(item["group"]), item["sort"], item["key"]))
