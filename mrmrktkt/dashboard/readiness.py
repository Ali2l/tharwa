"""Read-only readiness facts and the pre-registered analyst evidence test."""
from __future__ import annotations

import asyncio
import json
import math
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from mrmrktkt.core.scheduler import ET, get_market_close, is_trading_day
from mrmrktkt.dashboard import today, v2_data
from mrmrktkt.dashboard.console import clean_text
from mrmrktkt.hunt.analyst_test_result import read_analyst_test, result_data_dir
from mrmrktkt.sleeves.monitor import SleeveMonitor
from mrmrktkt.storage import backup
from mrmrktkt.storage.models import (
    EventRecord,
    JudgeRun,
    NotificationProblem,
    ReadinessItem,
    Sleeve,
    SleeveDaily,
    SleeveTransaction,
    Thesis,
    ThesisEvent,
)
from mrmrktkt.storage.readiness import COMPUTED_KEYS, GROUPS, item_dict

window_days = 14
DISCLAIMER = "These are facts about the bot and its paper record. They are not advice and do not predict profit."
_GROUP_TITLES = ("The bot as a machine", "The paper record", "The evidence", "Your part")
# These are the sentences the daily check wrote before records carried `required`.
_LEGACY_NO_COMPARISON = "No connected account needed a comparison."
_LEGACY_CRYPTO_ACCOUNT = "Crypto account:"
_LEGACY_CRYPTO_MATCH = "Crypto account: records match"


def _at(value):
    return today._at(value)


def _day(value):
    try:
        return date.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _format_day(day, current):
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{day.day} {months[day.month - 1]}" + (f" {day.year}" if day.year != current.year else "")


def _count(count, singular, plural=None):
    return f"{count} {singular if count == 1 else plural or singular + 's'}"


def _history(days):
    return f"The bot has {_count(days, 'day')} of history."


def _gate(key, title, state="not_yet", detail="No saved history yet.", have=None, need=None):
    return {"key": key, "group": "machine" if key in {
        "uptime", "daily_checks", "records_match", "backups", "problems"} else "strategies",
        "title": title, "state": state, "detail": clean_text(detail, 3000),
        "progress": {"have": have, "need": need} if have is not None else None,
        "source": "computed"}


def _events(rows, source, kind):
    return [row for row in rows["events"] if row["source"] == source and row["event_type"] == kind]


def _checks(rows, days):
    result = {}
    for event in _events(rows, "v2-operator", "daily_checks"):
        day = _day(event.get("headline"))
        if day not in days:
            continue
        try:
            values = json.loads(event.get("content_snippet") or "null")
        except (ValueError, TypeError):
            values = None
        # A malformed latest record cannot establish a passing day.
        result[day] = {check["key"]: check for check in values if isinstance(check, dict)
                       and isinstance(check.get("key"), str)} if isinstance(values, list) else {}
    return result


def _comparison_gate(checks, key, title, history_days, current, *, days=None):
    results = {day: group[key]["ok"] for day, group in checks.items() if "ok" in group.get(key, {})}
    need = window_days
    if days is not None:
        need = len(days)
        for day in days:
            # Only an explicit None can excuse a day. A missing check remains due.
            if day not in results or results[day] is not None:
                continue
            check = checks[day][key]
            if "required" in check:
                if check["required"] == []:
                    need -= 1
                continue
            detail = check.get("detail", "")
            if not isinstance(detail, str):
                continue
            if detail == _LEGACY_NO_COMPARISON:
                need -= 1
            elif not is_trading_day(datetime.combine(day, time(), ET)):
                if _LEGACY_CRYPTO_MATCH in detail:
                    results[day] = True
                elif _LEGACY_CRYPTO_ACCOUNT not in detail:
                    need -= 1
    passed = sum(ok is True for ok in results.values())
    failures = [day for day, ok in results.items() if ok is False]
    if failures:
        detail = f"{_count(len(failures), 'daily check')} failed, most recently {_format_day(max(failures), current)}."
    elif days is not None:
        detail = f"{passed} of {need} due days passed so far."
        closed = len(days) - need
        if closed:
            detail += f" The stock market was closed on the other {_count(closed, 'day')}."
    else:
        detail = f"{passed} of {window_days} days passed so far." if passed else "No full day checked yet."
    if history_days < window_days:
        detail += " " + _history(history_days)
    elif not failures and passed < need:
        missing = need - passed
        detail += f" {_count(missing, 'day')} still {'needs' if missing == 1 else 'need'} a passing check."
    done = history_days >= window_days and need > 0 and passed == need
    return _gate("uptime" if key == "bot_up" else key, title,
                 "attention" if failures else "done" if done else "not_yet",
                 detail, passed, need)


def _daily_checks(checks, end, history_days):
    applicable = [(day, check) for day, group in checks.items() for check in group.values()
                  if type(check.get("ok")) is bool]
    covered = {day for day, _ in applicable}
    passed_days = covered - {day for day, check in applicable if check["ok"] is False}
    recent = sorted(((day, check) for day, check in applicable
                     if check["ok"] is False and day >= end - timedelta(days=7)),
                    key=lambda item: item[0], reverse=True)
    state = ("attention" if any(day >= end - timedelta(days=3) for day, _ in recent)
             else "done" if len(passed_days) == window_days and not recent else "not_yet")
    passed = sum(check["ok"] for _, check in applicable)
    if recent:
        detail = f"{_count(len(recent), 'check')} failed in the last 7 days, most recently {_format_day(recent[0][0], end)}."
    elif applicable:
        detail = f"All checks passed on {_count(len(passed_days), 'day')} so far ({passed} of {_count(len(applicable), 'check')})."
    else:
        detail = "No full day checked yet."
    detail += " " + (_history(history_days) if history_days < window_days else
                      f"{window_days} days with all checks passed are needed." if len(passed_days) < window_days else
                      "The 14-day record is complete.")
    return _gate("daily_checks", "Daily checks passed", state, detail, len(passed_days), window_days)


async def _backups(state, ledger, days, rows, checks, history_days, current):
    root = Path(getattr(state, "data_dir", None) or ledger._db._db_path.parent)
    location = getattr(state, "backup_location", "bot")
    folder = root / ("daily" if location == "mirror" else "backups")
    try:
        files = await asyncio.to_thread(backup._files, folder)
        dates = {day for path in files if (day := _day(path.stem.removeprefix("mrmrktkt-"))) is not None}
        status = await backup.backup_status(ledger._db, data_dir=root, location=location)
    except OSError:
        return _gate("backups", "Daily backups exist", "attention",
                     "The backup files could not be read." + (" " + _history(history_days) if history_days < window_days else ""),
                     0, window_days)
    covered = dates & days
    missing = sorted(days - covered)
    established = bool(days and dates and min(dates) <= min(days))
    if location == "bot":
        # A deleted oldest file must not erase proof that backups were already
        # due. Bot receipts cannot establish a separate mirror's local history.
        prior_receipt = bool(days) and any((day := _day(event.get("headline"))) is not None and day <= min(days)
                            for event in _events(rows, "v2-console", "backup_completed"))
        check_days = sum(type(group.get("backup", {}).get("ok")) is bool for group in checks.values())
        established = established or prior_receipt or check_days == window_days
    attention = bool(status.get("last_error") or missing and established)
    if status.get("last_error"):
        detail = "The latest backup attempt had a problem."
    elif history_days < window_days:
        detail = f"Backups exist for {_count(len(covered), 'day')} so far." if covered else "No daily backups saved yet."
    elif missing:
        detail = f"Backups are missing for {_count(len(missing), 'day')}, most recently {_format_day(missing[-1], current)}."
    else:
        detail = f"Backups exist for all {window_days} days."
    if history_days < window_days:
        detail += " " + _history(history_days)
    return _gate("backups", "Daily backups exist", "attention" if attention else
                 "done" if len(covered) == window_days else "not_yet", detail, len(covered), window_days)


def _problems(rows, checks, start, end, full_start, history_days):
    episodes = {}
    for event in rows["events"]:
        if event["source"] != "v2-console" or event["event_type"] not in {"problem_opened", "problem_fixed"}:
            continue
        payload = v2_data.event_payload(event)
        identity = (payload.get("problem_key") or event.get("headline"), payload.get("episode"))
        episode = episodes.setdefault(identity, {})
        episode["opened" if event["event_type"] == "problem_opened" else "resolved"] = _at(event["created_at"])
        if event["event_type"] == "problem_opened":
            episode["title"] = payload.get("title") or "A saved problem"
    for row in rows["problems"]:
        payload = row["payload"] if isinstance(row["payload"], dict) else {}
        episode = episodes.setdefault((row["key"], payload.get("episode")), {})
        for key, field in (("opened", "first_seen"), ("resolved", "resolved_at")):
            if key not in episode:
                episode[key] = _at(payload.get(field))
        episode.setdefault("title", payload.get("title") or "A saved problem")
    late = []
    for episode in episodes.values():
        opened, resolved = episode.get("opened"), episode.get("resolved")
        stop = min(resolved or end, end)
        if opened and opened < end and stop > start and stop - opened > timedelta(hours=24):
            late.append(opened)
    failed = any(group.get("problems", {}).get("ok") is False for group in checks.values())
    passed = sum(group.get("problems", {}).get("ok") is True for group in checks.values())
    lifecycle = [event for event in rows["events"] if event["source"] == "v2-console"
                 and event["event_type"] in {"bot_started", "bot_heartbeat"}]
    full_history = bool(lifecycle and min(_at(event["created_at"]) for event in lifecycle) <= full_start)
    state = "attention" if late or failed else "done" if passed == window_days or full_history else "not_yet"
    detail = (f"{_count(len(late), 'problem')} stayed open for more than a day."
              if late else "A daily check found a problem open for more than a day." if failed
              else "No problem stayed open for more than a day" + (" in the last 14 days." if history_days >= window_days else "."))
    if history_days < window_days:
        detail += " " + _history(history_days)
    return _gate("problems", "Problems resolved within a day", state, detail)


def _enabled(config, name):
    return bool(config.get("crypto_swing" if name == "crypto" else name, {}).get("enabled", False))


def _hold_rebalances(rows, telegram, now):
    if not _enabled(rows["config"], "hold"):
        return _gate("hold_rebalances", "Hold monthly rebalances", detail="Hold is off.", have=0, need=2)
    account = next((row for row in rows["accounts"] if row["name"] == "hold"), None)
    started = _at(account["started_at"]) if account else None
    if started is None:
        return _gate("hold_rebalances", "Hold monthly rebalances", detail="Hold has no saved launch yet.", have=0, need=2)
    completed, failures = {}, []
    for event in _events(rows, "v2-hold", "rebalance_snapshot"):
        payload = v2_data.event_payload(event)
        report = payload.get("report") or payload
        if not isinstance(report, dict) or not report:
            continue
        day = today._record_date(payload, event.get("headline")) or _at(event["created_at"]).astimezone(ET).date()
        if day < started.astimezone(ET).date() or _at(event["created_at"]) < started:
            continue
        if report.get("aborted_reason") or report.get("unfilled"):
            failures.append(day)
        elif "fills" in report or "unfilled" in report:
            completed.setdefault(day.strftime("%Y-%m"), day)
    jobs = today.next_jobs(rows["config"], telegram, rows["events"], now)
    upcoming = next((job["at"] for job in jobs if job["job"] == "hold_rebalance"), None)
    current = now.astimezone(ZoneInfo(telegram.timezone)).date()
    detail = (f"{len(completed)} completed, most recently {_format_day(max(completed.values()), current)}."
              if completed else "None completed yet.")
    if failures:
        detail += f" {_count(len(set(failures)), 'day')} had an incomplete rebalance, most recently {_format_day(max(failures), current)}."
    else:
        detail += (f" The next one is on {_format_day(_at(upcoming).astimezone(ET).date(), current)}."
                   if upcoming else " The next date is not available.")
    return _gate("hold_rebalances", "Hold monthly rebalances", "attention" if failures else
                 "done" if len(completed) >= 2 else "not_yet", detail, len(completed), 2)


async def _hold_record(rows, ledger, config, now, zone):
    if not _enabled(rows["config"], "hold"):
        return _gate("hold_record", "Hold's paper record", detail="Hold is off.", have=0, need=30)
    account = next((row for row in rows["accounts"] if row["name"] == "hold"), None)
    history = [row for row in rows["daily"] if row["sleeve"] == "hold" and _day(row["date"])]
    if not account or not history:
        return _gate("hold_record", "Hold's paper record", detail="Hold has no saved daily values yet.", have=0, need=30)
    started = _at(account["started_at"])
    live_days = max(0, (now.astimezone(zone).date() - started.astimezone(zone).date()).days) if started else 0
    recorded_days = max(0, (_day(history[-1]["date"]) - _day(history[0]["date"])).days)
    # No runtime providers: summaries can inspect saved closes but cannot fetch quotes.
    try:
        summaries = await SleeveMonitor(ledger, None, None, config).summaries()
        summary = next((row for row in summaries if row["name"] == "hold"), {})
    except (ValueError, TypeError, KeyError, AttributeError):
        summary = {}
    latest, budget = _number(history[-1]["value"]), _number(account["budget"])
    returns = (latest / budget - 1) * 100 if latest is not None and budget and budget > 0 else None

    result = f"{returns:+.2f}%" if returns is not None else "unavailable"
    drawdown = _number(summary.get("max_drawdown_pct"))
    drop = f"{abs(drawdown):.1f}%" if drawdown is not None else "unavailable"
    detail = f"{_count(live_days, 'day')} live; return since launch: {result}; worst drop so far: {drop}."
    market = _number(summary.get("benchmark_return_pct"))
    if recorded_days == 0:
        detail += " A comparison with the halal list needs at least two daily closes."
    elif market is None:
        detail += " A comparison with the halal list is not available for the saved daily closes."
    else:
        current = now.astimezone(zone).date()
        first_day, last_day = (_format_day(_day(row["date"]), current) for row in (history[0], history[-1]))
        first_saved_value = _number(history[0].get("value"))
        if first_saved_value is not None and first_saved_value > 0 and latest is not None:
            same = (latest / first_saved_value - 1) * 100
            detail += (f" Over the saved daily closes ({first_day} to {last_day}) Hold returned {same:+.2f}%"
                       f" and the halal list {market:+.2f}%.")
        else:
            detail += f" The halal list returned {market:+.2f}% over saved closes ({first_day} to {last_day})."
    return _gate("hold_record", "Hold's paper record", "done" if recorded_days >= 30 and len(history) >= 2 else "not_yet",
                 detail, recorded_days, 30)


def _hunting_runs(rows, now):
    if not _enabled(rows["config"], "hunt"):
        return _gate("hunting_runs", "Hunting analyst runs", detail="Hunting is off.", have=0, need=15)
    runs = [row for row in rows["judge_runs"] if _at(row["at"]) and _at(row["at"]) <= now]
    if not runs:
        return _gate("hunting_runs", "Hunting analyst runs", detail="No analyst runs have been saved yet.", have=0, need=15)
    first = min(_at(row["at"]) for row in runs).astimezone(ET)
    first_slot = today._judge_slot(first, rows["config"])
    slots = {}
    day = first.date()
    while day <= now.astimezone(ET).date():
        if is_trading_day(datetime.combine(day, time(), ET)):
            for value in rows["config"].get("hunt", {}).get("run_times_et", ()):
                try:
                    clock = time.fromisoformat(value)
                except (ValueError, TypeError):
                    continue
                at = datetime.combine(day, clock, ET)
                key = f"{day:%Y%m%d}-{clock:%H:%M}"
                if time(9, 30) <= clock < get_market_close(day) and at <= now and (first_slot is None or key >= first_slot):
                    slots[key] = day
        day += timedelta(days=1)
    completed = {slot for run in runs if run["ok"] is True
                 and (slot := today._judge_slot(run["at"], rows["config"])) in slots}
    days = {slots[slot] for slot in completed}
    done = len(days) >= 15 and bool(slots) and len(completed) * 10 >= len(slots) * 9
    detail = f"{len(completed)} of {_count(len(slots), 'scheduled run')} completed across {_count(len(days), 'trading day')}."
    detail += " Needs runs on 15 trading days, with at least 9 of every 10 scheduled runs completed."
    return _gate("hunting_runs", "Hunting analyst runs", "done" if done else "not_yet", detail, len(days), 15)


def _hunting_record(rows):
    if not _enabled(rows["config"], "hunt"):
        return _gate("hunting_record", "Hunting's paper record", detail="Hunting is off.", have=0, need=10)
    opened = [row for row in rows["theses"] if row.get("opened_at")]
    closed = [row for row in opened if row.get("closed_at") and row.get("status") == "closed"]
    plans = {}
    for event in rows["thesis_events"]:
        if event["kind"] == "entry_plan" and isinstance(event.get("detail"), dict):
            plans.setdefault(event["thesis_id"], event["detail"].get("benchmark_symbols"))
    excess = []
    for row in closed:
        score = row.get("score") or {}
        if plans.get(row["id"]) == ["SPY"] and isinstance(score, dict):
            value = _number(score.get("excess"))
            if value is not None:
                excess.append(value)
    cost = math.fsum(_number(row.get("cost_usd")) or 0 for row in rows["judge_runs"])
    mean = f"{math.fsum(excess) / len(excess) * 100:+.2f} percentage points" if excess else "unavailable"
    if not opened:
        detail = f"No ideas yet. Analyst cost so far: ${cost:.2f}."
    elif not closed:
        detail = f"No ideas have closed yet. {_count(len(opened), 'idea')} opened; analyst cost so far: ${cost:.2f}."
    elif not excess:
        detail = f"{_count(len(closed), 'idea')} closed; S&P 500 comparisons are unavailable. Analyst cost so far: ${cost:.2f}."
    else:
        detail = (f"{_count(len(closed), 'idea')} closed; {sum(value > 0 for value in excess)} of {len(excess)} compared beat the S&P 500. "
                  f"Average difference: {mean}; analyst cost: ${cost:.2f}")
        if len(excess) < len(closed):
            detail += f"; {len(closed) - len(excess)} without a comparison"
        detail += "."
    return _gate("hunting_record", "Hunting's paper record", "done" if len(closed) >= 10 else "not_yet",
                 detail, len(closed), 10)


def _crypto(rows):
    config = rows["config"].get("crypto_swing", {})
    if not config.get("enabled") or config.get("mode") != "alpaca_paper":
        reason = "Crypto is off." if not config.get("enabled") else "Crypto uses simulated orders; no orders from the Alpaca account are saved."
        return [_gate("crypto_checks", "Crypto nightly account checks", detail=reason, have=0, need=20),
                _gate("crypto_orders", "Crypto buys and sells recorded", detail=reason, have=0, need=2)]
    comparisons = []
    for event in _events(rows, "v2-crypto", "reconciliation"):
        payload = v2_data.event_payload(event)
        if payload.get("account") == "crypto" and type(payload.get("ok")) is bool:
            comparisons.append((_at(event["created_at"]), payload["ok"]))
    latest_by_day = {}
    for at, ok in comparisons:
        latest_by_day[at.date()] = ok
    reports = {}
    for event in _events(rows, "v2-crypto", "daily_report"):
        payload = v2_data.event_payload(event)
        report = payload.get("report") or payload
        if not isinstance(report, dict) or not report:
            continue
        day = today._record_date(payload, event.get("headline")) or _at(event["created_at"]).date()
        reports[day] = report.get("ran") is True and not bool(report.get("aborted_reason") or report.get("unfilled"))
    passed = sum(ok and latest_by_day.get(day) is True for day, ok in reports.items())
    mismatch = any(not ok for day, ok in latest_by_day.items() if day in reports)
    detail = (f"{_count(passed, 'nightly check')} on the Alpaca account so far, with records matching."
              if passed else "No nightly checks with matching records from the Alpaca account yet.")
    if mismatch:
        detail += " At least one check found records that did not match the Alpaca account."
    checks = _gate("crypto_checks", "Crypto nightly account checks", "attention" if mismatch else
                   "done" if passed >= 20 else "not_yet", detail, passed, 20)
    fills = {"buy": 0, "sell": 0}
    intents = {event["headline"]: event for event in _events(rows, "v2-crypto", "order_intent") if event.get("headline")}
    for event in intents.values():
        payload = v2_data.event_payload(event)
        booking = payload.get("booking")
        side = payload.get("side")
        if not event.get("acted_on") or side not in fills or not isinstance(booking, dict) or payload.get("booking_problem"):
            continue
        # A terminal partial fill still proves a real buy/sell; an in-flight
        # booking or a rejected order without a fill does not.
        if booking.get("status") not in {"filled", "cancelled", "expired"}:
            continue
        quantity, price, fees = (_number(booking.get(key)) for key in ("quantity", "price", "fees"))
        at = _at(booking.get("at"))
        if not quantity or quantity <= 0 or price is None or price <= 0 or fees is None or fees < 0 or at is None:
            continue
        transactions = [row for row in rows["transactions"] if row["sleeve"] == "crypto"
                        and row["client_order_id"] == event["headline"]]
        if not transactions or any(row["side"] != side or row["symbol"] != payload.get("symbol") for row in transactions):
            continue
        actual = [math.fsum(_number(row[key]) or 0 for row in transactions) for key in ("quantity", "fees")]
        gross = math.fsum((_number(row["quantity"]) or 0) * (_number(row["price"]) or 0) for row in transactions)
        matching = (math.isclose(actual[0], quantity, rel_tol=1e-9, abs_tol=1e-10)
                    and math.isclose(actual[1], fees, rel_tol=1e-9, abs_tol=0.000001)
                    and math.isclose(gross, quantity * price, rel_tol=1e-9, abs_tol=0.000001))
        later = [ok for checked, ok in comparisons if checked >= at]
        if matching and later and later[-1]:
            fills[side] += 1
    kinds = sum(count > 0 for count in fills.values())
    detail = (f"{_count(fills['buy'], 'buy')} and {_count(fills['sell'], 'sale')} filled on the Alpaca account, with records matching."
              if kinds else "No real orders fully checked yet." if intents else "No real orders yet.")
    if kinds < 2:
        detail += " One buy and one sale, both recorded correctly, are needed."
    orders = _gate("crypto_orders", "Crypto buys and sells recorded", "done" if kinds == 2 else "not_yet",
                   detail, kinds, 2)
    return [checks, orders]


def _safety(rows, checks, start, full_start, history_days):
    enabled = [name for name in ("hold", "hunt", "crypto") if _enabled(rows["config"], name)]
    if not enabled:
        return _gate("safety", "No strategy safety pauses", detail="All strategies are off.")
    names = {"hold": "Hold", "hunt": "Hunting", "crypto": "Crypto"}
    paused, recent = {}, set()
    for event in rows["events"]:
        if event["source"] != "v2-controls" or event["event_type"] not in {"sleeve_paused", "sleeve_resumed"}:
            continue
        payload, at = v2_data.event_payload(event), _at(event["created_at"])
        name = payload.get("sleeve") or event.get("headline")
        if name not in names:
            continue
        if name in paused and at >= start:
            recent.add(name)
        paused.pop(name, None)
        if event["event_type"] == "sleeve_paused" and payload.get("reason") != "manual":
            paused[name] = at
            if at >= start:
                recent.add(name)
    recent.update(paused)
    for account in rows["accounts"]:
        if account["state"] == "paused" and account["state_reason"] != "manual":
            recent.add(account["name"])
    if recent:
        return _gate("safety", "No strategy safety pauses", "attention",
                     f"{_count(len(recent), 'strategy', 'strategies')} had a safety pause or still {'has' if len(recent) == 1 else 'have'} one."
                     + (" " + _history(history_days) if history_days < window_days else " Owner pauses are not counted."))
    accounts = [row for row in rows["accounts"] if row["name"] in enabled]
    old_enough = len(accounts) == len(enabled) and all(
        _at(row["started_at"]) and _at(row["started_at"]) <= full_start for row in accounts)
    coverage = len([group for group in checks.values() if any(type(check.get("ok")) is bool for check in group.values())])
    historical = any(event["source"] == "v2-console" and event["event_type"] in {"bot_started", "bot_heartbeat"}
                     and _at(event["created_at"]) <= full_start for event in rows["events"])
    done = old_enough and (coverage == window_days or historical)
    return _gate("safety", "No strategy safety pauses", "done" if done else "not_yet",
                 "No strategy had a safety pause" + (" in the last 14 days." if history_days >= window_days else ".")
                 + (" " + _history(history_days) if history_days < window_days else ""))


async def readiness_response(state, *, now=None):
    """Combine manual facts and computed gates without fetching or changing data."""
    config, ledger = await v2_data.require_v2(state)
    system = getattr(state, "system_state", {}) or {}
    now = _at(now) or (_at(system.get("copy_at")) if system.get("saved_copy") else None) or datetime.now(UTC)
    zone = ZoneInfo(state.config.telegram.timezone)
    end_day = now.astimezone(zone).date()
    days = {end_day - timedelta(days=offset) for offset in range(1, window_days + 1)}
    full_start = datetime.combine(min(days), time(), zone).astimezone(UTC)
    end = datetime.combine(end_day, time(), zone).astimezone(UTC)
    rows = {"config": config.model_dump(mode="json")}
    async with ledger._db.session() as session:
        await session.execute(text("BEGIN"))
        for key, model, order in (("accounts", Sleeve, Sleeve.name), ("daily", SleeveDaily, SleeveDaily.date),
                                  ("events", EventRecord, EventRecord.created_at),
                                  ("transactions", SleeveTransaction, SleeveTransaction.at),
                                  ("judge_runs", JudgeRun, JudgeRun.at), ("theses", Thesis, Thesis.id),
                                  ("thesis_events", ThesisEvent, ThesisEvent.at),
                                  ("problems", NotificationProblem, NotificationProblem.key)):
            query = select(model).order_by(order)
            if key == "events":
                query = query.order_by(EventRecord.id)
            rows[key] = [v2_data.row_dict(row) for row in await session.scalars(query)]
        manual = [item_dict(row) for row in await session.scalars(select(ReadinessItem))
                  if row.key not in COMPUTED_KEYS and row.grp in GROUPS and row.source == "manual"]
    rows["events"] = [row for row in rows["events"] if _at(row["created_at"]) and _at(row["created_at"]) <= now]
    rows["daily"] = [row for row in rows["daily"] if _day(row["date"]) and _day(row["date"]) <= end_day]
    check_dates = [day for event in _events(rows, "v2-operator", "daily_checks")
                   if (day := _day(event.get("headline"))) is not None and day <= end_day]
    first_record = min(check_dates or [_day(row["date"]) for row in rows["daily"]], default=end_day)
    history_days = (end_day - first_record).days
    days = {day for day in days if day >= first_record}
    start = datetime.combine(min(days, default=end_day), time(), zone).astimezone(UTC)
    if not system.get("saved_copy"):
        v2_data._apply_runtime_pauses(ledger, rows["accounts"])
    checks = _checks(rows, days)
    items = [_comparison_gate(checks, "bot_up", "The bot stayed running", history_days, end_day),
             _daily_checks(checks, end_day, history_days),
             _comparison_gate(checks, "records_match", "Records match the accounts", history_days, end_day,
                              days=days),
             await _backups(state, ledger, days, rows, checks, history_days, end_day),
             _problems(rows, checks, start, end, full_start, history_days),
             _hold_rebalances(rows, state.config.telegram, now), await _hold_record(rows, ledger, config, now, zone),
             _hunting_runs(rows, now), _hunting_record(rows), *_crypto(rows),
             _safety(rows, checks, start, full_start, history_days)]
    for group in GROUPS:
        for index, item in enumerate(item for item in items if item["group"] == group):
            item["sort"] = (index + 1) * 10
    evidence = next((item for item in manual if item["key"] == "evidence_hunting"), None)
    if evidence is not None:
        await _hunting_evidence(evidence, state, now)
    items.extend(manual)
    groups = [{"key": group, "title": title, "items": [
        {key: item[key] for key in ("key", "group", "title", "state", "detail", "progress", "source")}
        for item in sorted(items, key=lambda item: (item["sort"], item["key"])) if item["group"] == group]}
        for group, title in zip(GROUPS, _GROUP_TITLES, strict=True)]
    return {"as_of": now.isoformat(), "window_days": window_days, "groups": groups,
            "counts": {value: sum(item["state"] == value for item in items) for value in ("done", "not_yet", "attention")},
            "disclaimer": DISCLAIMER}


async def _hunting_evidence(item, state, now):
    """Only reinterpret the owner-created item when a result file is available."""
    root = result_data_dir(getattr(state, "data_dir", None), db=getattr(state, "db", None))
    result = await read_analyst_test(root, now=now)
    if result is None:
        return
    verdict = result["verdict"]
    item.update(
        state="done" if verdict == "adds_value" else "not_yet", source="computed",
        detail=clean_text(f"Verdict: {verdict.replace('_', ' ')}. {result['summary']}", 3000),
        progress={"have": result["facts"]["closed_ideas"], "need": result["rule"]["min_ideas"]},
    )
