"""Small, short-transaction store for the owner's console and operator CLI.

Inputs are literal plain text, never rendered markup. Control/format characters
are removed, whitespace controls become spaces, and lengths are capped: request
titles 80, decision titles 100, long text 4000, keys/steps 200, authors 80, and
20 steps. Renderers must escape these strings for their output medium.
"""
from __future__ import annotations

import unicodedata
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy import text as sql_text

from mrmrktkt.storage.models import Decision, EventRecord, OperatorNote, OwnerRequest


def clean_text(value: str, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str):
        raise TypeError("Text must be a string")
    result = "".join(
        " " if char.isspace() else ""
        if unicodedata.category(char).startswith("C") else char
        for char in value
    ).strip()[:limit].strip()
    if required and not result:
        raise ValueError("Text must not be empty")
    return result


def _now(value: datetime | None) -> datetime:
    value = value or datetime.now(UTC)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    return _now(value).isoformat() if value is not None else None


def _choice(value: str, allowed: tuple[str, ...], name: str) -> str:
    if value not in allowed:
        raise ValueError(f"Invalid {name}")
    return value


def _day(value: str) -> str:
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise ValueError("Day must use YYYY-MM-DD") from exc
    return value


def request_dict(row: OwnerRequest) -> dict:
    return {
        "id": row.id, "key": row.key, "created_at": _iso(row.created_at),
        "source": row.source, "urgency": row.urgency, "title": row.title,
        "detail": row.detail, "steps": list(row.steps or []), "status": row.status,
        "done_at": _iso(row.done_at), "done_via": row.done_via,
        "announced_at": _iso(row.announced_at),
    }


async def add_request(db, *, title: str, detail: str, steps=(), source: str = "operator",
                      urgency: str = "normal", key: str | None = None,
                      now: datetime | None = None) -> dict:
    title = clean_text(title, 80, required=True)
    detail = clean_text(detail, 4000)
    if isinstance(steps, (str, bytes)):
        raise TypeError("Steps must be a list of strings")
    steps = [clean_text(step, 200) for step in list(steps)[:20]]
    steps = [step for step in steps if step]
    source = _choice(source, ("bot", "operator"), "source")
    urgency = _choice(urgency, ("normal", "urgent"), "urgency")
    key = clean_text(key, 200, required=True) if key is not None else None
    async with db.session() as session:
        # Serialize the read and insert across the running bot and the ops CLI.
        await session.execute(sql_text("BEGIN IMMEDIATE"))
        row = (await session.execute(select(OwnerRequest).where(
            OwnerRequest.key == key, OwnerRequest.status == "open",
        ))).scalar_one_or_none() if key is not None else None
        if row is None:
            row = OwnerRequest(key=key, created_at=_now(now), status="open")
            session.add(row)
        row.source, row.urgency = source, urgency
        row.title, row.detail, row.steps = title, detail, steps
        await session.commit()
        return request_dict(row)


async def get_request(db, request_id: int) -> dict | None:
    async with db.session() as session:
        row = await session.get(OwnerRequest, request_id)
        return request_dict(row) if row is not None else None


async def list_requests(db, status: str = "open") -> list[dict]:
    _choice(status, ("open", "all"), "status")
    statement = select(OwnerRequest).order_by(OwnerRequest.created_at.desc(), OwnerRequest.id.desc())
    if status == "open":
        statement = statement.where(OwnerRequest.status == "open")
    async with db.session() as session:
        return [request_dict(row) for row in (await session.execute(statement)).scalars()]


async def finish_request(db, request_id: int, *, status: str = "done",
                         via: str = "operator", now: datetime | None = None) -> dict | None:
    _choice(status, ("done", "cancelled"), "status")
    _choice(via, ("dashboard", "telegram", "operator", "auto"), "completion source")
    async with db.session() as session:
        await session.execute(sql_text("BEGIN IMMEDIATE"))
        row = await session.get(OwnerRequest, request_id)
        if row is not None and row.status == "open":
            row.status, row.done_at, row.done_via = status, _now(now), via
            # The key is globally unique; a later episode gets its own history.
            row.key = None
        await session.commit()
        return request_dict(row) if row is not None else None


async def mark_announced(db, request_id: int, *, now: datetime | None = None) -> None:
    async with db.session() as session:
        await session.execute(sql_text("BEGIN IMMEDIATE"))
        row = await session.get(OwnerRequest, request_id)
        if row is not None and row.status == "open" and row.announced_at is None:
            row.announced_at = _now(now)
        await session.commit()


async def sync_request(db, key: str, active: bool, *, title: str, detail: str,
                       steps=(), urgency: str = "normal", now: datetime | None = None) -> dict | None:
    if active:
        return await add_request(db, key=key, source="bot", title=title, detail=detail,
                                 steps=steps, urgency=urgency, now=now)
    key = clean_text(key, 200, required=True)
    async with db.session() as session:
        await session.execute(sql_text("BEGIN IMMEDIATE"))
        row = (await session.execute(select(OwnerRequest).where(
            OwnerRequest.key == key, OwnerRequest.status == "open", OwnerRequest.source == "bot",
        ))).scalar_one_or_none()
        if row is not None:
            row.status, row.done_at, row.done_via, row.key = "done", _now(now), "auto", None
        await session.commit()
        return request_dict(row) if row is not None else None


async def sync_anthropic_requests(db, *, error_class: str | None = None,
                                  success: bool = False, now: datetime | None = None) -> None:
    """One request path for absent credentials and failed or recovered analyst runs."""
    if not success and error_class not in ("credit", "authentication"):
        return
    # Preserve the earlier console's open credential episode under its stable key.
    async with db.session() as session:
        await session.execute(sql_text("BEGIN IMMEDIATE"))
        old = await session.scalar(select(OwnerRequest).where(
            OwnerRequest.key == "bot:hunt:credentials", OwnerRequest.status == "open",
            OwnerRequest.source == "bot",
        ))
        if old is not None:
            current = await session.scalar(select(OwnerRequest.id).where(OwnerRequest.key == "anthropic_key"))
            if current is None:
                old.key = "anthropic_key"
            else:
                old.status, old.done_at, old.done_via, old.key = "done", _now(now), "auto", None
        await session.commit()
    requests = (
        ("credit", "anthropic_credit", "Top up the Anthropic balance",
         "Hunting's analyst cannot run because the Anthropic account has no credit.",
         ("Open the Anthropic console, then Billing.", "Add credit and turn on auto-reload.")),
        ("authentication", "anthropic_key", "Replace the Anthropic key",
         "Hunting's analyst cannot run because the Anthropic key is missing or is not accepted.",
         ("Open the Anthropic console, then API keys.",
          "Create a new key and give it to the operator at the bot's computer.")),
    )
    for category, key, title, detail, steps in requests:
        if success or category == error_class:
            await sync_request(db, key, not success, title=title, detail=detail,
                               steps=steps, urgency="urgent", now=now)


def _decision_dict(row: Decision) -> dict:
    return {"id": row.id, "at": _iso(row.at), "area": row.area, "title": row.title,
            "what": row.what, "why": row.why, "evidence": row.evidence, "author": row.author}


async def add_decision(db, *, area: str, title: str, what: str, why: str,
                       evidence: str = "", author: str = "operator",
                       now: datetime | None = None) -> dict:
    _choice(area, ("hold", "hunting", "crypto", "system", "money"), "area")
    row = Decision(at=_now(now), area=area, title=clean_text(title, 100, required=True),
                   what=clean_text(what, 4000), why=clean_text(why, 4000),
                   evidence=clean_text(evidence, 4000), author=clean_text(author, 80, required=True))
    async with db.session() as session:
        session.add(row)
        await session.commit()
        return _decision_dict(row)


async def list_decisions(db, limit: int = 30, before_id: int | None = None) -> list[dict]:
    if not isinstance(limit, int) or not 0 <= limit <= 500:
        raise ValueError("Limit must be between 0 and 500")
    if before_id is not None and (not isinstance(before_id, int) or before_id < 1):
        raise ValueError("Before id must be positive")
    statement = select(Decision).order_by(Decision.id.desc()).limit(limit)
    if before_id is not None:
        statement = statement.where(Decision.id < before_id)
    async with db.session() as session:
        return [_decision_dict(row) for row in (await session.execute(statement)).scalars()]


async def _note_author(session, day: str) -> str:
    author = await session.scalar(select(EventRecord.content_snippet).where(
        EventRecord.source == "v2-operator", EventRecord.event_type == "note_author",
        EventRecord.headline == day,
    ).order_by(EventRecord.id.desc()).limit(1))
    return author if author in {"auto", "manual"} else "manual"


def _note_dict(row: OperatorNote, author: str) -> dict:
    return {"day": row.day, "written_at": _iso(row.written_at), "text": row.text,
            "author": author}


async def set_note_in_session(session, day: str, text: str, *, now: datetime | None = None,
                              author: str = "manual", day_ended_at: datetime | None = None) -> dict:
    """Write within the caller's BEGIN IMMEDIATE transaction, including authorship."""
    day, cleaned = _day(day), clean_text(text, 4000)
    _choice(author, ("auto", "manual"), "note author")
    row = await session.get(OperatorNote, day)
    previous_author = await _note_author(session, day) if row is not None else None
    if author == "auto" and row is not None and previous_author == "manual":
        return _note_dict(row, previous_author)
    if row is None:
        row = OperatorNote(day=day)
        session.add(row)
    row.written_at, row.text = _now(now), cleaned
    session.add(EventRecord(source="v2-operator", event_type="note_author", headline=day,
                            created_at=_now(now), acted_on=True, content_snippet=author))
    return _note_dict(row, author)


async def set_note(db, day: str, text: str, *, now: datetime | None = None,
                   author: str = "manual", day_ended_at: datetime | None = None) -> dict:
    async with db.session() as session:
        await session.execute(sql_text("BEGIN IMMEDIATE"))
        result = await set_note_in_session(session, day, text, now=now, author=author,
                                           day_ended_at=day_ended_at)
        await session.commit()
        return result


async def get_note(db, day: str) -> dict | None:
    day = _day(day)
    async with db.session() as session:
        await session.execute(sql_text("BEGIN"))
        row = await session.get(OperatorNote, day)
        return _note_dict(row, await _note_author(session, day)) if row else None
