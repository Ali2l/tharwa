"""Saved morning facts for Telegram, with no market or broker requests.

Reconstructed period anchors are deliberately not stored: only an actual morning
snapshot becomes the next daily comparison. All instants come from ``clock``.
"""
from __future__ import annotations

import json
import logging
import math
import re
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from html import escape
from zoneinfo import ZoneInfo

from sqlalchemy import select

from mrmrktkt.core.scheduler import ET, get_market_close, is_trading_day
from mrmrktkt.dashboard import messages as msg
from mrmrktkt.dashboard.console import clean_text, get_note
from mrmrktkt.dashboard.v2_views import next_rebalance_date
from mrmrktkt.storage.models import (
    EventRecord,
    JudgeRun,
    MorningSnapshot,
    Sleeve,
    SleeveDaily,
    SleeveTransaction,
    Thesis,
)

logger = logging.getLogger(__name__)
NAMES = ("hold", "crypto", "hunt")
LABELS = {"hold": "Hold", "crypto": "Crypto", "hunt": "Hunting"}


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _setting(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _sum(values):
    values = list(values)
    if any(_number(value) is None for value in values):
        return None
    return float(sum((Decimal(str(value)) for value in values), Decimal(0)))


def _change(value, baseline):
    if _number(value) is None or _number(baseline) is None:
        return msg.Change(None)
    delta = Decimal(str(value)) - Decimal(str(baseline))
    return msg.Change(delta, delta / Decimal(str(baseline)) * 100 if baseline else None)


def _payload(event):
    try:
        result = json.loads(event.content_snippet or "{}")
        return result if isinstance(result, dict) else {}
    except (TypeError, ValueError):
        return {}


def _trading(day):
    return is_trading_day(datetime.combine(day, time(12), ET))


def _pause_reason(reason):
    return reason if reason in ("manual", "drawdown", "underperformance") else "refused"


def _paused(value):
    if value.get("state") != "paused":
        return None
    reason = _pause_reason(value.get("state_reason"))
    return "safety" if reason in ("drawdown", "underperformance") else reason


def _headline_fragment(message):
    """Reuse a template's escaped answer as one summary line, without a mark."""
    title = message.html.split("\n", 1)[0].split("<b>", 1)[-1].removesuffix("</b>")
    return replace(message, html=title, kind="fragment", key=None, silent=True)


def operator_summary_line(note):
    """One escaped sentence, with the owner's 140-character preview limit."""
    if not note:
        return ""
    text = " ".join(clean_text(note.get("text") or "", 4000).split())
    sentence = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0]
    if len(sentence) > 140:
        sentence = sentence[:139].rstrip() + "…"
    return escape(sentence, quote=False)


class MorningSnapshots:
    """Read ledger facts, store a morning snapshot, and call the pure templates."""

    def __init__(self, db, config, clock, bootstrap=None):
        self.db, self.config, self.clock, self.bootstrap = db, config, clock, bootstrap
        telegram = _setting(config, "telegram", config)
        self.zone = ZoneInfo(_setting(telegram, "timezone", "Asia/Riyadh"))
        self.summary_time = time.fromisoformat(_setting(telegram, "summary_time", "08:00"))
        self.v2 = _setting(config, "v2", config)
        self._last = None

    def now(self):
        return _utc(self.clock())

    def last_snapshot(self):
        """Return a copy of the most recently built/read morning record."""
        return deepcopy(self._last)

    async def command_baseline(self):
        """Last 08:00 boundary, using the same stored/derived morning facts.

        Reading a command must not persist a premature morning snapshot.
        """
        now = self.now()
        day = now.astimezone(self.zone).date()
        if now < self._morning(day):
            day -= timedelta(days=1)
        return await self._anchor(day, await self._read(), nearest=True)

    def _enabled(self, name):
        section = _setting(self.v2, "crypto_swing" if name == "crypto" else name, {})
        return bool(_setting(section, "enabled", name == "hold"))

    def _morning(self, day):
        return datetime.combine(day, self.summary_time, self.zone).astimezone(UTC)

    async def _read(self):
        async with self.db.session() as session:
            accounts = {row.name: row for row in await session.scalars(select(Sleeve))}
            daily = list(await session.scalars(select(SleeveDaily).order_by(SleeveDaily.date)))
            events = list(await session.scalars(select(EventRecord).where(
                EventRecord.event_type.in_(("daily_report", "daily_run", "crypto_benchmark",
                    "sleeve_paused", "sleeve_resumed", "global_paused", "global_resumed",
                    "off_list_complete", "rebalance_complete")),
            ).order_by(EventRecord.id)))
            theses = list(await session.scalars(select(Thesis)))
            trades = list(await session.execute(select(
                SleeveTransaction.sleeve, SleeveTransaction.symbol, SleeveTransaction.side,
                SleeveTransaction.at,
            ).where(SleeveTransaction.quantity > 0)))
        return accounts, daily, events, theses, trades

    def _derive(self, day, data):
        accounts, daily, events, _, _ = data
        metadata = {event.headline.removeprefix("crypto:"): _payload(event) for event in events
                    if event.source == "v2-monitor" and event.event_type == "crypto_benchmark"}
        starts = [_utc(row.started_at) for row in accounts.values()]
        launch_at = min(starts) if starts else None
        strategies = {}
        for name in NAMES:
            account = accounts.get(name)
            eligible = [row for row in daily if row.sleeve == name and
                        (row.date <= day.isoformat() if name == "crypto" else row.date < day.isoformat())]
            before_launch = account is not None and day < _utc(account.started_at).astimezone(self.zone).date()
            row = eligible[-1] if eligible and not before_launch else None
            budget = _number(account.budget) if account is not None else None
            info = metadata.get(row.date, {}) if row is not None and name == "crypto" else {}
            index = _number(row.benchmark_index) if row is not None else None
            # Crypto historically used placeholder indexes without metadata. Those
            # cannot prove that a comparison covers the requested period.
            complete = bool(index and (info.get("benchmark_complete") if name == "crypto" else True))
            value = _number(row.value) if row is not None else budget
            cash = _number(row.cash) if row is not None else budget
            strategies[name] = {
                "value": value, "cash": cash, "value_date": row.date if row is not None else None,
                "benchmark_index": index, "benchmark_complete": complete,
                "btc_index": _number(row.btc_index) if row is not None else None,
                "btc_complete": bool(info.get("btc_complete")),
                "state": account.state if account is not None else "active",
                "state_reason": account.state_reason if account is not None else "",
                "enabled": self._enabled(name), "budget": budget,
            }
        return {
            "date": day.isoformat(), "built_at": self.now().isoformat(),
            "strategies": strategies, "total": _sum(item["value"] for item in strategies.values()),
            "launch_date": launch_at.astimezone(self.zone).date().isoformat() if launch_at else None,
            "launch_at": launch_at.isoformat() if launch_at else None,
            "launch_total": _sum(item["budget"] for item in strategies.values()),
            "queued_keys": [],
        }

    async def snapshot(self, day: date | None = None):
        """Persist one immutable snapshot per local date, returning its plain facts."""
        day = day or self.now().astimezone(self.zone).date()
        async with self.db.session() as session:
            stored = await session.get(MorningSnapshot, day.isoformat())
        if stored is not None:
            self._last = deepcopy(stored.payload)
            return deepcopy(self._last)
        payload = self._derive(day, await self._read())
        async with self.db.session() as session:
            session.add(MorningSnapshot(date=day.isoformat(), payload=payload))
            await session.commit()
        self._last = payload
        return deepcopy(payload)

    async def _anchor(self, day, data, *, nearest=False):
        async with self.db.session() as session:
            query = select(MorningSnapshot).where(
                MorningSnapshot.date <= day.isoformat() if nearest else MorningSnapshot.date == day.isoformat(),
            ).order_by(MorningSnapshot.date.desc()).limit(1)
            stored = await session.scalar(query)
        return deepcopy(stored.payload) if stored is not None else self._derive(day, data)

    def _launch_anchor(self, snapshot):
        result = deepcopy(snapshot)
        for item in result["strategies"].values():
            item.update(value=item["budget"], cash=item["budget"], value_date=None,
                        benchmark_index=None, benchmark_complete=False)
        result["total"] = result["launch_total"]
        result["date"] = result["launch_date"]
        return result

    def _last_closed_day(self, *, grace=False):
        eastern = self.now().astimezone(ET)
        day = eastern.date()
        # Recording starts at 16:10 even on early-close days. Allow it until 17:00 for alerts.
        cutoff = time(17) if grace else time(16, 10)
        if eastern.time() < cutoff:
            day -= timedelta(days=1)
        while not _trading(day):
            day -= timedelta(days=1)
        return day

    async def _daily_market(self):
        if not self._enabled("hunt"):
            return None, None
        try:
            day = self._last_closed_day()
            start = datetime.combine(day, time.min, ET).astimezone(UTC)
            end = datetime.combine(day + timedelta(days=1), time.min, ET).astimezone(UTC)
            async with self.db.session() as session:
                usage = await session.scalar(select(JudgeRun.usage).where(
                    JudgeRun.ok.is_(True), JudgeRun.at >= start, JudgeRun.at < end,
                ).order_by(JudgeRun.at.desc(), JudgeRun.id.desc()).limit(1))
        except Exception:
            logger.warning("Could not read the Hunting market summary")
            return None, None
        if not isinstance(usage, dict):
            return None, None
        briefing, call = usage.get("briefing"), usage.get("market_call")
        return (briefing.get("mood") if isinstance(briefing, dict) else None,
                call.get("direction") if isinstance(call, dict) else None)

    def _missing_closes(self, data, centre):
        accounts, daily, _, _, trades = data
        started = _utc(centre.feature_started_at())
        result = {}
        expected = self._last_closed_day(grace=True)
        for name in ("hold", "hunt"):
            account = accounts.get(name)
            if account is None or not self._enabled(name):
                continue
            # An unused Hunting allocation deliberately has no closing rows.
            if name == "hunt" and not any(row.sleeve == name for row in trades):
                continue
            boundary = max(started, _utc(account.started_at))
            saved = {row.date for row in daily if row.sleeve == name}
            day, missing = expected, 0
            # Compare with the recording schedule, not the market close.
            while datetime.combine(day, time(16, 10), ET).astimezone(UTC) >= boundary:
                if _trading(day):
                    if day.isoformat() in saved:
                        break
                    missing += 1
                day -= timedelta(days=1)
            if missing:
                result[name] = missing
        return result

    def _jobs(self, data, centre):
        _, daily, events, _, _ = data
        now = self.now()
        utc_day, eastern_day = now.date().isoformat(), now.astimezone(ET).strftime("%Y%m%d")
        for event in events:
            payload = _payload(event)
            if (event.source == "v2-crypto" and event.event_type == "daily_report"
                    and event.headline == utc_day and payload.get("ran") is True
                    and not payload.get("aborted_reason")):
                centre.mark_job("crypto", _utc(event.created_at))
            elif (event.source == "v2-hold" and event.acted_on
                  and event.event_type == "off_list_complete" and event.headline == eastern_day):
                centre.mark_job("halal", _utc(event.created_at))
            elif (event.source == "v2-hold" and event.acted_on
                  and event.event_type == "rebalance_complete"
                  and _utc(event.created_at).astimezone(self.zone).date() == now.astimezone(self.zone).date()):
                centre.mark_job("rebalance", _utc(event.created_at))
        expected = self._last_closed_day()
        for name in ("hold", "hunt"):
            if any(row.sleeve == name and row.date == expected.isoformat() for row in daily):
                # The row proves the close exists, but not what time it was saved.
                centre.mark_saved_job(f"{name}_close", expected)

    async def refresh(self, centre):
        """Refresh actual completion markers and missing-close problems for a tick."""
        data = await self._read()
        self._jobs(data, centre)
        await self._refresh_crypto(data, centre)
        missing = self._missing_closes(data, centre)
        valuation_problems = {problem["facts"].get("strategy") for problem in centre.open_problems()
                              if problem.get("cause") == "valuation_unavailable"}
        for name in ("hold", "hunt"):
            key = f"close:{name}"
            if name in missing and LABELS[name] not in valuation_problems:
                await centre.report(key, "close", {
                    "strategy": LABELS[name], "days": missing[name], "cause_code": "unknown",
                    "raw_text": f"No saved {name} closing value for {self._last_closed_day(grace=True).isoformat()}",
                })
            else:
                await centre.clear(key)

    def _crypto_history(self, data):
        """Count missed checks once each night's morning is due."""
        accounts, _, events, _, _ = data
        account = accounts.get("crypto")
        if account is None or not self._enabled("crypto"):
            return 0, None, None, set()
        now = self.now()
        morning_day = now.astimezone(self.zone).date()
        if now < self._morning(morning_day):
            morning_day -= timedelta(days=1)
        cutoff = self._morning(morning_day)
        day = cutoff.date()
        run_at = self._crypto_run_time()
        if datetime.combine(day, run_at, UTC) > cutoff:
            day -= timedelta(days=1)
        due_day = day.isoformat()
        reports = {event.headline: _payload(event) for event in events
                   if event.source == "v2-crypto" and event.event_type == "daily_report"}
        successful = {event.headline for event in events
                      if event.source == "v2-crypto" and event.event_type == "daily_report"
                      and _payload(event).get("ran") is True and not _payload(event).get("aborted_reason")}
        # A catch-up success also ends an older problem before the next summary.
        if any(value >= due_day for value in successful):
            return 0, due_day, None, successful
        report = reports.get(due_day)
        nights = 0
        started = _utc(account.started_at)
        while datetime.combine(day, run_at, UTC) >= started:
            if day.isoformat() in successful:
                break
            nights += 1
            day -= timedelta(days=1)
        return nights, due_day, report, successful

    def _crypto_run_time(self):
        config = _setting(self.v2, "crypto_swing", {})
        return time.fromisoformat(_setting(config, "run_after_utc", "00:05"))

    def _crypto_missing_ready(self, due_day, data, centre):
        config = _setting(self.v2, "crypto_swing", {})
        retry_window = timedelta(minutes=_setting(config, "retry_minutes", 30)
                                 * _setting(config, "max_attempts_per_day", 6))
        deadline = datetime.combine(date.fromisoformat(due_day), self._crypto_run_time(), UTC) + retry_window
        started = centre.started_at()
        if self.now() <= deadline or self.now() < started + timedelta(minutes=15):
            return False
        # A durable claim from this process proves the check started. Let the
        # engine's stuck monitor handle an unfinished run, not a missing report.
        for event in data[2]:
            if (event.source == "v2-crypto" and event.event_type == "daily_run"
                    and event.headline >= due_day):
                claim = _payload(event)
                attempted = claim.get("last_attempt_at")
                try:
                    if claim.get("status") == "running" and attempted and _utc(attempted) >= started:
                        return False
                except (TypeError, ValueError):
                    pass
        return True

    async def _refresh_crypto(self, data, centre):
        nights, due_day, report, successful = self._crypto_history(data)
        key = "problem:crypto:run"
        if not nights:
            await centre.clear(key)
            return
        previous = next((problem for problem in centre.open_problems() if problem["key"] == key), None)
        if previous:
            last_missed = previous["facts"].get("last_missed_date") or _utc(previous["first_seen"]).date().isoformat()
            if any(value >= last_missed for value in successful):
                # A success during downtime ends the old episode before new misses.
                await centre.clear(key)
        if report is None and not self._crypto_missing_ready(due_day, data, centre):
            return
        cause = "no_report" if report is None else report.get("cause_code") or msg.legacy_cause_code(
            report.get("aborted_reason", ""), domain="crypto")
        await centre.report(key, cause, {"domain": "crypto", "nights": nights, "last_missed_date": due_day,
            "raw_text": (report.get("aborted_reason") or cause) if report is not None else "No saved crypto daily report"})

    def _crypto(self, data, day):
        accounts, _, events, _, trades = data
        reports = [event for event in events if event.source == "v2-crypto"
                   and event.event_type == "daily_report" and event.headline == day.isoformat()]
        report = _payload(reports[-1]) if reports else {}
        account = accounts.get("crypto")
        scheduled = datetime.combine(day, self._crypto_run_time(), UTC)
        due = bool(account is not None and _utc(account.started_at) <= scheduled and self._enabled("crypto"))
        not_run = due and not reports
        failed = due and bool(reports) and not (report.get("ran") is True and not report.get("aborted_reason"))
        if report.get("aborted_reason") and not report.get("cause_code"):
            # Only stored legacy reports cross this compatibility boundary; new
            # callers of the centre must provide a cause code themselves.
            report["cause_code"] = msg.legacy_cause_code(report["aborted_reason"], domain="crypto")
        # A snapshot without a completed report does not prove the job finished.
        def names(side):
            symbols = [value.get("symbol") if isinstance(value, dict) else value
                       for value in report.get(side, ())]
            return tuple(dict.fromkeys(value.split("/", 1)[0] for value in symbols if isinstance(value, str)))
        ever_bought = any(row.sleeve == "crypto" and row.side == "buy" for row in trades)
        return report, failed, not_run, names("buys"), names("sells"), not ever_bought

    def _pause_extras(self, current, events, centre):
        now, day = self.now(), date.fromisoformat(current["date"])
        extras = []
        for name, values in current["strategies"].items():
            if values["state"] != "paused" or (name == "hunt" and not values["enabled"]):
                continue
            since = None
            for event in sorted(events, key=lambda item: item.id):
                if event.source != "v2-controls" or not (
                    _payload(event).get("sleeve") == name or event.headline == name
                ):
                    continue
                if event.event_type == "sleeve_resumed":
                    since = None
                elif event.event_type == "sleeve_paused" and since is None:
                    since = _utc(event.created_at)
            # A pause after yesterday's morning is on its first morning today.
            first = since is not None and self._morning(day - timedelta(days=1)) < since <= self._morning(day)
            extras.append(msg.SummaryExtra(msg.paused_reminder(msg.PausedReminderFacts(
                now=now, strategy=LABELS[name], since=since,
                reason=_pause_reason(values["state_reason"]),
                days=max(1, (day - since.astimezone(self.zone).date()).days + 1) if since is not None else None,
                first_morning=first,
            )), 2))
        pause = centre.pause_state()
        if pause.get("paused") and not pause.get("unknown"):
            since = pause.get("since") or pause.get("at") or pause.get("paused_at")
            extras.append(msg.SummaryExtra(msg.paused_reminder(msg.PausedReminderFacts(
                now=now, strategy=None, since=_utc(since) if since is not None else None,
            )), 2))
        return extras

    def _problem_extras(self, centre, *, crypto_nights=None):
        extras = []
        for problem in centre.open_problems():
            if problem.get("key") == "problem:crypto:run" and crypto_nights is not None and crypto_nights < 2:
                continue  # The saved success may still be waiting in the producer queue.
            facts = problem.get("facts") or {}
            if problem.get("cause") == "close" or problem.get("key", "").startswith("close:"):
                continue  # The close fragment is added once below.
            if not any(problem.get(field) for field in (
                "announcement_due_at", "escalation_due_at", "announced_at", "escalated_at",
            )):
                continue  # Short retries below their threshold remain silent.
            level = problem.get("threshold_level", problem.get("level", problem.get("severity", "warning")))
            if level not in ("alarm", "warning", "🚨", "⚠️"):
                continue
            first = problem.get("first_seen") or self.now()
            days = max(1, (self.now().astimezone(self.zone).date() - _utc(first).astimezone(self.zone).date()).days + 1)
            cause = problem.get("cause", problem.get("cause_code", "unknown"))
            supplied = facts.get("summary_message")
            if isinstance(supplied, msg.Message):
                fragment = supplied
            elif cause == "valuation_unavailable":
                fragment = msg.valuation_unavailable(facts.get("strategy", "Hold"),
                    facts.get("days", 0), facts.get("symbols", ()), summary=True)
            elif cause == "backup":
                fragment = _headline_fragment(msg.backup_problem())
            elif facts.get("health_check"):
                if facts["health_check"] == "memory":
                    continue
                fragment = _headline_fragment(msg.health_check_alert(msg.HealthCheckAlertFacts(
                    check=facts["health_check"], free_gb=facts.get("free_gb"),
                    minutes=max(15, int(problem.get("active_seconds", 0) // 60)),
                )))
            elif cause == "stuck":
                fragment = _headline_fragment(msg.bot_stuck(msg.BotStuckFacts(
                    minutes=max(45, int(problem.get("active_seconds", 0) // 60)),
                    crypto_since=_utc(first) if facts.get("engine") == "crypto" else None,
                )))
            elif cause == "stale":
                fragment = _headline_fragment(msg.halal_list_stale(msg.HalalListStaleFacts(
                    now=self.now(), age_days=facts.get("age_days", 0),
                    limit_date=_utc(facts["limit_date"]) if facts.get("limit_date") else None,
                )))
            elif problem.get("domain") == "launch":
                fragment = _headline_fragment(msg.launch_announcement(msg.LaunchAnnouncementFacts(
                    stage="alarm" if level in ("alarm", "🚨") else "warning", cause_code=cause,
                )))
            elif problem.get("domain") == "crypto":
                fragment = _headline_fragment(msg.crypto_daily_run_failed(msg.CryptoDailyRunFailedFacts(
                    nights=max(2, facts.get("nights", problem.get("missed_days", 2))), cause_code=cause,
                )))
            elif problem.get("domain") == "hunt":
                fragment = _headline_fragment(centre._problem_message(problem, alarm=level in ("alarm", "🚨")))
            elif level in ("alarm", "🚨"):
                fragment = msg.hold_offlist_check_failed(msg.HoldOfflistCheckFailedFacts(
                    now=self.now(), cause_code=cause, mode="open_summary", days=days,
                ))
            else:
                fragment = msg.hold_rebalance_failed(msg.HoldRebalanceFailedFacts(
                    now=self.now(), cause_code=cause, stage="summary", days=days,
                ))
            fragment = replace(fragment, severity="alarm" if level in ("alarm", "🚨") else "warning")
            extras.append(msg.SummaryExtra(fragment, 1 if level in ("alarm", "🚨") else 5))
        return extras

    def _rebalance(self, day, data):
        complete = any(event.source == "v2-hold" and event.event_type == "rebalance_complete"
                       and event.headline == day.strftime("%Y%m") and event.acted_on for event in data[2])
        return date.fromisoformat(next_rebalance_date(day, complete))

    async def build_messages(self, centre):
        """Build this morning's daily/monthly message; delivery remains the centre's."""
        now, day = self.now(), self.now().astimezone(self.zone).date()
        current = await self.snapshot(day)
        if current.get("messages"):
            return [msg.Message(**item) for item in current["messages"]]
        data = await self._read()
        self._jobs(data, centre)
        async with self.db.session() as session:
            saved_previous = await session.scalar(select(MorningSnapshot).where(
                MorningSnapshot.date < day.isoformat(),
            ).order_by(MorningSnapshot.date.desc()).limit(1))
        previous = deepcopy(saved_previous.payload) if saved_previous else self._derive(day - timedelta(days=1), data)
        launch_day = date.fromisoformat(current["launch_date"]) if current["launch_date"] else None
        first = saved_previous is None and launch_day is not None and launch_day >= day - timedelta(days=1)
        if first:
            previous = self._launch_anchor(current)
        current["previous_date"] = previous["date"]
        current["first_summary"] = first
        missing = self._missing_closes(data, centre)
        report, failed, not_run, bought, sold, no_coins = self._crypto(data, now.date())
        crypto_nights, _, _, _ = self._crypto_history(data)
        extras = self._problem_extras(centre, crypto_nights=crypto_nights) + self._pause_extras(current, data[2], centre)
        if failed:
            fragment = msg.crypto_daily_run_failed(msg.CryptoDailyRunFailedFacts(
                nights=1, cause_code=report.get("cause_code", "unknown"),
            ))
            # Its first line duplicates the strategy's primary summary line.
            extras.append(msg.SummaryExtra(replace(fragment, html=fragment.html.split("\n")[-1]), 3))
        for name in missing:
            if any(problem.get("cause") == "valuation_unavailable"
                   and problem.get("facts", {}).get("strategy") == LABELS[name]
                   for problem in centre.open_problems()):
                continue
            fragment = msg.close_not_recorded(msg.CloseNotRecordedFacts(strategy=LABELS[name], days=1))
            alarm = any(problem.get("key") == f"close:{name}"
                        and problem.get("level") == "alarm"
                        and (problem.get("announced_at") or problem.get("escalated_at"))
                        for problem in centre.open_problems())
            extras.append(msg.SummaryExtra(replace(fragment, severity="alarm" if alarm else "warning"),
                                           1 if alarm else 5))
        rebalance = self._rebalance(day, data)
        extras.append(msg.SummaryExtra(msg.rebalance_heads_up(msg.RebalanceHeadsUpFacts(
            now=now, rebalance_date=rebalance,
            holiday_date=day if day.day == 1 and day.weekday() < 5 and not _trading(day) else None,
            hold_paused=current["strategies"]["hold"]["state"] == "paused",
            globally_paused=bool(centre.pause_state().get("paused")),
        )), 4))
        queued = centre.summary_lines()
        extras.extend(msg.SummaryExtra(item["message"], item.get("priority", 5)) for item in queued)
        from mrmrktkt.dashboard.console import list_requests

        extras.append(msg.SummaryExtra(msg.requests_summary(len(await list_requests(self.db))), 0))
        week = None
        if day.weekday() == 5:
            prior_saturday = day - timedelta(days=7)
            since_launch = launch_day is not None and prior_saturday < launch_day
            anchor = self._launch_anchor(current) if since_launch else await self._anchor(prior_saturday, data, nearest=True)
            earlier = date.fromisoformat(anchor["date"]) if not since_launch and anchor["date"] != prior_saturday.isoformat() else None
            week = msg.weekly_summary(msg.WeeklySummaryFacts(
                now=now, change=_change(current["total"], anchor["total"]),
                since_launch=since_launch, earlier_snapshot=earlier,
            ))
        if day.day == 1:
            result = await self._month(current, previous, week, extras, rebalance, data, crypto_not_run=not_run)
        else:
            snapshots = {}
            for name, values in current["strategies"].items():
                snapshots[name] = msg.StrategySnapshot(
                    value=values["value"], cash=values["cash"],
                    change=msg.Change(_change(values["value"], previous["strategies"][name]["value"]).amount),
                    enabled=values["enabled"], paused=_paused(values),
                    ideas_open=sum(row.status in ("open", "closing") for row in data[3]) if name == "hunt" else None,
                )
            previous_at = self._morning(date.fromisoformat(previous["date"]))
            sessions = False
            check_day = previous_at.astimezone(ET).date()
            while check_day <= now.astimezone(ET).date():
                closes_at = datetime.combine(check_day, get_market_close(check_day), ET).astimezone(UTC)
                sessions = sessions or (_trading(check_day) and previous_at < closes_at <= now)
                check_day += timedelta(days=1)
            mood, direction = await self._daily_market()
            result = msg.daily_summary(msg.DailySummaryFacts(
                now=now, total=current["total"], day_change=_change(current["total"], previous["total"]),
                hold=snapshots["hold"], crypto=snapshots["crypto"], hunting=snapshots["hunt"],
                launch_date=launch_day, since_change=_change(current["total"], current["launch_total"]),
                previous_summary=date.fromisoformat(previous["date"]), first_summary=first,
                us_market_closed=not sessions, hold_close_missing="hold" in missing,
                hold_bought_yesterday=len({row.symbol for row in data[4]
                    if row.sleeve == "hold" and row.side == "buy"
                    and _utc(row.at).astimezone(self.zone).date() == day - timedelta(days=1)}) if first else None,
                crypto_failed=failed, crypto_not_run=not_run, crypto_no_coins=no_coins and first, crypto_bought=bought,
                crypto_sold=sold, crypto_skipped=sum(reason == "paused"
                    for reason in (report.get("skipped") or {}).values()),
                market_mood=mood, market_direction=direction, week=week, extras=tuple(extras),
            ))
        review = operator_summary_line(await get_note(self.db, (day - timedelta(days=1)).isoformat()))
        if review:
            result = replace(result, html=result.html + "\n" + review)
        current["messages"] = [asdict(result)]
        # Notes omitted to preserve the eight-line limit remain available to
        # /health and the next summary, rather than disappearing unseen.
        current["queued_keys"] = [item["key"] for item in queued
                                  if item["message"].html and all(
                                      line in result.html for line in item["message"].html.splitlines())]
        async with self.db.session() as session:
            stored = await session.get(MorningSnapshot, day.isoformat())
            stored.payload = current
            await session.commit()
        self._last = current
        return [result]

    async def _month(self, current, previous, week, extras, rebalance, data, *, crypto_not_run=False):
        now = self.now()
        day = date.fromisoformat(current["date"])
        month = (day - timedelta(days=1)).replace(day=1)
        # Unlike the daily template, this fixed label cannot name an older
        # summary date. Reconstruct yesterday so it never labels several days
        # of movement as a single day's result after an outage.
        if previous["date"] != (day - timedelta(days=1)).isoformat():
            previous = await self._anchor(day - timedelta(days=1), data)
        launch_day = date.fromisoformat(current["launch_date"]) if current["launch_date"] else None
        since_launch = launch_day is not None and launch_day >= month
        anchor = self._launch_anchor(current) if since_launch else await self._anchor(month, data)
        strategies = {}
        for name, values in current["strategies"].items():
            old = anchor["strategies"][name]
            change = _change(values["value"], old["value"])
            gap = None
            # Different morning snapshots can still reference the same saved close.
            complete = bool(values["benchmark_complete"] and old["benchmark_complete"]
                            and old.get("value_date") and values.get("value_date")
                            and values["value_date"] > old["value_date"])
            if complete and name == "crypto":
                metadata = {event.headline.removeprefix("crypto:"): _payload(event)
                            for event in data[2] if event.source == "v2-monitor"
                            and event.event_type == "crypto_benchmark"}
                # Every intervening UTC day must have a complete index: matching
                # endpoints alone cannot establish a month-long comparison.
                covered = date.fromisoformat(old["value_date"])
                end = date.fromisoformat(values["value_date"])
                while complete and covered <= end:
                    complete = bool(metadata.get(covered.isoformat(), {}).get("benchmark_complete"))
                    covered += timedelta(days=1)
            if complete and old["benchmark_index"]:
                benchmark = _change(values["benchmark_index"], old["benchmark_index"]).pct
                if benchmark is not None and change.pct is not None:
                    gap = change.pct - benchmark
            closed = [row for row in data[3] if row.closed_at is not None
                      and self._morning(month) <= _utc(row.closed_at) < self._morning(day)] if name == "hunt" else []
            profitable = sum(_number((row.score or {}).get("return")) is not None
                             and row.score["return"] > 0 for row in closed)
            all_scored = all(_number((row.score or {}).get("return")) is not None for row in closed)
            strategies[name] = msg.MonthlyStrategy(
                change=change, gap=gap, cash=values["cash"], enabled=values["enabled"],
                paused=_paused(values), ideas_closed=len(closed) if name == "hunt" else None,
                profitable_ideas=profitable if name == "hunt" and all_scored else None,
            )
        return msg.monthly_report(msg.MonthlyReportFacts(
            now=now, month=month, total=current["total"], change=_change(current["total"], anchor["total"]),
            hold=strategies["hold"], crypto=strategies["crypto"], hunting=strategies["hunt"],
            yesterday=_change(current["total"], previous["total"]),
            launch_date=launch_day if since_launch else None,
            rebalance_date=rebalance, market_closed_today=not _trading(day), week=week,
            crypto_not_run=crypto_not_run,
            extras=tuple(extra for extra in extras if extra.priority != 4),
        ))
