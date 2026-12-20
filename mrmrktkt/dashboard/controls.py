"""One bot-owned worker serializes durable trading control changes."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from sqlalchemy import select, text

from mrmrktkt.dashboard.access import is_direct_loopback
from mrmrktkt.sleeves.ledger import sleeve_control, sleeve_state_event
from mrmrktkt.storage.models import EventRecord, Sleeve

logger = logging.getLogger(__name__)
RESUME_TIMEOUT_SECONDS = 10
RESUME_WAIT_SECONDS = 12
PAUSE_SAVE_TIMEOUT_SECONDS = 5
# A noncancellable SQLite statement can hold the worker during the driver's
# shielded cleanup despite this limit; the in-memory pause is unaffected.
DATABASE_TIMEOUT_SECONDS = 10
STOP_TIMEOUT_SECONDS = 5
_TARGETS = ("bot", "hold", "hunt", "crypto")


@dataclass
class _Intent:
    target: str
    paused: bool
    number: int
    version: int | None
    future: asyncio.Future
    arrived: datetime
    changed: bool
    since: datetime | None
    reason: str = "manual"
    rebase: bool = True


class TradingControl:
    """A pause-only overlay, an arrival queue, and exactly one durable writer.

    Saved pauses need no overlay: their database state already prevents buying.
    Only an uncommitted pause can make the effective state more restrictive.
    """

    def __init__(self, paused=False, db=None, system_state=None, *, ledger=None,
                 monitor=None, retry_interval=30, resume_timeout=RESUME_TIMEOUT_SECONDS):
        self.db, self.system_state = db, system_state
        self.ledger = self.monitor = None
        self.retry_interval, self.resume_timeout = retry_interval, resume_timeout
        self._intents = dict.fromkeys(_TARGETS, 0)
        self._saved_pause_intents = dict.fromkeys(_TARGETS, 0)
        self._saved_safety_intents = dict.fromkeys(_TARGETS, 0)
        self._desired = dict.fromkeys(_TARGETS, None)
        self._versions = dict.fromkeys(_TARGETS, None)
        self._durable = dict.fromkeys(_TARGETS, False)
        self._reasons = dict.fromkeys(_TARGETS, "")
        self._durable["bot"] = paused
        self._overlays = dict.fromkeys(_TARGETS, None)
        self._last_resume = dict.fromkeys(_TARGETS, 0)
        self._pending: dict[str, _Intent] = {}
        self._uncertain: dict[str, tuple[_Intent, int]] = {}
        self._requests: dict[asyncio.Future, _Intent] = {}
        self._valuations: set[asyncio.Task] = set()
        self._queue = asyncio.Queue()
        self._worker = None
        self._ready = None
        self._stopping = False
        self._loaded = False
        self._paused_since = datetime.now(UTC) if paused else None
        self.unknown_since = None
        self.attach(ledger=ledger, monitor=monitor)

    def attach(self, *, ledger=None, monitor=None):
        if monitor is not None:
            self.monitor = monitor
            monitor.trading_control = self
            ledger = ledger or monitor.ledger
        if ledger is not None:
            self.ledger = ledger
            ledger.trading_control = self
            if self.db is None:
                self.db = ledger._db

    @property
    def paused(self):
        return self.is_paused("bot")

    def is_paused(self, target):
        """Read the current in-memory control state without waiting on persistence."""
        return (self._overlays[target] is not None or self._durable[target]
                or target in self._uncertain)

    @property
    def paused_since(self):
        return self._paused_since if self.paused else None

    def intent(self, target):
        return self._intents[target]

    def _publish_bot(self):
        if self.system_state is not None:
            self.system_state["paused"] = self.paused

    def _ensure_worker(self):
        registry = getattr(self.db, "_control_writers", None)
        if isinstance(registry, set):
            registry.add(self)
        if self._stopping:
            raise RuntimeError("Trading control is stopping")
        if self._worker is None or self._worker.done():
            if self._worker is not None and not self._worker.cancelled():
                error = self._worker.exception()
                if error is not None:
                    logger.error("Restarting failed trading control worker", exc_info=error)
            loop = asyncio.get_running_loop()
            self._ready = loop.create_future()
            if self.db is not None and not self._loaded and self._intents["bot"] == 0:
                self.unknown_since = datetime.now(UTC)
                self._durable["bot"] = True
                self._publish_bot()
            self._worker = loop.create_task(self._run(), name="trading-control-writer")

    async def start(self):
        self._ensure_worker()
        await asyncio.wait({self._ready})
        return self._ready.result()

    def request(self, target, paused, *, reason="manual", _rebase=True):
        """Register arrival and stop buying synchronously, before any await."""
        if target not in _TARGETS:
            raise KeyError(target)
        self._ensure_worker()
        current = self.paused if target == "bot" else (
            sleeve_control(self.ledger, target).paused if self.ledger is not None else False
        ) or self._durable[target]
        now = datetime.now(UTC)
        self._intents[target] += 1
        number = self._intents[target]
        self._desired[target] = paused
        if paused:
            self._overlays[target] = number
            if target == "bot":
                if not current or self._paused_since is None:
                    self._paused_since = now
                self._publish_bot()
            elif self.ledger is not None:
                overlay = sleeve_control(self.ledger, target)
                overlay.paused, overlay.reason = True, reason
        if target == "bot":
            self.unknown_since = None
        future = asyncio.get_running_loop().create_future()
        intent = _Intent(target, paused, number, self._versions[target], future, now,
                         paused != current, self.paused_since if target == "bot" else None,
                         reason, _rebase)
        self._requests[future] = intent
        self._queue.put_nowait(intent)
        return future

    async def wait(self, future, timeout=None):
        """A waiting caller never owns or cancels the queued work."""
        done, _ = await asyncio.wait({future}, timeout=timeout)
        if done:
            return future.result()
        return self._result(self._requests[future], "in_progress")

    async def join(self):
        await self._queue.join()

    async def retry(self):
        """Wake the same worker for a retry, also useful with deterministic clocks."""
        self._ensure_worker()
        future = asyncio.get_running_loop().create_future()
        self._queue.put_nowait(future)
        await asyncio.wait({future})
        return future.result()

    async def stop(self):
        if self._worker is None:
            return
        if not self._stopping:
            self._stopping = True
            self._queue.put_nowait(None)
        pauses = [request for request in (*self._pending.values(), *self._requests.values())
                  if request.paused]
        if not self._worker.done():
            done, _ = await asyncio.wait({self._worker}, timeout=STOP_TIMEOUT_SECONDS)
            if not done:
                self._worker.cancel()
                # Cancellation normally finishes immediately. A broken session's
                # cleanup must not make shutdown wait without a bound either.
                await asyncio.wait({self._worker}, timeout=0.1)
        if self._worker.done() and not self._worker.cancelled():
            error = self._worker.exception()
            if error is not None:
                logger.error("Trading control worker stopped unexpectedly", exc_info=error)
        await self._save_shutdown_pauses(pauses)
        valuations = []
        for task in tuple(self._valuations):
            if task.done():
                self._valuation_finished(task)
            else:
                task.cancel()
                valuations.append(task)
        if valuations:
            await asyncio.wait(valuations, timeout=0.1)
        if self._ready is not None and not self._ready.done():
            self._ready.set_result(False)
        for future, request in list(self._requests.items()):
            if not future.done():
                future.set_result(self._failed_result(request))
            self._requests.pop(future, None)
        while not self._queue.empty():
            queued = self._queue.get_nowait()
            if isinstance(queued, asyncio.Future) and not queued.done():
                queued.set_result(False)
            self._queue.task_done()

    async def _save_shutdown_pauses(self, pauses):
        outstanding = {}
        for request in pauses:
            previous = outstanding.get(request.target)
            if (self._pause_needs_retry(request)
                    and (previous is None or request.number > previous.number)):
                outstanding[request.target] = request
        if not outstanding:
            return
        try:
            if not self._worker.done():
                raise RuntimeError("The control writer has not finished cancellation")
            deadline = asyncio.get_running_loop().time() + STOP_TIMEOUT_SECONDS
            saved = []
            async with self._database_session(deadline=deadline) as session:
                await session.execute(text("BEGIN IMMEDIATE"))
                for target, request in outstanding.items():
                    latest = await self._latest(session, target)
                    self._reconcile_uncertain_event(target, latest)
                    if not self._pause_needs_retry(request):
                        continue
                    if target == "bot":
                        event = self._global_event(True)
                    else:
                        account = await session.get(Sleeve, target)
                        if account is None:
                            raise KeyError(target)
                        account.state, account.state_reason = "paused", request.reason
                        event = sleeve_state_event(target, "paused", request.reason)
                        event.created_at = datetime.now(UTC)
                    session.add(event)
                    saved.append((request, event))
                await session.commit()
            for request, event in saved:
                target = request.target
                self._uncertain.pop(target, None)
                self._publish_saved(target, event.id, True, request.reason)
                self._saved_pause_intents[target] = max(request.number, self._saved_pause_intents[target])
                self._clear_overlay(target, request.number)
                self._retire_pending(target)
            for request in pauses:
                if (request.target in outstanding and not self._pause_needs_retry(request)
                        and not request.future.done()):
                    request.future.set_result(self._result(request, "saved"))
        except Exception as exc:  # noqa: BLE001 - shutdown must report each unsaved target
            for target in outstanding:
                logger.critical("Could not save %s pause during shutdown: %s", target, exc)

    def automatic_pause(self, target):
        """Invalidate a pending resume before the monitor's safety commit awaits."""
        self._intents[target] += 1
        self._desired[target] = True
        # Safety invalidates resumes immediately, but only a successful save can
        # replace an unsaved owner pause's durable retry obligation.
        return self._intents[target]

    def automatic_saved(self, target, event_id, reason, *, intent):
        self._publish_saved(target, event_id, True, reason)
        self._saved_safety_intents[target] = max(intent, self._saved_safety_intents[target])
        pending = self._pending.get(target)
        if pending is not None and pending.number < intent:
            self._pending.pop(target, None)

    def _pause_needs_retry(self, request):
        target = request.target
        return request.number > max(self._saved_pause_intents[target], self._last_resume[target],
                                    self._saved_safety_intents[target])

    def _retire_pending(self, target):
        pending = self._pending.get(target)
        if pending is not None and not self._pause_needs_retry(pending):
            self._pending.pop(target, None)

    def _publish_saved(self, target, event_id, paused, reason):
        """A delayed session close must never replace a newer committed event."""
        if event_id < (self._versions[target] or 0):
            return False
        self._versions[target] = event_id
        self._durable[target] = paused
        self._reasons[target] = reason
        return True

    def _publish_event(self, target, event):
        if event is not None:
            self._publish_saved(target, event.id, event.event_type.endswith("paused"),
                                json.loads(event.content_snippet or "{}").get("reason", ""))

    def _clear_overlay(self, target, through):
        number = self._overlays[target]
        if number is not None and number <= through:
            self._overlays[target] = None
        if target != "bot" and self.ledger is not None:
            sleeve_control(self.ledger, target).paused = (
                self._overlays[target] is not None or target in self._uncertain
            )
        self._publish_bot()

    @staticmethod
    def _events(target):
        query = select(EventRecord).where(EventRecord.source == "v2-controls")
        if target == "bot":
            return query.where(EventRecord.event_type.in_(("global_paused", "global_resumed")))
        return query.where(EventRecord.headline == target,
                           EventRecord.event_type.in_(("sleeve_paused", "sleeve_resumed")))

    async def _latest(self, session, target):
        return await session.scalar(self._events(target).order_by(EventRecord.id.desc()).limit(1))

    @asynccontextmanager
    async def _database_session(self, *, deadline=None):
        """Bound session cleanup even when the database body already timed out."""
        loop = asyncio.get_running_loop()
        deadline = min(loop.time() + DATABASE_TIMEOUT_SECONDS,
                       deadline if deadline is not None else float("inf"))
        context = self.db.session()
        async with asyncio.timeout_at(deadline):
            session = await context.__aenter__()
        try:
            async with asyncio.timeout_at(deadline):
                yield session
        except BaseException as exc:
            # A cancelled worker must not spend its remaining database budget
            # waiting for cleanup. Preserve cancellation after bounded cleanup.
            cleanup_deadline = min(deadline, loop.time()) if isinstance(
                exc, asyncio.CancelledError) else deadline
            try:
                async with asyncio.timeout_at(cleanup_deadline):
                    suppressed = await context.__aexit__(type(exc), exc, exc.__traceback__)
            except TimeoutError:
                if isinstance(exc, asyncio.CancelledError):
                    raise exc
                raise
            if not suppressed:
                raise
        else:
            async with asyncio.timeout_at(deadline):
                await context.__aexit__(None, None, None)

    async def _restore(self):
        if self._loaded:
            return True
        arrivals = dict(self._intents)
        try:
            if self.db is None:
                self._versions = dict.fromkeys(_TARGETS, 0)
                self._loaded = True
                return True
            async with self._database_session() as session:
                events = {target: await self._latest(session, target) for target in _TARGETS}
                accounts = {row.name: row for row in await session.scalars(select(Sleeve))}
                latest = events["bot"]
                since = None
                if latest and latest.event_type == "global_paused":
                    resumed = await session.scalar(self._events("bot").where(
                        EventRecord.event_type == "global_resumed"
                    ).order_by(EventRecord.id.desc()).limit(1))
                    first = await session.scalar(self._events("bot").where(
                        EventRecord.id > (resumed.id if resumed else 0)
                    ).order_by(EventRecord.id).limit(1))
                    since = first.created_at
                    if since.tzinfo is None:
                        since = since.replace(tzinfo=UTC)
            for target, event in events.items():
                version = event.id if event else 0
                if version < (self._versions[target] or 0):
                    continue  # A monitor commit published a newer state while the read awaited.
                if target == "bot" and self._versions[target] is None:
                    # No other writer can change whole-bot state during restore.
                    # Unknown strategy versions remain fail-safe because of safety writes.
                    for request in self._requests.values():
                        if (request.target == target and request.version is None
                                and request.number == self._intents[target]):
                            request.version = version
                self._versions[target] = max(version, self._versions[target] or 0)
                if target == "bot":
                    self._durable[target] = bool(event and event.event_type == "global_paused")
                    if since is not None or arrivals[target] == self._intents[target] == 0:
                        self._paused_since = since
                else:
                    self._durable[target] = target in accounts and accounts[target].state == "paused"
                    self._reasons[target] = accounts[target].state_reason if target in accounts else ""
            self._loaded = True
            self.unknown_since = None
            self._publish_bot()
            return True
        except Exception:
            logger.exception("Could not restore trading controls; whole-bot pause remains in effect")
            if not self._intents["bot"]:
                self._durable["bot"] = True
                self.unknown_since = self.unknown_since or datetime.now(UTC)
                self._publish_bot()
            return False

    async def _run(self):
        restored = await self._restore()
        if not self._ready.done():
            self._ready.set_result(restored)
        while True:
            try:
                async with asyncio.timeout(self.retry_interval):
                    request = await self._queue.get()
            except TimeoutError:
                try:
                    await self._retry_pending()
                except Exception:
                    logger.exception("Could not retry pending trading controls")
                continue
            try:
                if request is None:
                    await self._retry_pending()
                    return
                if isinstance(request, asyncio.Future):
                    await self._retry_pending()
                    if not request.done():
                        request.set_result(self._loaded)
                    continue
                if self._stopping and not request.paused:
                    await self._retry_pending()
                    if not request.future.done():
                        request.future.set_result(self._failed_result(request))
                    continue
                # A same-target resume must first get its chance to commit.
                # Saving its older pending pause here would change its version.
                await self._retry_pending(skip_target=request.target)
                result = await self._handle(request)
                if not request.future.done():
                    request.future.set_result(result)
            except Exception:
                logger.exception("Could not handle trading control request")
                if isinstance(request, _Intent):
                    if request.paused and self._pause_needs_retry(request):
                        self._pending[request.target] = request
                    if not request.future.done():
                        request.future.set_result(self._failed_result(request))
                elif isinstance(request, asyncio.Future) and not request.done():
                    request.set_result(False)
                elif request is None:
                    return
            except asyncio.CancelledError:
                if isinstance(request, _Intent):
                    if request.paused and self._pause_needs_retry(request):
                        self._pending[request.target] = request
                    if not request.future.done():
                        request.future.set_result(self._failed_result(request))
                elif isinstance(request, asyncio.Future) and not request.done():
                    request.set_result(False)
                raise
            finally:
                if isinstance(request, _Intent):
                    self._requests.pop(request.future, None)
                self._queue.task_done()

    async def _retry_pending(self, *, skip_target=None):
        await self._restore()
        for target in list(self._uncertain):
            try:
                await self._reconcile_uncertain(target)
            except Exception as exc:  # noqa: BLE001 - keep retrying an unconfirmed outcome
                logger.warning("Could not confirm %s control outcome: %s", target, exc)
        for target, request in list(self._pending.items()):
            if not self._pause_needs_retry(request):
                self._pending.pop(target, None)
            elif target != skip_target:
                await self._pause(request, retry=True)

    def _failed_result(self, request):
        """Settle a request even if its normal result formatting is broken."""
        target = request.target
        paused = (self._overlays[target] is not None or self._durable[target]
                  or target in self._uncertain)
        result = {"status": "failed", "state": "paused" if paused else
                  ("running" if target == "bot" else "active"),
                  "changed": False, "persistent": False, "since": request.since,
                  "at": datetime.now(UTC), "superseded": False, "superseded_by_pause": False,
                  "failed": True, "in_progress": False,
                  "detail": "The control outcome could not be confirmed; buying stays paused."
                  if target in self._uncertain else "The control request could not be completed."}
        if target != "bot":
            result.update(name=target, state_reason=self._reasons[target] if paused else "")
        return result

    def _result(self, request, status, **extra):
        target = request.target
        paused = self.paused if target == "bot" else (
            self._overlays[target] is not None or self._durable[target] or target in self._uncertain
        )
        persistent = (status not in ("not_saved", "in_progress") and self.db is not None
                      and target not in self._uncertain and self._versions[target] is not None
                      and self._durable[target] == paused)
        newer_pause = self._desired[target] is True
        details = {
            "not_saved": "Buying stays paused. The pause is not saved yet; saving is being retried.",
            "superseded": "Buying stays paused because a newer pause arrived." if newer_pause else
                          "A newer control request superseded this request.",
            "failed": "The control outcome could not be confirmed; buying stays paused."
                      if target in self._uncertain else "Buying could not be resumed now.",
            "not_paused": "Buying was not paused.",
            "in_progress": "The request is still in progress.",
        }
        result = {"status": status, "state": "paused" if paused else
                  ("running" if target == "bot" else "active"),
                  "changed": request.changed if status in ("saved", "not_saved") else False,
                  "persistent": persistent,
                  "since": self.paused_since if target == "bot" and request.paused else request.since,
                  "at": datetime.now(UTC),
                  "superseded": status == "superseded",
                  "superseded_by_pause": status == "superseded" and newer_pause,
                  "failed": status == "failed", "in_progress": status == "in_progress",
                  "detail": details.get(status, "")}
        if target != "bot":
            result.update(name=target, state_reason=sleeve_control(self.ledger, target).reason
                          if self._overlays[target] is not None else self._reasons[target] if paused else "")
        return result | extra

    async def _handle(self, request):
        if request.paused:
            return await self._pause(request)
        target = request.target
        if request.number != self._intents[target]:
            return self._result(request, "superseded")
        try:
            # A daily assessment cannot compare an older close against the new
            # resume high. Lock acquisition shares the entire resume deadline;
            # pause arrival and persistence never acquire the monitor lock.
            deadline = asyncio.get_running_loop().time() + self.resume_timeout
            async with asyncio.timeout_at(deadline):
                lock = self.monitor._lock if target != "bot" and self.monitor else nullcontext()
                async with lock:
                    await self._reconcile_uncertain(target, deadline=deadline)
                    return await self._resume(request, deadline=deadline)
        except Exception as exc:  # noqa: BLE001 - one failed request must not stop the writer
            uncertain = target in self._uncertain
            if uncertain:
                try:
                    await self._reconcile_uncertain(target)
                except Exception as read_error:  # noqa: BLE001 - retain fail-closed uncertainty
                    logger.warning("Could not confirm %s control outcome: %s", target, read_error)
            if (request.number != self._intents[target] and not isinstance(exc, TimeoutError)
                    and target not in self._uncertain):
                return self._result(request, "superseded")
            logger.warning("Could not resume %s: %s", target, exc)
            confirmed = {"detail": "The request did not finish normally; the saved control state "
                         "has now been confirmed."} if uncertain and target not in self._uncertain else {}
            return self._result(request, "failed", timed_out=isinstance(exc, TimeoutError),
                                missing_symbol=getattr(exc, "symbol", None), **confirmed)

    def _resume_committed(self, request, event_id, reason):
        target = request.target
        self._publish_saved(target, event_id, False, reason)
        self._last_resume[target] = max(request.number, self._last_resume[target])
        self._retire_pending(target)
        self._clear_overlay(target, request.number if (
            request.number == self._intents[target] and not self._durable[target]
        ) else 0)
        if target == "bot" and not self.paused:
            self._paused_since = None
        self._publish_bot()

    async def _reconcile_uncertain(self, target, *, deadline=None):
        """Resolve a cancelled commit before another write or retry for its target."""
        if target not in self._uncertain:
            return
        async with self._database_session(deadline=deadline) as session:
            latest = await self._latest(session, target)
        self._reconcile_uncertain_event(target, latest)

    def _reconcile_uncertain_event(self, target, latest):
        """Apply a confirmed read, including one held inside the shutdown transaction."""
        uncertain = self._uncertain.get(target)
        if uncertain is None:
            return
        request, event_id = uncertain
        self._publish_event(target, latest)
        self._uncertain.pop(target, None)
        if latest is not None and latest.id == event_id and latest.event_type.endswith("resumed"):
            self._resume_committed(request, latest.id,
                                   json.loads(latest.content_snippet or "{}").get("reason", ""))
        if target != "bot" and self.ledger is not None:
            sleeve_control(self.ledger, target).paused = self._overlays[target] is not None
        self._publish_bot()

    def _valuation_finished(self, task):
        self._valuations.discard(task)
        if not task.cancelled():
            task.exception()  # Consume a read failure even after its caller timed out.

    async def _prepare_resume(self, target, *, deadline):
        # This operation only reads holdings/prices. Its ledger sessions can
        # themselves stall during cancellation cleanup, so do not let their
        # unwinding extend the writer's deadline. No commit runs in this task.
        task = asyncio.create_task(self.monitor.prepare_resume(target))
        self._valuations.add(task)
        task.add_done_callback(self._valuation_finished)
        try:
            remaining = min(DATABASE_TIMEOUT_SECONDS,
                            max(0, deadline - asyncio.get_running_loop().time()))
            done, _ = await asyncio.wait({task}, timeout=remaining)
            if not done:
                raise TimeoutError("Resume valuation timed out")
            return task.result()
        finally:
            if not task.done():
                task.cancel()

    async def _resume(self, request, *, deadline):
        target = request.target
        if not self._loaded:
            return self._result(request, "failed")
        async with self._database_session(deadline=deadline) as session:
            account = await session.get(Sleeve, target) if target != "bot" else None
            if target != "bot" and account is None:
                return self._result(request, "failed", started=False)
            latest = await self._latest(session, target)
            self._publish_event(target, latest)
            if latest is None and not self._versions[target]:
                self._durable[target] = account.state == "paused" if account is not None else False
            paused = self._durable[target]
            if request.number != self._intents[target]:
                return self._result(request, "superseded")
            # A previous queued resume may already have fulfilled this intent.
            if not paused and self._overlays[target] is not None:
                self._clear_overlay(target, self._last_resume[target])
            if not paused and self._overlays[target] is None:
                return self._result(request, "not_paused",
                                    **({"value": account.peak_value} if account else {}))
        if request.version is None:
            return self._result(request, "failed")
        if target == "bot":
            value = None
        elif request.rebase:
            value = await self._prepare_resume(target, deadline=deadline)
        else:
            value = account.peak_value  # Internal ledger helper preserves its prior high.
        if request.number != self._intents[target]:
            return self._result(request, "superseded")
        async with self._database_session(deadline=deadline) as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            latest = await self._latest(session, target)
            if (request.number != self._intents[target]
                    or (latest.id if latest else 0) != request.version):
                self._publish_event(target, latest)
                return self._result(request, "superseded")
            if target == "bot":
                event = self._global_event(False)
            else:
                account = await session.get(Sleeve, target)
                restart_comparison = account.state_reason == "underperformance"
                account.peak_value = value
                account.state = "active"
                account.state_reason = "" if request.rebase else request.reason
                event = sleeve_state_event(target, "active", request.reason, value)
                event.created_at = datetime.now(UTC)
                if restart_comparison:
                    session.add(EventRecord(
                        source="v2-monitor", event_type="comparison_restart", headline=target,
                        created_at=event.created_at, acted_on=True,
                        content_snippet=json.dumps({"resumed_at": event.created_at.isoformat(),
                                                    "pause_event_id": latest.id if latest else None}),
                    ))
            session.add(event)
            await session.flush()
            if request.number != self._intents[target]:
                return self._result(request, "superseded")
            self._uncertain[target] = (request, event.id)
            if target != "bot" and self.ledger is not None:
                sleeve_control(self.ledger, target).paused = True
            self._publish_bot()
            await session.commit()
        self._uncertain.pop(target, None)
        self._resume_committed(request, event.id, "" if request.rebase else request.reason)
        if (target != "bot" and self.monitor is not None
                and request.number == self._intents[target]
                and not self._durable[target] and self._overlays[target] is None):
            self.monitor._queue_notice(self.monitor._clear_pause, target)
        return self._result(request, "saved" if request.number == self._intents[target]
                            else "superseded", value=value,
                            changed=request.number == self._intents[target])

    @staticmethod
    def _global_event(paused):
        return EventRecord(source="v2-controls",
            event_type="global_paused" if paused else "global_resumed",
            created_at=datetime.now(UTC), headline="Trading paused" if paused else "Trading resumed",
            content_snippet=json.dumps({"reason": "manual"}), acted_on=True)

    async def _pause(self, request, *, retry=False):
        target = request.target
        try:
            await self._reconcile_uncertain(target)
            async with self._database_session() as session:
                await session.execute(text("BEGIN IMMEDIATE"))
                if retry and not self._pause_needs_retry(request):
                    return self._result(request, "superseded")
                if target == "bot":
                    latest = await self._latest(session, target)
                    event = self._global_event(True)
                    begins_pause = latest is None or latest.event_type != "global_paused"
                else:
                    account = await session.get(Sleeve, target)
                    if account is None:
                        if self._pause_needs_retry(request):
                            self._pending[target] = request
                        return self._result(request, "failed", started=False)
                    account.state, account.state_reason = "paused", request.reason
                    event = sleeve_state_event(target, "paused", request.reason)
                    event.created_at = datetime.now(UTC)
                session.add(event)
                await session.commit()
            self._publish_saved(target, event.id, True, request.reason)
            self._saved_pause_intents[target] = max(request.number, self._saved_pause_intents[target])
            self._clear_overlay(target, request.number)
            if target == "bot" and begins_pause:
                self._paused_since = event.created_at
            self._retire_pending(target)
        except Exception:
            if self._pause_needs_retry(request):
                logger.exception("%s pause remains in effect; its save will be retried", target)
                self._pending[target] = request
                return self._result(request, "not_saved")
            logger.exception("%s pause save failed after it was superseded", target)
            return self._result(request, "superseded")
        return self._result(request, "saved")


def trading_paused(owner) -> bool:
    control = getattr(owner, "trading_control", None)
    return control.paused if control is not None else bool(
        getattr(getattr(owner, "telegram", None), "paused", False))


async def set_global_paused(control: TradingControl, paused: bool) -> dict:
    future = control.request("bot", paused)
    return await control.wait(future, PAUSE_SAVE_TIMEOUT_SECONDS if paused else RESUME_WAIT_SECONDS)


async def change_sleeve_state(monitor, name: str, *, resume: bool) -> dict:
    if name not in {"hold", "hunt", "crypto"}:
        raise KeyError(name)
    writer = getattr(monitor, "trading_control", None) or getattr(monitor.ledger, "trading_control", None)
    if writer is None:
        writer = TradingControl(ledger=monitor.ledger, monitor=monitor)
    else:
        writer.attach(monitor=monitor)
    if resume and writer._versions[name] is None:
        await writer.start()
    future = writer.request(name, not resume)
    return await writer.wait(future, RESUME_WAIT_SECONDS if resume else PAUSE_SAVE_TIMEOUT_SECONDS)


def ensure_local_write(request: Request) -> None:
    """Check peer/Origin for middleware; Host and token checks also run there."""
    if not is_direct_loopback(request.scope):
        raise HTTPException(status_code=403, detail="Trading controls require a loopback client")
    for origin in request.headers.getlist("origin"):
        try:
            parsed = urlsplit(origin)
            allowed = (
                parsed.scheme in {"http", "https"}
                and parsed.hostname in {"localhost", "127.0.0.1"}
                and parsed.username is None and parsed.password is None
                and parsed.path == "" and not parsed.query and not parsed.fragment
                and not parsed.netloc.endswith(":") and origin == origin.strip()
                and not any(ord(char) < 32 or ord(char) == 127 for char in origin)
            )
            # Accessing port also validates malformed/non-numeric port syntax.
            _ = parsed.port
        except ValueError:
            allowed = False
        if not allowed:
            raise HTTPException(status_code=403, detail="Trading controls require a local Origin")


async def notify_global_pause_change(notifications, result: dict, *, config=None) -> None:
    """Queue the dashboard-only receipt after the shared control has changed."""
    if (notifications is None or not result.get("changed")
            or result.get("status") not in ("saved", "not_saved")):
        return
    try:
        from mrmrktkt.dashboard import messages as m

        now = result["at"]
        v2 = getattr(config, "v2", None)
        next_halal = None
        if getattr(getattr(v2, "hold", None), "enabled", True):
            from mrmrktkt.core.scheduler import (
                ET,
                MarketPhase,
                get_market_phase,
                is_trading_day,
            )

            # During market hours an unfinished check can run on the next round.
            # Only name tomorrow's check when today's completion is known.
            jobs = notifications.jobs_today() if hasattr(notifications, "jobs_today") else {}
            if get_market_phase(now) != MarketPhase.MARKET_OPEN or jobs.get("halal"):
                day = now.astimezone(ET).date()
                while True:
                    next_halal = datetime.combine(day, time(10), ET)
                    if is_trading_day(next_halal) and next_halal > now:
                        break
                    day += timedelta(days=1)
        next_crypto = None
        if getattr(getattr(v2, "crypto_swing", None), "enabled", False):
            next_crypto = datetime.combine(now.date(), time(0, 5), UTC)
            if next_crypto <= now:
                next_crypto += timedelta(days=1)
        await notifications.send(m.global_pause_resume_push(m.GlobalPauseResumePushFacts(
            now=now, paused=result["state"] == "paused", changed=True, source="dashboard",
            hunting_enabled=bool(getattr(getattr(v2, "hunt", None), "enabled", False)),
            pause_persistent=result["persistent"],
            next_halal=next_halal, next_crypto=next_crypto,
        )))
    except Exception:
        logger.exception("Could not queue dashboard pause notification")
