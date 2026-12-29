"""Durable thesis proposals and an append-only lifecycle and judge-spend audit."""

import json
import math
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import case, func, select, text

from mrmrktkt.core.scheduler import ET
from mrmrktkt.hunt.schema import ThesisProposal
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import EventRecord, JudgeRun, Thesis, ThesisEvent

_TRANSITIONS = {
    "waiting": {"pending_entry", "closed", "rejected"},
    "pending_entry": {"open", "closing", "rejected"},
    "open": {"closing"},
    "closing": {"closed"},
    "closed": set(),
    "rejected": set(),
}
_FIELDS = {"active_scenario", "opened_at", "closed_at", "renewed_until_day"}


def _utc(at: datetime | None) -> datetime | None:
    # Existing database timestamps are naive UTC; accept them without local conversion.
    return (at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)) if at else None


def _learning_period(usage: dict) -> bool | None:
    value = usage.get("learning_period")
    return value if isinstance(value, bool) else None


def thesis_gain_state(proposal: dict, events: list[dict], prices: dict | None = None) -> dict:
    """Replay owned fills and price observations without changing the original thesis.

    Gain percentages exclude fees and use the stock's volume-weighted entry price.
    Target hits persist until renewal; lifetime peaks survive every renewal. Older
    proposals and histories without gain observations remain readable.
    """
    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    target = proposal.get("expected_gain_pct")
    target = float(target) if number(target) and 0 < target <= 300 else None
    stocks, reached = {}, set()

    def quantity(stock):
        shares = stock["shares"]
        remaining = math.fsum(shares)
        roundoff = 4 * max((math.ulp(share) for share in shares), default=0)
        return 0.0 if any(share < 0 for share in shares) and abs(remaining) <= roundoff else max(0.0, remaining)

    def mark(symbol, gain):
        if symbol not in stocks or not number(gain):
            return
        stock = stocks[symbol]
        stock["highest_gain_pct"] = max(stock["highest_gain_pct"], float(gain))
        stock["current_gain_pct"] = float(gain)
        if target is not None and gain >= target - 1e-9:
            reached.add(symbol)

    for event in sorted(events, key=lambda item: (item.get("at", ""), item.get("id", 0))):
        detail, kind = event.get("detail", {}), event.get("kind")
        if kind == "target_renewed":
            value = detail.get("expected_gain_pct")
            if number(value) and 0 < value <= 300:
                target, reached = float(value), set()
        elif kind == "gain_mark":
            for symbol, gain in detail.get("gains", {}).items():
                mark(symbol, gain)
        elif kind == "fill":
            symbol, shares, price = detail.get("symbol"), detail.get("shares"), detail.get("average_price")
            if not isinstance(symbol, str) or not number(shares) or not number(price) or shares <= 0 or price <= 0:
                continue
            stock = stocks.setdefault(symbol, {"symbol": symbol, "bought": 0.0, "cost": 0.0,
                "sold": 0.0, "proceeds": 0.0, "shares": [],
                "highest_gain_pct": 0.0, "current_gain_pct": 0.0})
            if detail.get("side") == "buy":
                stock["shares"].append(shares)
                stock["bought"] += shares
                stock["cost"] += shares * price
            elif detail.get("side") == "sell" and stock["bought"]:
                stock["shares"].append(-shares)
                stock["sold"] += shares
                stock["proceeds"] += shares * price
                mark(symbol, (price / (stock["cost"] / stock["bought"]) - 1) * 100)
    for symbol, price in (prices or {}).items():
        stock = stocks.get(symbol)
        if stock and quantity(stock) > 0 and number(price) and price > 0:
            mark(symbol, (price / (stock["cost"] / stock["bought"]) - 1) * 100)
    positions = []
    for symbol, stock in sorted(stocks.items()):
        if not stock["bought"]:
            continue
        remaining = quantity(stock)
        positions.append({"symbol": symbol, "quantity": remaining,
            "highest_gain_pct": stock["highest_gain_pct"],
            "current_gain_pct": stock["current_gain_pct"] if remaining else None,
            "close_gain_pct": ((stock["proceeds"] / stock["sold"]) /
                               (stock["cost"] / stock["bought"]) - 1) * 100 if not remaining and stock["sold"] else None})
    reached &= {item["symbol"] for item in positions if item["quantity"] > 0}
    return {"expected_gain_pct": target, "target_reached": bool(reached),
            "target_reached_symbols": sorted(reached), "position_gains": positions}


@dataclass(frozen=True)
class ThesisRecord:
    id: int
    proposal: dict
    status: str
    active_scenario: str | None
    opened_at: datetime | None
    closed_at: datetime | None
    renewed_until_day: int | None
    run_id: int | None
    created_at: datetime
    updated_at: datetime
    score: dict | None


def _record(row: Thesis) -> ThesisRecord:
    return ThesisRecord(
        row.id, deepcopy(row.proposal), row.status, row.active_scenario,
        _utc(row.opened_at), _utc(row.closed_at), row.renewed_until_day,
        row.run_id, _utc(row.created_at), _utc(row.updated_at), deepcopy(row.score),
    )


async def _get(session, thesis_id: int) -> Thesis:
    row = await session.get(Thesis, thesis_id)
    if row is None:
        raise KeyError(thesis_id)
    return row


class ThesisStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def create(self, p: ThesisProposal, run_id: int | None, at: datetime) -> int:
        status = "waiting" if p.kind == "wait_for_trigger" else "pending_entry"
        row = Thesis(
            proposal=p.model_dump(mode="json"), run_id=run_id, status=status,
            active_scenario=p.scenarios[0].name if p.kind == "enter_now" and len(p.scenarios) == 1 else None,
            created_at=_utc(at), updated_at=_utc(at),
        )
        async with self._db.session() as session:
            session.add(row)
            await session.flush()
            session.add(ThesisEvent(thesis_id=row.id, kind="created",
                                    detail={"status": status, "run_id": run_id}, at=_utc(at)))
            await session.commit()
        return row.id

    async def get(self, thesis_id: int) -> ThesisRecord:
        async with self._db.session() as session:
            return _record(await _get(session, thesis_id))

    async def open_and_waiting(self) -> list[ThesisRecord]:
        async with self._db.session() as session:
            rows = await session.scalars(select(Thesis).where(
                Thesis.status.in_(("waiting", "pending_entry", "open", "closing")),
            ).order_by(Thesis.id))
            return [_record(row) for row in rows]

    async def set_status(
        self, thesis_id: int, status: str, reason: str, at: datetime, **fields,
    ) -> None:
        if status not in _TRANSITIONS or set(fields) - _FIELDS:
            raise ValueError("Unknown thesis status or lifecycle field")
        if not reason.strip():
            raise ValueError("A lifecycle reason is required")
        async with self._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            row = await _get(session, thesis_id)
            previous = row.status
            if status != previous and status not in _TRANSITIONS[previous]:
                raise ValueError(f"Invalid thesis transition: {previous} -> {status}")
            if previous in ("closed", "rejected") and fields:
                raise ValueError("Terminal thesis lifecycle fields are immutable")
            scenario = fields.get("active_scenario", row.active_scenario)
            names = [item["name"] for item in row.proposal["scenarios"]]
            if scenario is not None and names.count(scenario) != 1:
                raise ValueError("Active scenario must identify exactly one stored scenario")
            if status in ("pending_entry", "open", "closing") and scenario is None:
                raise ValueError("An active scenario is required before entry")
            if row.opened_at is not None and scenario != row.active_scenario:
                raise ValueError("Cannot change the scenario after entry")
            opened = _utc(fields.get("opened_at", row.opened_at))
            closed = _utc(fields.get("closed_at", row.closed_at))
            if status == "open" and opened is None:
                opened = _utc(at)
            if status == "closed" and closed is None:
                closed = _utc(at)
            if opened is not None and status not in ("open", "closing", "closed"):
                raise ValueError("Cannot mark an unentered thesis as opened")
            if row.opened_at is not None and opened != _utc(row.opened_at):
                raise ValueError("The original entry time is immutable")
            if closed is not None and status != "closed":
                raise ValueError("Only a closed thesis may have a close time")
            if ((opened is not None and opened > _utc(at))
                    or (closed is not None and closed > _utc(at))
                    or (opened is not None and closed is not None and closed < opened)):
                raise ValueError("Invalid thesis lifecycle timestamps")
            renewed = fields.get("renewed_until_day", row.renewed_until_day)
            if "renewed_until_day" in fields and (
                previous != "open" or status != "open" or row.renewed_until_day is not None
                or not isinstance(renewed, int) or isinstance(renewed, bool) or renewed <= 0
            ):
                raise ValueError("Only an open thesis may be renewed, once, to a positive age")
            row.status, row.active_scenario = status, scenario
            row.opened_at, row.closed_at = opened, closed
            row.renewed_until_day, row.updated_at = renewed, _utc(at)
            detail = {"from": previous, "to": status, "reason": reason,
                      "active_scenario": scenario,
                      "opened_at": opened.isoformat() if opened else None,
                      "closed_at": closed.isoformat() if closed else None,
                      "renewed_until_day": renewed}
            session.add(ThesisEvent(thesis_id=thesis_id, kind="status", detail=detail, at=_utc(at)))
            if "renewed_until_day" in fields:
                session.add(ThesisEvent(thesis_id=thesis_id, kind="renewed",
                                        detail={"reason": reason, "until_day": renewed}, at=_utc(at)))
            await session.commit()

    async def add_event(self, thesis_id: int, kind: str, detail: dict, at: datetime) -> None:
        if not kind.strip():
            raise ValueError("Event kind must not be empty")
        async with self._db.session() as session:
            await _get(session, thesis_id)
            session.add(ThesisEvent(thesis_id=thesis_id, kind=kind, detail=deepcopy(detail), at=_utc(at)))
            await session.commit()

    async def reserve_judge_close(self, thesis_id: int, review: dict, limit: int,
                                  at: datetime) -> bool:
        """Spend a durable Eastern-day slot before any judge-directed sell is submitted.

        Reservations survive failed placement and restart. Without a close plan or
        lifecycle transition, a fresh judge review is required to use the reservation.
        Reuse on the same Eastern day avoids double charging that day's allowance.
        """
        day = _utc(at).astimezone(ET).date()
        start = datetime.combine(day, time.min, ET).astimezone(UTC)
        end = datetime.combine(day + timedelta(days=1), time.min, ET).astimezone(UTC)
        async with self._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            row = await _get(session, thesis_id)
            if row.status not in ("open", "pending_entry"):
                return False
            existing = await session.scalar(select(ThesisEvent.id).where(
                ThesisEvent.thesis_id == thesis_id, ThesisEvent.kind == "judge_close_reserved",
                ThesisEvent.at >= start, ThesisEvent.at < end,
            ).limit(1))
            reserved_ids = set(await session.scalars(select(ThesisEvent.thesis_id).where(
                ThesisEvent.kind == "judge_close_reserved",
            )))
            daily = await session.scalars(select(ThesisEvent).where(
                ThesisEvent.kind.in_(("judge_close_reserved", "status")),
                ThesisEvent.at >= start, ThesisEvent.at < end,
            ))
            # Count pre-upgrade judge closes too, without charging a recovered reservation
            # on both its authorization day and its eventual order-placement day.
            used = {event.thesis_id for event in daily
                    if event.kind == "judge_close_reserved" or (
                        event.thesis_id not in reserved_ids
                        and event.detail.get("from") in ("open", "pending_entry")
                        and event.detail.get("to") == "closing"
                        and event.detail.get("reason") in ("proven_wrong", "close_other")
                    )}
            if len(used) > limit or (existing is None and len(used) >= limit):
                return False
            if existing is not None:
                session.add(ThesisEvent(thesis_id=thesis_id, kind="review",
                                        detail=deepcopy(review), at=_utc(at)))
                await session.commit()
                return True
            session.add(ThesisEvent(thesis_id=thesis_id, kind="judge_close_reserved",
                                    detail={"verdict": review["verdict"], "date_et": day.isoformat()},
                                    at=_utc(at)))
            session.add(ThesisEvent(thesis_id=thesis_id, kind="review",
                                    detail=deepcopy(review), at=_utc(at)))
            await session.commit()
            return True

    async def record_score(self, thesis_id: int, score: dict, at: datetime) -> None:
        async with self._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            row = await _get(session, thesis_id)
            if row.status != "closed":
                raise ValueError("Only a closed thesis may be scored")
            row.score = deepcopy(score)
            session.add(ThesisEvent(thesis_id=thesis_id, kind="score", detail=deepcopy(score), at=_utc(at)))
            await session.commit()

    async def record_run(
        self, at: datetime, ok: bool, cost_usd: float, usage: dict, error: str | None,
        brief: str | None = None,
    ) -> int:
        """Persist usage JSON, including advisory per-proposal language audits.

        usage.idea_language contains objects with the original zero-based
        proposal_index, title and plain_language_flags (a list of fixed lowercase
        shorthand terms, empty when clean). Audits precede semantic validation,
        so rejected proposals retain their original indexes. Older runs may lack
        this key; no existing proposal or run is rewritten.
        """
        if not math.isfinite(cost_usd) or cost_usd < 0:
            raise ValueError("Judge cost must be finite and nonnegative")
        row = JudgeRun(at=_utc(at), ok=ok, cost_usd=cost_usd, usage=deepcopy(usage),
                       error=error, brief=brief)
        async with self._db.session() as session:
            session.add(row)
            await session.commit()
        return row.id

    async def record_run_with_brief(self, at, ok, cost_usd, usage, error, brief) -> int:
        """Brief-aware capability; older run-audit adapters retain their five-argument API."""
        return await self.record_run(at, ok, cost_usd, usage, error, brief=brief)

    async def record_run_declined(self, run_id: int, count: int) -> None:
        """Save this cycle's pre-creation declines, separately from analyst validation.

        Re-saving a completed count is idempotent. Rejected reviews and older ideas
        are deliberately excluded; persisted idea outcomes are read from their rows.
        """
        if type(count) is not int or count < 0:
            raise ValueError("Declined idea count must be a nonnegative integer")
        async with self._db.session() as session:
            row = await session.get(JudgeRun, run_id)
            if row is None:
                raise KeyError(run_id)
            row.usage = {**row.usage, "ideas_declined": count}
            await session.commit()

    async def all(self) -> list[ThesisRecord]:
        async with self._db.session() as session:
            rows = await session.scalars(select(Thesis).order_by(Thesis.created_at.desc(), Thesis.id.desc()))
            return [_record(row) for row in rows]

    async def events(self, thesis_id: int | None = None) -> list[dict]:
        query = select(ThesisEvent).order_by(ThesisEvent.at.desc(), ThesisEvent.id.desc())
        if thesis_id is not None:
            query = query.where(ThesisEvent.thesis_id == thesis_id)
        async with self._db.session() as session:
            return [{"id": row.id, "thesis_id": row.thesis_id, "kind": row.kind,
                     "detail": deepcopy(row.detail), "at": _utc(row.at).isoformat()}
                    for row in await session.scalars(query)]

    async def run_learning_periods(self, run_ids: set[int]) -> dict[int, bool | None]:
        """Read proposing-run settings without inferring or rewriting historical metadata."""
        if not run_ids:
            return {}
        query = select(JudgeRun.id, JudgeRun.usage).where(JudgeRun.id.in_(run_ids))
        async with self._db.session() as session:
            return {run_id: _learning_period(usage)
                    for run_id, usage in await session.execute(query)}

    async def runs(self, start: datetime | None = None, end: datetime | None = None) -> list[dict]:
        """Newest first, with an optional inclusive start/exclusive end in UTC."""
        outcomes = select(
            Thesis.run_id,
            func.sum(case((Thesis.opened_at.is_not(None), 1), else_=0)).label("opened"),
            func.sum(case((Thesis.status == "rejected", 1), else_=0)).label("rejected"),
        ).where(Thesis.run_id.is_not(None)).group_by(Thesis.run_id).subquery()
        query = select(JudgeRun, outcomes.c.opened, outcomes.c.rejected).outerjoin(
            outcomes, outcomes.c.run_id == JudgeRun.id,
        ).order_by(JudgeRun.at.desc(), JudgeRun.id.desc())
        if start is not None:
            query = query.where(JudgeRun.at >= _utc(start))
        if end is not None:
            query = query.where(JudgeRun.at < _utc(end))

        def count(value):
            return value if type(value) is int and value >= 0 else None

        async with self._db.session() as session:
            result = []
            for row, opened, rejected in await session.execute(query):
                usage = deepcopy(row.usage)
                proposed = count(usage.get("ideas_proposed"))
                semantic_rejects = count(usage.get("ideas_rejected"))
                duration = usage.get("duration_seconds")
                if (isinstance(duration, bool) or not isinstance(duration, (int, float))
                        or not math.isfinite(duration) or duration < 0):
                    duration = None
                result.append({
                    "id": row.id, "at": _utc(row.at).isoformat(), "ok": row.ok,
                    "cost_usd": row.cost_usd, "usage": usage, "error": row.error,
                    "learning_period": _learning_period(usage),
                    "brief": row.brief,
                    "briefing": deepcopy(usage.get("briefing"))
                        if isinstance(usage.get("briefing"), dict) else None,
                    "briefing_error": usage.get("briefing_error"),
                    "ideas_proposed": proposed,
                    "ideas_opened": int(opened or 0) if proposed is not None else None,
                    "ideas_rejected": (semantic_rejects + (count(usage.get("ideas_declined")) or 0)
                                       + int(rejected or 0)) if semantic_rejects is not None else None,
                    "reviews": count(usage.get("reviews")),
                    "web_searches": count(usage.get("web_search_requests")),
                    "web_fetches": count(usage.get("web_fetch_requests")),
                    "duration_seconds": duration, "error_class": usage.get("error_class"),
                })
            return result

    async def weekly_report(self, week_end: date | None = None) -> dict | None:
        query = select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-hunt", EventRecord.event_type == "weekly_report",
            EventRecord.acted_on.is_(True),
        )
        if week_end is not None:
            query = query.where(EventRecord.headline == week_end.isoformat())
        async with self._db.session() as session:
            payload = await session.scalar(query.order_by(EventRecord.headline.desc(),
                                                         EventRecord.id.desc()).limit(1))
            return json.loads(payload) if payload else None

    async def save_weekly_report(self, report: dict, at: datetime) -> bool:
        """The independent events row is both the report and its durable completion marker."""
        async with self._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            existing = await session.scalar(select(EventRecord.id).where(
                EventRecord.source == "v2-hunt", EventRecord.event_type == "weekly_report",
                EventRecord.headline == report["week_end"], EventRecord.acted_on.is_(True),
            ).limit(1))
            if existing is not None:
                return False
            session.add(EventRecord(source="v2-hunt", event_type="weekly_report",
                                    headline=report["week_end"], acted_on=True,
                                    content_snippet=json.dumps(report, allow_nan=False),
                                    created_at=_utc(at)))
            await session.commit()
            return True

    async def spend_today(self, today_et: date) -> float:
        start = datetime.combine(today_et, time.min, ET).astimezone(UTC)
        end = datetime.combine(today_et + timedelta(days=1), time.min, ET).astimezone(UTC)
        async with self._db.session() as session:
            return float(await session.scalar(select(func.coalesce(func.sum(JudgeRun.cost_usd), 0)).where(
                JudgeRun.at >= start, JudgeRun.at < end,
            )))
