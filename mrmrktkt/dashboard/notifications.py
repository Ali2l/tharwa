"""Durable v2 notifications, isolated from the trading engines.

The four producer methods only put work in a bounded in-memory queue. The worker
and clock own database and Telegram I/O. ``tick`` and ``flush`` make the same
production paths usable with a fake clock without sleeping in tests.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import shutil
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, time, timedelta
from html import unescape
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select

from mrmrktkt.core.scheduler import (
    ET,
    MarketPhase,
    get_market_close,
    get_market_phase,
    is_trading_day,
)
from mrmrktkt.dashboard import messages as m
from mrmrktkt.dashboard.slack import current_topic, topic_for
from mrmrktkt.storage.models import (
    EventRecord,
    NotificationDelivery,
    NotificationProblem,
    NotificationState,
    SleeveDaily,
)

logger = logging.getLogger(__name__)
SEND_TIMEOUT = 10.0
MAX_WAITING = 50


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _dt(value: str | None) -> datetime | None:
    return _aware(datetime.fromisoformat(value)) if value else None


def _plain(value: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", value))


def _json(value: Any) -> Any:
    if isinstance(value, datetime):
        return _aware(value).isoformat()
    if isinstance(value, dict):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class NotificationCentre:
    """One notification service per bot; sender accepts ``(html, silent=bool)``."""

    def __init__(self, db, sender=None, *, config=None, clock: Callable[[], datetime] | None = None,
                 bootstrap=None) -> None:
        self.db, self.sender, self.bootstrap = db, sender, bootstrap
        self._app_config = config if hasattr(config, "v2") else getattr(bootstrap, "config", None)
        self.config = getattr(config, "telegram", config)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._zone = ZoneInfo(getattr(self.config, "timezone", "Asia/Riyadh"))
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        self._outbound: asyncio.Queue = asyncio.Queue(maxsize=MAX_WAITING)
        self._outbound_keys: set[str] = set()
        self._inflight: set[str] = set()
        self._lock = asyncio.Lock()
        self._db_lock = asyncio.Lock()
        self._worker_task = self._clock_task = self._delivery_task = None
        self._hunt_weekly_task: asyncio.Task | None = None
        self._operator_task: asyncio.Task | None = None
        self._deterministic = True
        self._loaded = False
        self._dirty_problems: set[str] = set()
        self._dirty_deliveries: set[str] = set()
        self._dirty_state = False
        self._deliveries: dict[str, dict] = {}
        self._problems: dict[str, dict] = {}
        self._state: dict[str, Any] = {}
        self._life: dict[str, datetime] = {}
        self._engine_watch: dict[str, datetime] = {}
        self._queued_sends = 0
        self._last_tick = self._accounted_at = self._last_five = None
        self._started = self._stopping = False
        self._started_at: datetime | None = None
        self._pause = {"paused": False, "at": None}
        self._pause_unknown_since: datetime | None = None
        self.health_runner = None
        self.morning = None

    def now(self) -> datetime:
        return _aware(self._clock())

    def feature_started_at(self) -> datetime:
        return _dt(self._state.get("feature_started_at")) or self.now()

    def started_at(self) -> datetime:
        """This process's start, independent of persisted notification history."""
        return self._started_at or self.now()

    def _enqueue(self, kind: str, *args) -> None:
        try:
            self._queue.put_nowait((kind, args))
        except asyncio.QueueFull:
            logger.error("Notification work queue full; dropped %s", kind)

    async def send(self, message: m.Message) -> None:
        """Enqueue a template message without waiting for storage or Telegram."""
        try:
            if not message.html:
                return
            if message.kind == "fragment":
                await self.add_summary_line(message.key or uuid4().hex, message)
                return
            if sum(d["state"] == "waiting" for d in self._deliveries.values()) + self._queued_sends >= MAX_WAITING:
                logger.error("Notification waiting list full; dropped %s", message.key)
                return
            self._queue.put_nowait(("send", (message, None)))
            self._queued_sends += 1
        except Exception:
            logger.exception("Could not enqueue notification")

    async def report(self, key: str, cause: str, facts: dict | None = None) -> None:
        """Record each failed try; cause codes, never error-text matching, set policy."""
        try:
            facts = dict(facts or {})
            self._enqueue("report", str(key), str(cause), _json(facts), self.now())
        except Exception:
            logger.exception("Could not enqueue problem report")

    async def clear(self, key: str) -> None:
        """Resolve a problem, cancelling any undelivered warning for its episode."""
        try:
            self._enqueue("clear", str(key), self.now())
        except Exception:
            logger.exception("Could not enqueue problem recovery")

    async def rearm(self, key: str) -> None:
        """Allow a future threshold crossing to reuse its catalogue message key."""
        try:
            self._enqueue("rearm", str(key))
        except Exception:
            logger.exception("Could not enqueue notification reset")

    def delivery_state(self, key: str) -> str | None:
        return self._deliveries.get(key, {}).get("state")

    def sent_coin_list(self, month: str) -> tuple[str, ...] | None:
        delivery = self._deliveries.get("crypto:coinlist:" + month, {})
        if delivery.get("state") != "sent":
            return None
        metadata = delivery.get("message", {}).get("metadata") or {}
        members = metadata.get("coinlist_members")
        return tuple(members) if isinstance(members, list) else None

    async def add_summary_line(self, key: str, message: m.Message, priority: int = 5) -> None:
        """Keep a keyed template fragment until a morning message is accepted."""
        try:
            self._enqueue("line", str(key), asdict(message), int(priority))
        except Exception:
            logger.exception("Could not enqueue morning note")

    def heartbeat(self, engine: str) -> None:
        """Called only after a finished engine round; no I/O or awaiting."""
        try:
            self._life[str(engine)] = self.now()
            self._engine_watch[str(engine)] = self.now()
            if "problem:bot:stuck" in self._problems and all(
                self.now() - stamp < timedelta(minutes=45) for stamp in self._engine_watch.values()
            ):
                self._enqueue("clear", "problem:bot:stuck", self.now())
        except Exception:
            logger.exception("Could not record engine sign of life")

    async def record_health(self, checks) -> None:
        """Enqueue passed and failed samples; duplicate samples are ignored."""
        try:
            self._enqueue("health", list(checks), self.now())
        except Exception:
            logger.exception("Could not enqueue health checks")

    def open_problems(self) -> list[dict]:
        return copy.deepcopy([p for p in self._problems.values() if not p.get("resolved_at")
                              and not (p.get("domain") == "hunt" and self._hunting_disabled())])

    def _hunting_disabled(self) -> bool:
        hunt = getattr(getattr(getattr(self.bootstrap, "config", None), "v2", None), "hunt", None)
        return getattr(hunt, "enabled", None) is False

    def signs_of_life(self) -> dict[str, datetime]:
        return dict(self._life)

    def jobs_today(self) -> dict:
        return copy.deepcopy(self._state.get("jobs", {}).get(self.now().astimezone(self._zone).date().isoformat(), {}))

    def pause_state(self) -> dict:
        control = getattr(self.bootstrap, "trading_control", None)
        if control is not None:
            self._pause = {"paused": bool(control.paused), "at": control.paused_since}
            if control.unknown_since is not None:
                self._pause_unknown_since = self._pause_unknown_since or self.now()
            else:
                self._pause_unknown_since = None
        result = dict(self._pause)
        if self._pause_unknown_since is not None and result["paused"]:
            result["unknown"] = True
        return result

    def summary_lines(self) -> list[dict]:
        return [{"key": key, "message": m.Message(**item["message"]), "priority": item["priority"]}
                for key, item in self._state.get("summary_lines", {}).items()
                if not (key.startswith("hunt:") and self._hunting_disabled())]

    def mark_job(self, name: str, completed_at: datetime | None = None) -> None:
        try:
            stamp = completed_at or self.now()
            day = stamp.astimezone(self._zone).date().isoformat()
            self._state.setdefault("jobs", {}).setdefault(day, {})[name] = stamp.isoformat()
        except Exception:
            logger.exception("Could not record completed notification job")

    def mark_saved_job(self, name: str, for_date: date) -> None:
        """Expose date-only saved-close evidence without inventing a completion time."""
        try:
            day = self.now().astimezone(self._zone).date().isoformat()
            self._state.setdefault("jobs", {}).setdefault(day, {})[name] = {
                "saved_for": for_date.isoformat(), "observed_at": self.now().isoformat()}
        except Exception:
            logger.exception("Could not record saved notification job")

    async def _save_state(self) -> None:
        if not self._loaded:
            return
        try:
            async with self._db_lock, self.db.session() as session:
                await session.merge(NotificationState(key="centre", payload=_json(self._state)))
                await session.commit()
            self._dirty_state = False
        except Exception:
            self._dirty_state = True
            logger.exception("Notification state awaits writable records")

    async def _save_problem(self, p: dict) -> None:
        if not self._loaded:
            self._dirty_problems.add(p["key"])
            return
        try:
            async with self._db_lock, self.db.session() as session:
                await session.merge(NotificationProblem(key=p["key"], payload=_json(p)))
                await session.commit()
            self._dirty_problems.discard(p["key"])
        except Exception:
            self._dirty_problems.add(p["key"])
            logger.exception("Problem state awaits writable records: %s", p["key"])

    async def _save_delivery(self, key: str) -> None:
        d = self._deliveries[key]
        if not self._loaded:
            self._dirty_deliveries.add(key)
            return
        try:
            async with self._db_lock, self.db.session() as session:
                await session.merge(NotificationDelivery(key=key, state=d["state"], payload=_json(d)))
                await session.commit()
            self._dirty_deliveries.discard(key)
        except Exception:
            self._dirty_deliveries.add(key)
            logger.exception("Delivery state awaits writable records: %s", key)

    async def start(self, run_clock: bool = True) -> None:
        """Load notification state after the control writer restores buying state."""
        if self._started:
            return
        self._started = True
        self._deterministic = not run_clock
        now = self.now()
        self._started_at = now
        control = getattr(self.bootstrap, "trading_control", None)
        try:
            if control is not None:
                if control.db is None:
                    control.db = self.db
                await control.start()
            self.pause_state()
        except Exception:
            logger.exception("Could not observe control startup; continuing notification startup")
        try:
            async with self.db.session() as session:
                state = await session.get(NotificationState, "centre")
                self._state = dict(state.payload) if state else {}
                stop = await session.get(NotificationState, "orderly_stop")
                if stop and stop.payload.get("at"):
                    self._state["stopped_at"] = stop.payload["at"]
                self._deliveries.update({r.key: dict(r.payload) for r in (await session.scalars(select(NotificationDelivery))).all()})
                self._problems = {r.key: dict(r.payload) for r in (await session.scalars(select(NotificationProblem))).all()}
                self._loaded = True
            for key, delivery in list(self._deliveries.items()):
                if delivery.get("rearm_pending"):
                    await self._rearm(key)
            previous = _dt(self._state.get("clock_at"))
            orderly = _dt(self._state.get("stopped_at"))
            first = not self._state.get("feature_started_at")
            self._state.setdefault("feature_started_at", now.isoformat())
            self._state.pop("start_delivery_key", None)
            await self._cancel_unknown_pause_deliveries()
            starts = [] if orderly or first else [
                x for x in self._state.get("starts", []) if now - _dt(x) < timedelta(hours=1)
            ]
            if not first and not orderly:
                starts.append(now.isoformat())
            self._state["starts"] = starts
            loop_at = _dt(self._state.get("restart_alarm_at"))
            sent_at = _dt(self._state.get("start_message_at"))
            message = None
            if self._pause_unknown_since is not None:
                pass  # Do not claim the owner paused buying while its audit is unknown.
            elif len(starts) >= 3:
                if not loop_at or now - loop_at >= timedelta(hours=1):
                    message = m.bot_restarted(m.BotRestartedFacts(now=now, kind="loop", restart_count=len(starts)))
                    self._state["restart_alarm_at"] = now.isoformat()
            elif orderly or ((not loop_at or now - loop_at >= timedelta(hours=1)) and
                             (first or not sent_at or now - sent_at >= timedelta(hours=1))):
                kind = "first" if first else "restart" if orderly else "unexpected"
                job, ran_at, missed_at = "crypto", None, None
                due = self._jobs_in_gap(orderly or previous, now)
                if not first and orderly and due:
                    kind, job, ran_at, missed_at = await self._restart_job(due, now)
                if self._pause["paused"]:
                    kind = "paused"
                message = m.bot_restarted(m.BotRestartedFacts(now=now, kind=kind,
                    downtime=max(timedelta(), now - (orderly or previous)) if previous else None,
                    pause_at=self._pause["at"], no_jobs_due=not due, job=job, ran_at=ran_at,
                    missed_at=missed_at, next_job_at=self._next_job_at(job, now) if kind == "missed" else None))
                self._state["start_message_at"] = now.isoformat()
            self._state["clock_at"] = now.isoformat()
            self._state.pop("stopped_at", None)
            async with self.db.session() as session:
                await session.merge(NotificationState(key="orderly_stop", payload={}))
                await session.commit()
            self._life = {key: _dt(value) for key, value in self._state.get("life", {}).items()}
            self._life["clock"] = now
            if getattr(self.bootstrap, "hold_sleeve", None) is not None:
                self._engine_watch["v2"] = now
            cfg = getattr(getattr(getattr(self.bootstrap, "config", None), "v2", None), "crypto_swing", None)
            if cfg is not None and getattr(cfg, "enabled", False) or getattr(self.bootstrap, "crypto_swing_sleeve", None) is not None:
                self._engine_watch["crypto"] = now
            self._last_tick = self._accounted_at = now
            await self._save_state()
            await self._console_event("bot_started", now, {
                "kind": "start", "strategy": None, "title": "The bot started",
                "detail": "", "severity": "info",
            }, "started:" + now.isoformat())
            gap_start = orderly or previous
            if gap_start is not None and gap_start < now:
                await self._console_event("bot_gap", now, {
                    "from": gap_start.isoformat(), "to": now.isoformat(),
                }, "gap:" + now.isoformat())
            for key, delivery in list(self._deliveries.items()):
                if delivery["state"] == "sent" and not delivery.get("effects_saved"):
                    await self._accepted(key, m.Message(**delivery["message"]), delivery.get("silent", True))
            if message:
                await self._queue_delivery(message)
                if message.key in self._deliveries:
                    self._state["start_delivery_key"] = message.key
                    await self._save_state()
        except Exception:
            logger.exception("Notification centre startup failed; trading notifications remain best effort")
        # A failure creating one worker must not prevent either of the others.
        tasks = [("_worker_task", self._worker, "notification-delivery"),
                 ("_delivery_task", self._delivery_worker, "notification-telegram")]
        if run_clock:
            tasks.append(("_clock_task", self._run_clock, "notification-clock"))
        for attribute, factory, name in tasks:
            for _ in range(2):
                coroutine = None
                try:
                    coroutine = factory()
                    setattr(self, attribute, asyncio.create_task(coroutine, name=name))
                    break
                except Exception:
                    if coroutine is not None:
                        coroutine.close()
                    logger.exception("Could not start %s", name)
        if not run_clock and self._pause_unknown_since is None:
            await self.tick()

    async def _cancel_unknown_pause_deliveries(self) -> None:
        current_key = self._unknown_pause_key()
        for key, delivery in self._deliveries.items():
            if key.startswith("pause:unknown:") and key != current_key:
                if delivery["state"] == "waiting":
                    delivery["state"] = "cancelled"
                    await self._save_delivery(key)
                reminder = self._state.get("reminders", {}).get(key)
                if reminder is not None:
                    reminder["resolved"] = True

    def _unknown_pause_key(self) -> str | None:
        self.pause_state()
        if self._pause_unknown_since is not None:
            return "pause:unknown:" + self._pause_unknown_since.isoformat()
        return None

    async def _retry_unknown_pause(self) -> None:
        """Report the writer's recovery state without owning reads or retries."""
        previous = self._pause_unknown_since
        self.pause_state()
        if self._pause_unknown_since is not None:
            if self.now() - self._pause_unknown_since >= timedelta(minutes=10):
                message = m.bot_restarted(m.BotRestartedFacts(now=self._pause_unknown_since, kind="pause_unknown"))
                await self._queue_delivery(replace(message, key=self._unknown_pause_key()))
            return
        if previous is not None:
            await self._cancel_unknown_pause_deliveries()
            await self._save_state()

    def _jobs_in_gap(self, since: datetime | None, until: datetime) -> list[tuple[datetime, str]]:
        if since is None:
            return []
        jobs = []
        cfg = getattr(getattr(self.bootstrap, "config", None), "v2", None)
        hold_enabled = getattr(getattr(cfg, "hold", None), "enabled", True)
        crypto_enabled = getattr(getattr(cfg, "crypto_swing", None), "enabled", False)
        day = since.astimezone(ET).date()
        while day <= until.astimezone(ET).date():
            ny = datetime.combine(day, time(12), ET)
            if hold_enabled and is_trading_day(ny):
                for hour, minute, name in ((10, 0, "halal"), (16, 10, "close")):
                    stamp = datetime.combine(day, time(hour, minute), ET).astimezone(UTC)
                    if since < stamp <= until:
                        jobs.append((stamp, name))
                # The first US session of the month is also the rebalance day.
                earlier = day.replace(day=1)
                while earlier < day and not is_trading_day(datetime.combine(earlier, time(12), ET)):
                    earlier += timedelta(days=1)
                stamp = datetime.combine(day, time(10), ET).astimezone(UTC)
                if earlier == day and since < stamp <= until:
                    jobs.append((stamp, "rebalance"))
            day += timedelta(days=1)
        day = since.date()
        while day <= until.date():
            stamp = datetime.combine(day, time(0, 5), UTC)
            if crypto_enabled and since < stamp <= until:
                jobs.append((stamp, "crypto"))
            day += timedelta(days=1)
        day = since.astimezone(self._zone).date()
        while day <= until.astimezone(self._zone).date():
            stamp = datetime.combine(day, time.fromisoformat(getattr(self.config, "summary_time", "08:00")), self._zone).astimezone(UTC)
            if since < stamp <= until:
                jobs.append((stamp, "summary"))
            day += timedelta(days=1)
        return sorted(jobs)

    async def _restart_job(self, due, now: datetime) -> tuple[str, str, datetime | None, datetime | None]:
        """Distinguish saved completions, expired jobs and work still eligible to run."""
        pending, missed, completed = [], [], []
        async with self.db.session() as session:
            events = list(await session.scalars(select(EventRecord).where(
                EventRecord.created_at >= due[0][0].replace(tzinfo=None),
                EventRecord.event_type.in_(["daily_run", "daily_report", "off_list_complete", "rebalance_complete"]))))
            daily = list(await session.scalars(select(SleeveDaily).where(SleeveDaily.sleeve == "hold")))
        for stamp, name in due:
            match = None
            if name == "summary":
                day = stamp.astimezone(self._zone).date().isoformat()
                previous_month = (date.fromisoformat(day).replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
                keys = (f"daily:{day}", "month:" + previous_month) if day.endswith("-01") else (f"daily:{day}",)
                accepted = next((self._deliveries[k] for k in keys if k in self._deliveries and self._deliveries[k]["state"] == "sent"), None)
                match = _dt(accepted.get("sent_at")) if accepted else None
                expired = now.astimezone(self._zone).date() > stamp.astimezone(self._zone).date() or now.astimezone(self._zone).hour >= 14
            elif name == "close":
                match = stamp if any(row.date == stamp.astimezone(ET).date().isoformat() for row in daily) else None
                expired = now.astimezone(ET).date() > stamp.astimezone(ET).date()
            else:
                kinds = {"crypto": ("daily_run", "daily_report"), "halal": ("off_list_complete",), "rebalance": ("rebalance_complete",)}[name]
                def belongs(event, stamp=stamp, name=name):
                    at = _aware(event.created_at)
                    return (at.date() == stamp.date() if name == "crypto" else at.astimezone(ET).date() == stamp.astimezone(ET).date())
                found = []
                for event in events:
                    if event.event_type not in kinds or not belongs(event):
                        continue
                    if name == "crypto":
                        if event.source != "v2-crypto":
                            continue
                        try:
                            payload = json.loads(event.content_snippet or "{}")
                        except (TypeError, ValueError):
                            continue
                        if event.event_type == "daily_run" and payload.get("status") != "completed":
                            continue
                        if event.event_type == "daily_report" and payload.get("aborted_reason"):
                            continue
                    found.append(event)
                match = _aware(found[-1].created_at) if found else None
                expired = (now.date() > stamp.date() if name == "crypto" else now.astimezone(ET).date() > stamp.astimezone(ET).date())
            if match:
                completed.append((name, match, stamp))
            elif expired:
                missed.append((stamp, name))
            else:
                pending.append(name)
        if missed:
            stamp, name = max(missed)
            return "missed", name, None, stamp
        if pending:
            return "pending", pending[0], None, None
        # A saved daily row proves completion but has no actual completion instant.
        # Likewise a gap with several jobs cannot truthfully say nothing else was due.
        if len(due) == 1 and completed and completed[0][0] != "close" and completed[0][1] > completed[0][2]:
            return "late", completed[0][0], completed[0][1], None
        return "restart", "crypto", None, None

    def _next_job_at(self, job: str, now: datetime) -> datetime:
        if job == "crypto":
            return datetime.combine(now.date() + timedelta(days=1), time(0, 5), UTC)
        if job == "summary":
            return datetime.combine(now.astimezone(self._zone).date() + timedelta(days=1),
                time.fromisoformat(getattr(self.config, "summary_time", "08:00")), self._zone).astimezone(UTC)
        day = now.astimezone(ET).date()
        hour = time(16, 10) if job == "close" else time(10)
        if job == "rebalance":
            from mrmrktkt.dashboard.v2_views import next_rebalance_date
            scheduled = date.fromisoformat(next_rebalance_date(day, False))
            day = date.fromisoformat(next_rebalance_date(day, datetime.combine(scheduled, hour, ET) <= now))
        while not is_trading_day(datetime.combine(day, time(12), ET)) or datetime.combine(day, hour, ET) <= now:
            day += timedelta(days=1)
        return datetime.combine(day, hour, ET).astimezone(UTC)

    async def mark_stopping(self) -> None:
        """Persist before any network call or other shutdown work."""
        if self._stopping:
            return
        self._stopping = True
        self._state["stopped_at"] = self.now().isoformat()
        try:
            async with self.db.session() as session:
                await session.merge(NotificationState(key="orderly_stop", payload={"at": self._state["stopped_at"]}))
                await session.commit()
            await self._console_event("bot_stopped", _dt(self._state["stopped_at"]), {
                "kind": "stop", "strategy": None, "title": "The bot stopped",
                "detail": "", "severity": "info",
            }, "stopped:" + self._state["stopped_at"])
        except Exception:
            logger.exception("Could not save orderly-stop marker")

    async def stop(self) -> None:
        await self.mark_stopping()
        tasks = (self._clock_task, self._worker_task, self._delivery_task,
                 self._hunt_weekly_task, self._operator_task)
        for task in tasks:
            if task is not None:
                task.cancel()
        try:
            async with asyncio.timeout(3):
                await asyncio.gather(*(t for t in tasks if t), return_exceptions=True)
                message = m.bot_restarted(m.BotRestartedFacts(now=self.now(), kind="stop"))
                if self.sender is None:
                    logger.info("NOTIFICATION %s", _plain(message.html))
                else:
                    await self.sender(message.html, silent=True)
        except Exception:
            logger.info("Stop notification was not delivered before shutdown", exc_info=True)

    async def _worker(self) -> None:
        while True:
            kind, args = await self._queue.get()
            try:
                async with self._lock:
                    await self._process(kind, args)
            except Exception:
                logger.exception("Notification work failed: %s", kind)
            finally:
                if kind == "send":
                    self._queued_sends = max(0, self._queued_sends - 1)
                self._queue.task_done()

    async def flush(self, *, deliveries: bool = True) -> None:
        """Wait for queued work in tests/startup, never used by trading producers."""
        if self._worker_task is not None and not self._worker_task.done():
            await self._queue.join()
            if deliveries:
                await self._flush_deliveries()
            return
        while not self._queue.empty():
            kind, args = self._queue.get_nowait()
            try:
                async with self._lock:
                    await self._process(kind, args)
            except Exception:
                logger.exception("Notification work failed: %s", kind)
            finally:
                if kind == "send":
                    self._queued_sends = max(0, self._queued_sends - 1)
                self._queue.task_done()
        if deliveries:
            await self._flush_deliveries()

    async def _flush_deliveries(self) -> None:
        if self._delivery_task is not None and not self._delivery_task.done():
            await self._outbound.join()
        else:
            while not self._outbound.empty():
                key = self._outbound.get_nowait()
                try:
                    await self._deliver(key)
                finally:
                    self._outbound_keys.discard(key)
                    self._outbound.task_done()

    def _schedule_delivery(self, key: str) -> None:
        if key not in self._outbound_keys:
            try:
                self._outbound.put_nowait(key)
                self._outbound_keys.add(key)
            except asyncio.QueueFull:
                logger.warning("Delivery queue busy; %s remains stored for retry", key)

    async def _delivery_worker(self) -> None:
        while True:
            key = await self._outbound.get()
            try:
                await self._deliver(key)
            except Exception:
                logger.exception("Stored notification delivery failed: %s", key)
            finally:
                self._outbound_keys.discard(key)
                self._outbound.task_done()

    async def _process(self, kind: str, args: tuple) -> None:
        if kind == "send":
            await self._queue_delivery(*args)
        elif kind == "report":
            await self._report(*args)
        elif kind == "clear":
            await self._clear(*args)
        elif kind == "health":
            await self._health(*args)
        elif kind == "rearm":
            await self._rearm(*args)
        elif kind == "line":
            key, message, priority = args
            notes = self._state.setdefault("summary_lines", {})
            if not message.get("html"):
                notes.pop(key, None)
                await self._save_state()
            elif (message.get("metadata") or {}).get("summary_once") and key in self._state.get("consumed_summary_lines", {}):
                return
            elif key in notes or len(notes) < MAX_WAITING:
                notes[key] = {"message": message, "priority": priority}
                await self._save_state()

    def _quiet(self, now: datetime) -> bool:
        start = time.fromisoformat(getattr(self.config, "quiet_hours_start", "23:00"))
        end = time.fromisoformat(getattr(self.config, "quiet_hours_end", "08:00"))
        current = now.astimezone(self._zone).time().replace(tzinfo=None)
        return start <= current < end if start < end else current >= start or current < end if start != end else False

    async def _queue_delivery(self, message: m.Message, metadata: dict | None = None) -> None:
        if not message.html or message.kind == "fragment":
            return
        key = message.key or f"message:{uuid4().hex}"
        existing = self._deliveries.get(key)
        now = self.now()
        retry_problem = None
        if existing and existing["state"] == "expired" and key not in self._inflight:
            saved = existing.get("metadata", {})
            problem = self._problems.get(saved.get("problem"))
            if (problem and not problem.get("resolved_at")
                    and problem["episode"] == saved.get("episode")
                    and (problem.get("announcement_due_at") or problem.get("escalation_due_at"))
                    and not problem.get("escalated_at" if saved.get("stage") == "escalation" else "announced_at")
                    and now - _dt(existing["created_at"]) >= timedelta(hours=1)):
                retry_problem = existing
        if existing and existing.get("rearm_pending"):
            existing["next_delivery"] = {"message": asdict(message), "metadata": metadata}
            await self._save_delivery(key)
            return
        if existing and existing["state"] != "rearmed" and retry_problem is None:
            return
        if sum(d["state"] == "waiting" for d in self._deliveries.values()) >= MAX_WAITING:
            logger.error("Notification waiting list full; dropped %s", key)
            return
        expiry = now + timedelta(hours=6)
        if key.startswith(("daily:", "month:")):
            expiry = datetime.combine(now.astimezone(self._zone).date(), time(14), self._zone).astimezone(UTC)
        # Already accepted Telegram parts retain their original message and
        # offsets, even when later problem facts changed during the outage.
        parts_sent = retry_problem.get("parts_sent", 0) if retry_problem else 0
        payload = retry_problem["message"] if parts_sent else asdict(message)
        self._deliveries[key] = {"state": "waiting", "message": payload, "created_at": now.isoformat(),
                                 "expires_at": expiry.isoformat(), "last_attempt": None, "parts_sent": parts_sent,
                                 "metadata": {**(message.metadata or {}), **(metadata or {})}}
        await self._save_delivery(key)
        self._schedule_delivery(key)

    async def _rearm(self, key: str) -> None:
        for reminder in self._state.get("reminders", {}).values():
            if reminder.get("problem") == key:
                reminder["resolved"] = True
        self._state.get("summary_lines", {}).pop(key, None)
        delivery = self._deliveries.get(key)
        if delivery:
            if key in self._inflight:
                delivery["rearm_pending"] = True
                await self._save_delivery(key)
            else:
                following = delivery.pop("next_delivery", None)
                delivery.pop("rearm_pending", None)
                delivery["state"] = "rearmed"
                await self._save_delivery(key)
                if following:
                    await self._queue_delivery(m.Message(**following["message"]), following["metadata"])
        await self._save_state()

    async def _deliver(self, key: str) -> None:
        if key in self._inflight:
            return
        self._inflight.add(key)
        try:
            await self._deliver_one(key)
        finally:
            self._inflight.discard(key)
            if self._deliveries[key].get("rearm_pending"):
                await self._rearm(key)
                if self._deliveries[key]["state"] == "waiting":
                    # This key is still owned by the current outbound worker.
                    # Its ordinary scheduling flag is released after we return.
                    await self._deliver(key)

    async def _deliver_one(self, key: str) -> None:
        d = self._deliveries[key]
        if d["state"] != "waiting":
            return
        if key.startswith("pause:unknown:") and (key != self._unknown_pause_key() or not self.pause_state()["paused"]):
            d["state"] = "cancelled"
            await self._save_delivery(key)
            return
        if not self._loaded and not key.startswith("pause:unknown:"):
            # Never overwrite or resend a durable key before its status can be read.
            # The unreadable-audit warning has a unique key for this start and
            # must remain deliverable while all database reads are unavailable.
            return
        if key.startswith("hunt:week:"):
            # Cancel obsolete queued pushes after an upgrade/restart as well.
            # The whole-bot weekly report is the sole weekly delivery now.
            d["state"] = "cancelled"
            await self._save_delivery(key)
            return
        now = self.now()
        request_id = d["metadata"].get("owner_request")
        if request_id is not None:
            from mrmrktkt.dashboard.console import get_request

            row = await get_request(self.db, request_id)
            if row is None or row["status"] != "open" or row.get("announced_at"):
                d["state"] = "cancelled"
                await self._save_delivery(key)
                return
            if not d["parts_sent"]:
                current = m.owner_request(row)
                d["message"] = asdict(current)
                d["metadata"].update(current.metadata or {})
            if row["urgency"] != "urgent" and self._quiet(now):
                return
        reminder_keys = d["metadata"].get("reminders")
        if reminder_keys:
            valid, items = self._reminder_contents(reminder_keys)
            if not items:
                d["state"] = "cancelled"
                await self._save_delivery(key)
                return
            d["message"] = asdict(m.needs_you_reminder(m.NeedsYouReminderFacts(now=now, items=tuple(items))))
            d["metadata"]["reminders"] = valid
        if request_id is None and now >= _dt(d["expires_at"]):
            d["state"] = "expired"
            logger.warning("Notification expired without delivery: %s", key)
            await self._save_delivery(key)
            return
        if self._hunting_disabled() and key.startswith(("hunt:", "warn:hunt:", "problem:hunt:", "fixed:problem:hunt:")):
            return
        start_key = d["metadata"].get("after_start")
        if start_key and self._deliveries.get(start_key, {}).get("state") == "waiting":
            return
        if any(self._deliveries.get(dependency, {}).get("state") == "waiting"
               for dependency in d["metadata"].get("after_morning", ())):
            return
        message = m.Message(**d["message"])
        silent = message.silent or self._quiet(now)
        if request_id is not None:
            silent = not d["metadata"].get("urgent_request", False)
        d["last_attempt"] = now.isoformat()
        d["silent"] = silent
        if self.sender is None:
            logger.info("NOTIFICATION %s", _plain(message.html))
            d["state"] = "logged"
            await self._save_delivery(key)
            return
        from mrmrktkt.dashboard.telegram import _message_parts
        parts = _message_parts(message.html)
        token = current_topic.set(topic_for(message.key, message.mark))
        try:
            for part in parts[d["parts_sent"]:]:
                accepted = await asyncio.wait_for(self.sender(part, silent=silent), timeout=SEND_TIMEOUT)
                if not accepted:
                    await self._save_delivery(key)
                    return
                d["parts_sent"] += 1
                # Checkpoint each accepted part so a later-part failure cannot duplicate it.
                await self._save_delivery(key)
        except Exception:
            logger.exception("Telegram delivery failed: %s", key)
            return
        finally:
            current_topic.reset(token)
        d["state"] = "sent"
        d["sent_at"] = now.isoformat()
        await self._save_delivery(key)
        await self._accepted(key, message, silent)

    async def _accepted(self, key: str, message: m.Message, silent: bool) -> None:
        metadata = self._deliveries[key]["metadata"]
        if metadata.get("owner_request") is not None:
            from mrmrktkt.dashboard.console import mark_announced

            await mark_announced(self.db, metadata["owner_request"],
                                 now=_dt(self._deliveries[key].get("sent_at")) or self.now())
        problem_key = metadata.get("problem")
        p = self._problems.get(problem_key)
        if p is not None and p["episode"] == metadata.get("episode"):
            field = "escalated_at" if metadata.get("stage") == "escalation" else "announced_at"
            p[field] = p.get(field) or self._deliveries[key].get("sent_at", self.now().isoformat())
            p["level"] = message.severity
            p["announced_silently"] = bool(message.severity == "alarm" and silent and not message.silent)
            await self._save_problem(p)
        unknown_pause_cleared = key.startswith("pause:unknown:") and (key != self._unknown_pause_key() or not self.pause_state()["paused"])
        if message.severity == "alarm" and silent and not message.silent and not key.startswith("remind:") and not (p and p.get("resolved_at")) and not unknown_pause_cleared and not self._deliveries[key].get("rearm_pending"):
            reminders = self._state.setdefault("reminders", {})
            if key not in reminders or reminders[key].get("resolved"):
                reminders[key] = {"problem": problem_key or message.key, "episode": metadata.get("episode"),
                                  "at": self.now().isoformat(), "message": asdict(message), "reminded": False}
        for reminder in metadata.get("reminders", []):
            if reminder in self._state.get("reminders", {}):
                self._state["reminders"][reminder]["reminded"] = True
        for note in metadata.get("summary_once_keys", []):
            self._state.setdefault("consumed_summary_lines", {})[note] = self.now().isoformat()
            self._state.get("summary_lines", {}).pop(note, None)
        if key.startswith(("daily:", "month:")):
            for note in metadata.get("summary_lines", []):
                saved = self._state.get("summary_lines", {}).pop(note, None)
                if saved and (saved["message"].get("metadata") or {}).get("summary_once"):
                    self._state.setdefault("consumed_summary_lines", {})[note] = self.now().isoformat()
            self.mark_job("summary")
        await self._save_state()
        if p and p["episode"] == metadata.get("episode") and p.get("resolved_at"):
            # A successful HTTP request cannot be withdrawn when recovery happens
            # while it is in flight. Close that now-accepted alarm with its receipt.
            await self._clear(p["key"], _dt(p["resolved_at"]), accepted_after_clear=True)
        self._deliveries[key]["effects_saved"] = not self._dirty_state and problem_key not in self._dirty_problems
        await self._save_delivery(key)

    def _account_runtime(self, now: datetime) -> None:
        if self._accounted_at is None:
            self._accounted_at = now
            return
        if now <= self._accounted_at:
            return
        seconds = max(0, (now - self._accounted_at).total_seconds())
        if seconds <= 600:
            for p in self._problems.values():
                if p.get("resolved_at") or p.get("domain") == "hunt" and self._hunting_disabled():
                    continue
                p["active_seconds"] += seconds
                local_day = now.astimezone(ET).date()
                opens = datetime.combine(local_day, time(9, 30), ET).astimezone(UTC)
                closes = datetime.combine(local_day, get_market_close(local_day), ET).astimezone(UTC)
                if is_trading_day(opens):
                    market_seconds = max(0, (min(now, closes) - max(self._accounted_at, opens)).total_seconds())
                    p["market_seconds"] = p.get("market_seconds", 0) + market_seconds
                # Count session/night boundaries only inside an observed running interval.
                if p.get("domain") == "crypto":
                    boundary = datetime.combine(now.date(), time(3), UTC)
                    if self._accounted_at < boundary <= now:
                        p["missed_days"] = p.get("missed_days", 0) + 1
                else:
                    boundary = closes
                    if self._accounted_at < boundary <= now and is_trading_day(boundary):
                        p["missed_days"] = p.get("missed_days", 0) + 1
        self._accounted_at = now

    async def _report(self, key: str, cause: str, facts: dict, now: datetime) -> None:
        self._account_runtime(now)
        if cause in {"tidied", "closed", "off"}:
            return
        if cause == "close" and any(
            problem.get("cause") == "valuation_unavailable" and not problem.get("resolved_at")
            and problem.get("facts", {}).get("strategy") == facts.get("strategy")
            for problem in self._problems.values()
        ):
            await self._clear(key, now)
            return
        p = self._problems.get(key)
        opened = not p or bool(p.get("resolved_at"))
        if not p or p.get("resolved_at"):
            p = {"key": key, "cause": cause, "facts": facts, "episode": uuid4().hex,
                 "first_seen": now.isoformat(), "last_seen": now.isoformat(),
                 "announced_at": None, "escalated_at": None, "resolved_at": None,
                 "announced_silently": False, "level": "warning", "active_seconds": 0,
                 "market_seconds": 0, "failed_at_seconds": 0, "missed_days": 0,
                 "domain": facts.get("domain", "crypto" if "crypto" in key else
                                     "hunt" if key == "close:hunt" or key.startswith("problem:hunt:") else "hold")}
            self._problems[key] = p
        self._log_problem(p, cause, facts, now)
        if p["cause"] == cause:
            facts = {**p["facts"], **facts}
        p["last_seen"], p["cause"], p["facts"] = now.isoformat(), cause, facts
        p["failed_at_seconds"] = p["active_seconds"]
        await self._save_problem(p)
        if cause == "valuation_unavailable" and facts.get("strategy") in {"Hold", "Hunting"}:
            await self._clear("close:" + {"Hold": "hold", "Hunting": "hunt"}[facts["strategy"]], now)
        if opened:
            await self._problem_event(p, now, fixed=False)
        if key == "problem:crypto:run":
            await self._crypto_request(cause == "crypto_keys", now)
        await self._evaluate(p)

    def _log_problem(self, p: dict, cause: str, facts: dict, now: datetime) -> None:
        raw = " ".join(str(facts.get("raw_text", facts.get("raw", cause))).splitlines())
        last = _dt(p.get("logged_at"))
        if last is None or now - last >= timedelta(hours=1) or raw != p.get("logged_raw") or cause != p.get("logged_cause"):
            logger.warning("PROBLEM %s %s", p["key"], raw)
            p.update(logged_at=now.isoformat(), logged_raw=raw, logged_cause=cause)

    async def _evaluate(self, p: dict) -> None:
        if p.get("resolved_at") or p.get("domain") == "hunt" and self._hunting_disabled():
            return
        cause, facts = p["cause"], p["facts"]
        elapsed = p["active_seconds"]
        immediate = cause in {"mismatch", "foreign_holding", "refused", "ownership", "stuck"}
        crypto_protection = p["domain"] == "crypto" and cause in {"crypto_keys", "crypto_account", "mismatch"}
        immediate |= crypto_protection
        health = facts.get("health_check")
        if cause == "backup":
            announce, escalate = True, False
        elif cause == "comparison_waiting":
            announce, escalate = facts.get("days", 0) >= 14, False
        elif cause == "valuation_unavailable":
            announce, escalate = facts.get("days", 0) >= 2, False
        elif health:
            announce = facts.get("failures", 0) >= 3 and health not in {"memory", "internet"}
            if health == "broker":
                announce = announce and get_market_phase(self.now()) == MarketPhase.MARKET_OPEN
            escalate = health == "broker" and p.get("market_seconds", 0) >= 7200
            escalate |= health == "disk_space" and facts.get("free_gb", 5) < 1
        elif cause == "stale":
            announce = facts.get("age_days", 0) >= 9
            escalate = facts.get("age_days", 0) >= 23
        elif cause == "close":
            announce = facts.get("days", 0) >= 2
            escalate = announce
        elif crypto_protection:
            announce, escalate = True, False
        elif p["domain"] == "crypto":
            announce = facts.get("nights", p.get("missed_days", 0)) >= 2
            escalate = announce
        else:
            announce = immediate or p.get("failed_at_seconds", 0) >= 1800
            hand = (cause in {"other_orders", "order_unclear", "unknown"}
                    or facts.get("escalate_after_hours") == 2
                    or facts.get("catalogue") == "hunt_recovery_aborted")
            escalate = not immediate and (elapsed >= 7200 if hand else p.get("missed_days", 0) >= 2)
        announce |= bool(p.get("announcement_due_at"))
        escalate |= bool(p.get("escalation_due_at"))
        if not announce and not escalate:
            return
        # Once escalated, keep that delivery identity even if a later report
        # changes the cause to one that would normally announce immediately.
        stage = "escalation" if p.get("escalation_due_at") or escalate and not immediate else "announcement"
        if stage == "escalation" and p.get("escalated_at") or stage == "announcement" and p.get("announced_at"):
            return
        if p.get("level") == "alarm" and p.get("announced_at"):
            return
        message = self._problem_message(p, alarm=bool(immediate or escalate))
        if not message.html or message.kind == "fragment":
            return
        due_field = "escalation_due_at" if stage == "escalation" else "announcement_due_at"
        if not p.get(due_field):
            p[due_field] = self.now().isoformat()
            p["threshold_level"] = message.severity
            # Summary eligibility is independent of queue space or Telegram.
            await self._save_problem(p)
        delivery_key = f"{p['key']}:{p['episode']}:{stage}"
        if stage == "escalation":
            old_key = f"{p['key']}:{p['episode']}:announcement"
            if old_key in self._deliveries and self._deliveries[old_key]["state"] == "waiting":
                self._deliveries[old_key]["state"] = "cancelled"
                await self._save_delivery(old_key)
        await self._queue_delivery(replace(message, key=delivery_key),
            {"problem": p["key"], "episode": p["episode"], "stage": stage})

    def _problem_message(self, p: dict, *, alarm: bool) -> m.Message:
        facts, cause = p["facts"], p["cause"]
        minutes = max(15, int(p["active_seconds"] // 60))
        if cause == "backup":
            return m.backup_problem()
        if cause == "comparison_waiting":
            return m.comparison_waiting(facts.get("strategy", "Hold"))
        if cause == "valuation_unavailable":
            return m.valuation_unavailable(facts.get("strategy", "Hold"), facts.get("days", 0),
                                           facts.get("symbols", ()))
        if facts.get("health_check"):
            return m.health_check_alert(m.HealthCheckAlertFacts(check=facts["health_check"],
                minutes=max(120, int(p.get("market_seconds", 0) // 60)) if alarm and facts["health_check"] == "broker" else min(minutes, 119) if facts["health_check"] == "broker" else minutes,
                market_open=get_market_phase(self.now()) == MarketPhase.MARKET_OPEN,
                free_gb=facts.get("free_gb")))
        if cause == "stuck":
            return m.bot_stuck(m.BotStuckFacts(minutes=max(45, int(facts.get("stalled_seconds", 0) // 60)),
                crypto_since=_dt(p["first_seen"]) if facts.get("engine") == "crypto" else None))
        if cause == "close":
            return m.close_not_recorded(m.CloseNotRecordedFacts(strategy=facts.get("strategy", "Hold"),
                days=max(2, facts.get("days", 2)), cause_code=facts.get("cause_code", "unknown")))
        if facts.get("catalogue") == "launch_announcement" or p["domain"] == "launch":
            return m.launch_announcement(m.LaunchAnnouncementFacts(
                stage="alarm" if alarm else "warning", cause_code=cause))
        if cause == "stale":
            return m.halal_list_stale(m.HalalListStaleFacts(
                now=self.now(), age_days=facts.get("age_days", 0),
                limit_date=_dt(facts.get("limit_date"))))
        if p["domain"] == "crypto":
            return m.crypto_daily_run_failed(m.CryptoDailyRunFailedFacts(
                nights=max(2, facts.get("nights", p.get("missed_days", 2))), cause_code=cause,
                coins_held=facts.get("coins_held"),
                mismatch_coins=tuple(item["symbol"] for item in facts.get("mismatches", ())
                                     if isinstance(item, dict) and item.get("symbol")),
                foreign_orders=tuple(item.get("symbol", "coin") if isinstance(item, dict) else str(item)
                                     for item in facts.get("foreign_orders", ()))))
        if cause == "refused" and facts.get("side") and facts.get("symbol"):
            return m.ledger_refused_fill(m.LedgerRefusedFillFacts(
                strategy=facts.get("strategy", "Hold"), side=facts["side"], symbol=facts["symbol"],
                shares=facts.get("shares"), amount=facts.get("amount"), reason=facts.get("reason", "unknown")))
        if p["domain"] == "hunt" and cause != "ownership" and (cause == "order_unclear" or facts.get("catalogue") == "hunt_recovery_aborted"):
            return m.hunt_recovery_aborted(m.HuntRecoveryAbortedFacts(symbol=facts.get("symbol", "stock"), enabled=True,
                stage="alarm" if alarm else "warning", hold_waits=facts.get("hold_waits", cause == "order_unclear")))
        if p["domain"] == "hunt" and cause not in {"mismatch", "foreign_holding"}:
            return m.hunt_cycle_report(m.HuntCycleReportFacts(now=self.now(), enabled=True,
                event="blocked", cause_code=cause, stage="alarm" if alarm else "warning",
                had_fills=facts.get("had_fills", False)))
        if (cause == "partial" and facts.get("job") == "halal_check"
                and facts.get("partial_side") == "sell" and not alarm):
            filled, requested = facts.get("filled_shares"), facts.get("requested_shares")
            remaining = max(0, requested - filled) if filled is not None and requested is not None else None
            result = (m.Change(facts["result_amount"], facts.get("result_pct"))
                      if facts.get("result_amount") is not None else None)
            sale = m.Sale(symbol=facts.get("symbol", "stock"), shares=filled,
                          original_shares=requested, proceeds=facts.get("proceeds"), result=result)
            return m.hold_offlist_exit(m.HoldOfflistExitFacts(
                now=self.now(), sales=(sale,), partial=True, remaining_shares=remaining,
                globally_paused=facts.get("globally_paused", False), earlier_sale_during_pause=facts.get("earlier_sale_during_pause", False),
                retry_at=_dt(facts.get("retry_at"))))
        if (facts.get("job") == "rebalance" or cause == "partial") and cause not in {"mismatch", "foreign_holding", "refused"}:
            return m.hold_rebalance_failed(m.HoldRebalanceFailedFacts(
                now=self.now(), cause_code=cause, symbol=facts.get("symbol"),
                stage="alarm" if alarm else "warning", days=max(2, p.get("missed_days", 2)),
                since=_dt(p["first_seen"]), halal_check_waits=facts.get("halal_check_waits", False),
                done_count=facts.get("done_count"), planned_count=facts.get("planned_count"),
                cash=facts.get("cash"), retry_at=_dt(facts.get("retry_at")),
                partial_side=facts.get("partial_side"), filled_shares=facts.get("filled_shares"),
                requested_shares=facts.get("requested_shares")))
        mismatches = tuple(m.ShareMismatch(**item) if isinstance(item, dict)
                           else m.ShareMismatch(symbol=item[0], recorded=item[1], alpaca=item[2])
                           for item in facts.get("mismatches", ()))
        return m.hold_offlist_check_failed(m.HoldOfflistCheckFailedFacts(now=self.now(), cause_code=cause,
            symbol=facts.get("symbol"), mismatches=mismatches,
            hunting_blocked=facts.get("hunting_blocked", False), escalated=alarm,
            days=max(2, p.get("missed_days", 2)), since=_dt(p["first_seen"])))

    async def _clear(self, key: str, now: datetime, *, accepted_after_clear: bool = False) -> None:
        self._account_runtime(now)
        if key.endswith(":safety_pause"):
            await self._rearm(key)
        p = self._problems.get(key)
        for dkey, delivery in self._deliveries.items():
            metadata = delivery["metadata"]
            if delivery["state"] == "waiting" and (metadata.get("problem") == key or dkey == key):
                delivery["state"] = "cancelled"
                await self._save_delivery(dkey)
        for reminder in self._state.get("reminders", {}).values():
            if reminder["problem"] == key:
                reminder["resolved"] = True
        if not p or p.get("resolved_at") and not accepted_after_clear:
            await self._save_state()
            return
        p["resolved_at"] = now.isoformat()
        await self._save_problem(p)
        replaced_close = p["cause"] == "close" and any(
            problem.get("cause") == "valuation_unavailable"
            and not problem.get("resolved_at")
            and problem.get("facts", {}).get("strategy") == p["facts"].get("strategy")
            for problem in self._problems.values()
        )
        if not replaced_close:
            await self._problem_event(p, now, fixed=True)
        if key == "problem:crypto:run":
            await self._crypto_request(False, now)
        health = p["facts"].get("health_check")
        announced = bool(p.get("announced_at") or p.get("escalated_at"))
        if replaced_close:
            # A named holding-price issue supersedes this generic missing close;
            # clearing the duplicate does not prove that a close was saved.
            message = m.Message("", kind="fragment")
        elif p["cause"] == "backup":
            message = m.backup_problem(recovered=True) if announced else m.Message("", kind="fragment")
        elif p["cause"] == "comparison_waiting":
            message = (m.comparison_waiting(p["facts"].get("strategy", "Hold"), recovered=True)
                       if announced else m.Message("", kind="fragment"))
        elif p["cause"] == "valuation_unavailable":
            message = (m.valuation_unavailable(p["facts"].get("strategy", "Hold"),
                       p["facts"].get("days", 0), p["facts"].get("symbols", ()), recovered=True)
                       if announced else m.Message("", kind="fragment"))
        elif health:
            if not announced and not (health == "internet" and p["facts"].get("failures", 0) >= 3):
                return
            message = m.health_check_alert(m.HealthCheckAlertFacts(check=health,
                minutes=max(15, int(p["active_seconds"] // 60)), recovered=True))
        elif p["cause"] == "stale":
            message = (m.halal_list_stale(m.HalalListStaleFacts(
                now=now, age_days=0, updated_at=_dt(p["facts"].get("updated_at")) or now))
                if announced else m.Message("", kind="fragment"))
        elif p["cause"] == "stuck":
            duration = p["active_seconds"] + p["facts"].get("initial_stall_seconds", 2700)
            message = m.bot_stuck(m.BotStuckFacts(minutes=int(duration // 60), recovered=True)) if announced else m.Message("", kind="fragment")
        elif p["domain"] == "hunt" and p["cause"] != "ownership" and (p["cause"] == "order_unclear" or p["facts"].get("catalogue") == "hunt_recovery_aborted"):
            side = "sold" if p["facts"].get("side") in {"sell", "sold"} else "bought"
            message = (m.hunt_recovery_aborted(m.HuntRecoveryAbortedFacts(
                symbol=p["facts"].get("symbol", "stock"), enabled=True, stage="fixed",
                shares=p["facts"].get("shares"), side=side,
                hold_waits=p["facts"].get("hold_waits", p["cause"] == "order_unclear"),
            )) if announced else m.Message("", kind="fragment"))
        else:
            cause = {"other_orders": "orders", "order_unclear": "orders", "foreign_holding": "mismatch", "price": "prices"}.get(p["cause"], p["cause"])
            if p["domain"] == "crypto":
                cause = "crypto"
            message = m.problem_fixed(m.ProblemFixedFacts(problem_key=key, kind=cause,
                announced=announced, was_alarm=p["level"] == "alarm", receipt_follows=p["facts"].get("receipt_follows", False),
                duration=timedelta(seconds=p["active_seconds"]), strategy=p["facts"].get("strategy", "Hold")))
        await self._queue_delivery(replace(message, key=f"fixed:{key}:{p['episode']}"))
        await self._save_state()

    async def _health(self, checks, now: datetime) -> None:
        self._account_runtime(now)
        samples = self._state.setdefault("health", {})
        for check in checks:
            name = check.name
            last = samples.get(name, {})
            if _dt(last.get("sample_at")) and now - _dt(last["sample_at"]) < timedelta(minutes=5):
                continue
            healthy = bool(check.is_healthy)
            failures = 0 if healthy else last.get("failures", 0) + 1
            samples[name] = {"sample_at": now.isoformat(), "healthy": healthy,
                             "message": check.message, "failures": failures}
            if name == "memory":
                continue
            key = f"problem:health:{name}"
            if healthy:
                await self._clear(key, now)
                continue
            facts = {"health_check": name, "failures": failures, "raw_text": check.message}
            if name == "disk_space":
                # Use the measurement, never extract a cause from raw error text.
                facts["free_gb"] = getattr(check, "details", {}).get("free_gb", getattr(check, "free_gb", None))
                if facts["free_gb"] is None:
                    facts["free_gb"] = shutil.disk_usage(Path.home()).free / 1024 ** 3
            await self._report(key, name, facts, now)
        await self._save_state()

    async def _run_clock(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("Notification clock tick failed")
            await asyncio.sleep(60)

    async def tick(self) -> None:
        """One clock iteration; individual failures cannot stop future ticks."""
        try:
            await self._retry_unknown_pause()
        except Exception:
            logger.exception("Unknown pause recovery failed")
        try:
            if not self._loaded:
                await self._recover_initial_load()
            await self.flush(deliveries=False)
            async with self._lock:
                now = self.now()
                suspended = self._last_tick is not None and now - self._last_tick > timedelta(minutes=10)
                if suspended:
                    gap = now - self._last_tick
                    await self._console_event("bot_gap", now, {
                        "from": self._last_tick.isoformat(), "to": now.isoformat(),
                    }, "gap:" + now.isoformat())
                    logger.info("Notification clock resumed after %s; treating gap as downtime", gap)
                    self._engine_watch = {key: value + gap for key, value in self._engine_watch.items()}
                    self._accounted_at = now
                    for health in self._state.get("health", {}).values():
                        health["failures"] = 0
                        health.pop("sample_at", None)
                self._account_runtime(now)
                self._last_tick = now
                try:
                    await self._console_clock(now)
                except Exception:
                    logger.exception("Owner console clock step failed")
                for key in list(self._dirty_problems):
                    await self._save_problem(self._problems[key])
                for key in list(self._dirty_deliveries):
                    await self._save_delivery(key)
                for key, delivery in list(self._deliveries.items()):
                    if delivery["state"] == "sent" and not delivery.get("effects_saved"):
                        await self._accepted(key, m.Message(**delivery["message"]), delivery.get("silent", True))
                for key, d in list(self._deliveries.items()):
                    if d["state"] == "waiting" and (not d["last_attempt"] or now - _dt(d["last_attempt"]) >= timedelta(minutes=1)):
                        try:
                            self._schedule_delivery(key)
                        except Exception:
                            logger.exception("Waiting notification retry failed: %s", key)
                if self._last_five is None or now - self._last_five >= timedelta(minutes=5):
                    self._last_five = now
                    self._life["clock"] = now
                    self._state["clock_at"] = now.isoformat()
                    self._state["life"] = {k: v.isoformat() for k, v in self._life.items()}
                    await self._console_event("bot_heartbeat", now, {
                        "life": self._state["life"],
                    }, "heartbeat:" + now.isoformat())
                    stalled = {engine: stamp for engine, stamp in self._engine_watch.items()
                               if now - stamp >= timedelta(minutes=45)}
                    if stalled:
                        engine = "crypto" if set(stalled) == {"crypto"} else "v2"
                        stamp = min(stalled.values())
                        key = "problem:bot:stuck"
                        initial = self._problems.get(key, {}).get("facts", {}).get("initial_stall_seconds", (now - stamp).total_seconds())
                        await self._report(key, "stuck", {"engine": engine,
                            "stalled_seconds": (now - stamp).total_seconds(), "initial_stall_seconds": initial}, now)
                    try:
                        self._ensure_morning()
                        await self.morning.refresh(self)
                        await self._refresh_pause()
                    except Exception:
                        logger.exception("Saved-job and pause refresh failed")
                    for p in list(self._problems.values()):
                        try:
                            await self._evaluate(p)
                            await self._save_problem(p)
                        except Exception:
                            logger.exception("Problem clock step failed: %s", p["key"])
                    await self._save_state()
                    runner = self.health_runner or getattr(getattr(self.bootstrap, "health", None), "run_checks", None)
                    if runner:
                        try:
                            checks = await asyncio.wait_for(runner(), timeout=20)
                            await self._health(checks, now)
                        except Exception:
                            logger.exception("Notification health checks failed")
                await self._morning(now)
                if self._last_five == now:
                    await self._prepare_hunting_weekly(now)
            # Persist gaps/signs of life first. The model never runs while holding
            # the notification lock or delays the production notification clock.
            await self._operator_clock(now)
            if self._deterministic:
                await self.flush()
        except Exception:
            logger.exception("Notification clock tick failed")

    async def _operator_clock(self, now: datetime) -> None:
        config = self._app_config
        operator = getattr(getattr(config, "v2", None), "operator", None)
        if self._stopping or operator is None or not operator.enabled:
            return
        if self._operator_task is not None and not self._operator_task.done():
            return

        async def run():
            from types import SimpleNamespace

            from mrmrktkt.dashboard.operator import maybe_run_operator
            from mrmrktkt.sleeves.ledger import SleeveLedger

            state = self.bootstrap or SimpleNamespace(
                config=config, db=self.db, sleeve_ledger=SleeveLedger(self.db))
            try:
                await maybe_run_operator(state, now=now)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Model/provider exceptions can include request details; log no raw text.
                logger.exception("The daily operator could not finish this check", exc_info=False)

        if self._deterministic:
            await run()
        else:
            self._operator_task = asyncio.create_task(run(), name="daily-operator")

    async def _recover_initial_load(self) -> None:
        """Restore dedupe records before ordinary notifications after a failed read."""
        async with self.db.session() as session:
            state = await session.get(NotificationState, "centre")
            deliveries = list(await session.scalars(select(NotificationDelivery)))
            problems = list(await session.scalars(select(NotificationProblem)))
        self._state.update(state.payload if state else {})
        self._deliveries.update({row.key: dict(row.payload) for row in deliveries})
        self._problems.update({row.key: dict(row.payload) for row in problems})
        self._loaded = True
        self._state.pop("start_delivery_key", None)
        await self._cancel_unknown_pause_deliveries()
        self._state.setdefault("feature_started_at", self.now().isoformat())
        self._accounted_at = self._last_tick = self.now()
        for key, delivery in list(self._deliveries.items()):
            if delivery["state"] == "sent" and not delivery.get("effects_saved"):
                await self._accepted(key, m.Message(**delivery["message"]), delivery.get("silent", True))
        await self._save_state()

    async def _morning(self, now: datetime) -> None:
        local = now.astimezone(self._zone)
        summary_time = time.fromisoformat(getattr(self.config, "summary_time", "08:00"))
        if local.time().replace(tzinfo=None) < summary_time or local.hour >= 14:
            return
        day = local.date().isoformat()
        if self._state.get("morning_built") != day:
            self._ensure_morning()
            try:
                if self._last_five != now:
                    # A summary can become due between five-minute refreshes.
                    await self.morning.refresh(self)
                await self._hunting_summary(now)
                messages = await self.morning.build_messages(self)
                first, others = [], []
                for message in messages:
                    (first if (message.key or "").startswith(("daily:", "month:")) else others).append(message)
                for message in first:
                    snapshot = self.morning.last_snapshot() or {}
                    await self._queue_delivery(message, {"summary_lines": snapshot.get("queued_keys", []),
                        "after_start": self._state.get("start_delivery_key")})
                await self._remind(now)
                for message in others:
                    await self._queue_delivery(message, {"after_start": self._state.get("start_delivery_key")})
                self._state["morning_built"] = day
                self._state["morning_deliveries"] = [message.key for message in first]
                await self._save_state()
            except Exception:
                logger.exception("Morning snapshot or delivery failed")
        else:
            await self._remind(now)
        if self._state.get("morning_built") == day:
            await self._weekly_report(now)

    async def _hunting_summary(self, now: datetime) -> None:
        """Fold optional Hunting observations into this morning's ordinary message."""
        reporting = getattr(self.bootstrap, "hunt_reporting", None)
        build = getattr(reporting, "summary_notifications", None)
        if build is None or self._hunting_disabled():
            return
        try:
            async with asyncio.timeout(5):
                fragments = await build(now)
                current_keys = {fragment.key for fragment in fragments}
                for key in tuple(self._state.get("summary_lines", {})):
                    if key.startswith(("hunt:budget:", "hunt:ai_failed:", "hunt:ending:")) and key not in current_keys:
                        await self._process("line", (key, asdict(m.Message("", kind="fragment")), 5))
                for fragment in fragments:
                    if fragment.kind == "fragment" and fragment.key:
                        await self._process("line", (fragment.key, asdict(fragment), 5))
        except Exception:
            logger.exception("Optional Hunting summary observations could not be read")

    async def _weekly_report(self, now: datetime) -> None:
        """Build Saturday's whole-bot report independently of trading and queue it once."""
        from mrmrktkt.dashboard.weekly_snapshot import (
            build_weekly_facts,
            completed_week,
        )

        local = now.astimezone(self._zone)
        week_end = completed_week(now, self._zone).stock_end.isoformat()
        if local.weekday() != 5 or self._state.get("weekly_built") == week_end:
            return
        try:
            key = "week:" + week_end
            if key not in self._deliveries:
                facts = await asyncio.wait_for(build_weekly_facts(
                    self.db, getattr(self.bootstrap, "config", self._app_config or self.config), now,
                    globally_paused=bool(self.pause_state().get("paused")),
                ), timeout=5)
                await self._queue_delivery(m.weekly_report(facts), {
                    "after_start": self._state.get("start_delivery_key"),
                    "after_morning": self._state.get("morning_deliveries", []),
                })
            if key in self._deliveries:
                self._state["weekly_built"] = week_end
                await self._save_state()
        except Exception:
            # Morning delivery remains complete; a failed build retries next tick.
            logger.exception("Whole-bot weekly notification awaits its next clock try")

    async def _prepare_hunting_weekly(self, now: datetime) -> None:
        """Start one bounded background preparation; the clock only reads saved facts."""
        reporting = getattr(self.bootstrap, "hunt_reporting", None)
        if reporting is None or self._hunting_disabled() or self._stopping:
            return
        if self._hunt_weekly_task is not None and not self._hunt_weekly_task.done():
            return
        eastern = now.astimezone(ET)
        local = now.astimezone(self._zone)
        saturday = local.weekday() == 5 and local.hour < 14
        week_end = (local.date() - timedelta(days=1) if saturday else
                    eastern.date() + timedelta(days=4 - eastern.weekday()))
        while not is_trading_day(datetime.combine(week_end, time(12), ET)):
            week_end -= timedelta(days=1)
        if not saturday and (eastern.date() != week_end or (eastern.hour, eastern.minute) < (16, 10)):
            return
        report_at = datetime.combine(week_end, time(16, 10), ET) if saturday else now
        if report_at > now:
            return

        async def prepare():
            try:
                await asyncio.wait_for(reporting.maybe_weekly(report_at), timeout=60)
            except Exception:
                logger.exception("Hunting weekly preparation awaits its next clock try")

        self._hunt_weekly_task = asyncio.create_task(prepare(), name="hunting-weekly-preparation")

    def _ensure_morning(self) -> None:
        if self.morning is None:
            from mrmrktkt.dashboard.notification_snapshots import MorningSnapshots
            self.morning = MorningSnapshots(self.db, getattr(self.bootstrap, "config", self.config), self.now, self.bootstrap)

    async def _refresh_pause(self) -> None:
        self.pause_state()

    async def _remind(self, now: datetime) -> None:
        if self._quiet(now):
            return
        candidates, items = self._reminder_contents(self._state.get("reminders", {}))
        if items:
            message = m.needs_you_reminder(m.NeedsYouReminderFacts(now=now, items=tuple(items)))
            await self._queue_delivery(message, {"reminders": candidates, "after_start": self._state.get("start_delivery_key")})

    def _reminder_contents(self, keys) -> tuple[list, list]:
        candidates, items = [], []
        reminders = self._state.get("reminders", {})
        loops = [key for key, value in reminders.items() if (value.get("problem") or "").startswith("bot:start:")]
        latest_loop = max(loops, key=lambda key: _dt(reminders[key]["at"])) if loops else None
        for key in keys:
            item = reminders.get(key)
            if not item:
                continue
            if item.get("reminded") or item.get("resolved"):
                continue
            if (item.get("problem") or "").startswith("bot:start:"):
                starts = self._state.get("starts", [])
                if key != latest_loop or not starts or self.now() - _dt(starts[-1]) >= timedelta(hours=1):
                    continue
            p = self._problems.get(item["problem"])
            if p and (p.get("resolved_at") or p["episode"] != item.get("episode")):
                continue
            if p and p.get("domain") == "hunt" and self._hunting_disabled():
                continue
            facts = p["facts"] if p else {}
            candidates.append(key)
            if not p or facts.get("health_check") or p["cause"] in {"stuck", "close"}:
                lines = _plain(item["message"]["html"]).splitlines()
                items.append(m.ReminderItem(kind="notice", fact_line=lines[0].split(" ", 1)[-1],
                    action_line=lines[-1] if len(lines) > 1 else m.FIX_LINE))
            else:
                items.append(m.ReminderItem(kind="crypto" if p["domain"] == "crypto" else facts.get("reminder_kind", "problem"),
                    cause_code=p["cause"], at=_dt(item["at"]),
                    strategy=facts.get("strategy", "Hold"), drop_pct=facts.get("drop_pct")))
        return candidates, items

    async def _console_event(self, event_type: str, now: datetime, payload: dict, identity: str) -> None:
        """Append durable timeline evidence without changing notification delivery."""
        try:
            async with self._db_lock, self.db.session() as session:
                exists = await session.scalar(select(EventRecord.id).where(
                    EventRecord.source == "v2-console", EventRecord.event_type == event_type,
                    EventRecord.headline == identity,
                ))
                if exists is None:
                    session.add(EventRecord(source="v2-console", event_type=event_type,
                        headline=identity, created_at=now, acted_on=True,
                        content_snippet=json.dumps({"at": now.isoformat(), **payload})))
                    await session.commit()
        except Exception:
            logger.exception("Owner console event could not be saved")

    async def _problem_event(self, problem: dict, now: datetime, *, fixed: bool) -> None:
        cause, domain = problem["cause"], problem["domain"]
        special = {"backup": "the daily backup couldn't be saved", "stuck": "the bot stopped checking",
                   "comparison_waiting": "the comparison with the market cannot start: market data has been incomplete for 14 days",
                   "valuation_unavailable": "a holding has no usable price",
                   "close": "the daily value wasn't saved", "stale": "the halal list is old",
                   "disk_space": "the computer is running out of space", "database": "my records couldn't be saved",
                   "internet": "the internet connection stopped", "broker": "Alpaca isn't answering"}
        phrase = special.get(cause) or _plain(m.cause_phrase(
            cause, domain="crypto" if domain == "crypto" else "hold",
            symbol_name=problem["facts"].get("symbol")))
        if cause == "valuation_unavailable" and problem["facts"].get("symbols"):
            phrase = "no usable price for " + _plain(m.join_list(problem["facts"]["symbols"], coin=domain == "crypto"))
        if fixed and not phrase:
            phrase = "an earlier problem is resolved"
        kind = "fixed" if fixed else "problem"
        immediate = cause in {"mismatch", "foreign_holding", "refused", "ownership", "stuck", "crypto_keys", "crypto_account"}
        await self._console_event("problem_fixed" if fixed else "problem_opened", now, {
            "kind": kind, "strategy": domain if domain in {"hold", "hunt", "crypto"} and not problem["facts"].get("health_check") else None,
            "title": ("Problem fixed: " if fixed else "Problem: ") + phrase,
            "detail": "", "severity": "good" if fixed else "alarm" if immediate else "warn",
            "problem_key": problem["key"], "episode": problem["episode"], "cause": cause,
        }, f"{problem['key']}:{problem['episode']}:{kind}")

    async def _crypto_request(self, active: bool, now: datetime) -> None:
        from mrmrktkt.dashboard.console import sync_request

        try:
            await sync_request(self.db, "bot:crypto:credentials", active,
                title="Add the Crypto practice account keys",
                detail="Crypto can't use its separate Alpaca practice account yet. Your coins and cash are untouched.",
                steps=("Give the operator the separate Crypto account keys at the bot's computer.",), now=now)
        except Exception:
            logger.exception("Crypto owner request could not be saved")

    def _hunting_credentials(self) -> bool | None:
        """Use the SDK's local credential resolution without making an API call."""
        import anthropic

        judge = getattr(getattr(self.bootstrap, "hunt_sleeve", None), "judge", None)
        client = getattr(judge, "client", None)
        if client is not None:
            return any((getattr(client, "api_key", None), getattr(client, "auth_token", None),
                        getattr(client, "credentials", None)))
        try:
            client = anthropic.Anthropic()
        except (anthropic.CredentialsError, TypeError, ValueError):
            return False
        try:
            return any((client.api_key, client.auth_token, client.credentials))
        finally:
            client.close()

    async def _console_clock(self, now: datetime) -> None:
        from mrmrktkt.dashboard.console import (
            list_requests,
            sync_anthropic_requests,
            sync_request,
        )
        from mrmrktkt.storage.backup import backup_status, run_backup

        # Backup copying uses sqlite3's backup API in a worker thread. No write
        # transaction stays open while the live database is copied.
        status = await backup_status(self.db)
        last = _dt(status["last_at"])
        local = now.astimezone(self._zone)
        attempted = _dt(self._state.get("console_backup_attempt_at"))
        if (local.time().replace(tzinfo=None) >= time(3, 30)
                and (last is None or last.astimezone(self._zone).date() < local.date() or status.get("last_error"))
                and (attempted is None or now - attempted >= timedelta(hours=1))):
            self._state["console_backup_attempt_at"] = now.isoformat()
            await self._save_state()
            try:
                status = await run_backup(self.db, now=now, timezone=str(self._zone))
                last = _dt(status["last_at"])
                await self._clear("problem:backup", now)
            except Exception:
                logger.exception("Daily database backup failed")
                await self._report("problem:backup", "backup", {"domain": "system"}, now)
        elif last is not None and not status.get("last_error"):
            await self._clear("problem:backup", now)
        await sync_request(self.db, "bot:backup:stale", last is None or now - last > timedelta(hours=48),
            title="Restore the daily backup", detail="There is no recent backup of my records. Your stocks, coins and cash are untouched.",
            steps=("Ask the operator to check the backup at the bot's computer.",), now=now)
        hunt = getattr(getattr(getattr(self.bootstrap, "config", None), "v2", None), "hunt", None)
        if hunt is not None and hunt.enabled and self._hunting_credentials() is False:
            await sync_anthropic_requests(self.db, error_class="authentication", now=now)
        crypto = getattr(getattr(getattr(self.bootstrap, "config", None), "v2", None), "crypto_swing", None)
        if crypto is not None and (not crypto.enabled or crypto.mode == "paper"):
            await self._crypto_request(False, now)
        for row in await list_requests(self.db):
            if row.get("announced_at") is not None:
                continue
            key = f"owner-request:{row['id']}"
            existing = self._deliveries.get(key)
            if existing and existing["state"] in {"expired", "cancelled", "logged"} and self.sender is not None:
                await self._rearm(key)
            await self._queue_delivery(m.owner_request(row))
