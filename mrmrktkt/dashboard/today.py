"""Owner-local daily console, projected from durable facts without inventing prices."""
from __future__ import annotations

import json
import math
import re
from datetime import UTC, date, datetime, time, timedelta
from html import unescape
from itertools import pairwise
from zoneinfo import ZoneInfo

from sqlalchemy import select

from mrmrktkt.core.scheduler import ET, get_market_close, is_trading_day
from mrmrktkt.dashboard import console, messages, v2_data, v2_views
from mrmrktkt.dashboard.controls import trading_paused
from mrmrktkt.storage.models import (
    Decision,
    EventRecord,
    JudgeRun,
    NotificationProblem,
    NotificationState,
)


def _at(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _strategy(value):
    return "hunting" if value == "hunt" else value


def _label(value):
    return {"hold": "Hold", "hunt": "Hunting", "hunting": "Hunting",
            "crypto": "Crypto", "system": "The bot"}.get(value, "The bot")


def _cause(data, strategy):
    code = data.get("cause_code") or data.get("cause") or "unknown"
    return unescape(messages.cause_phrase(code, domain="hunting" if strategy == "hunt" else strategy or "hold"))


def _item(at, kind, strategy, title, detail="", severity="info"):
    stamp = _at(at)
    return {"at": stamp.isoformat() if stamp else None, "kind": kind,
            "strategy": _strategy(strategy), "title": console.clean_text(title, 120), "detail": detail,
            "severity": severity}


def _orders(transactions, report, sleeve):
    """Use the same order identities for saved reports and incremental fills."""
    result = {"buy": {}, "sell": {}}
    for side, values in result.items():
        fills = (report.get("buys" if side == "buy" else "sells") or []) if sleeve == "crypto" else [
            fill for fill in report.get("fills") or [] if fill.get("side") == side]
        for index, fill in enumerate([*fills, *[tx for tx in transactions if tx.get("side") == side]]):
            key = fill.get("client_order_id") or fill.get("symbol") or f"unknown:{index}"
            values[key] = fill.get("symbol")
    return result


def _trade_title(sleeve, orders):
    unit = "coin" if sleeve == "crypto" else "stock"
    clauses = []
    for side, verb in (("buy", "bought"), ("sell", "sold")):
        count = len(set(orders[side].values()))
        if count:
            clauses.append(f"{verb} {count} {unit}{'s' if count != 1 else ''}")
    return f"{_label(sleeve)} " + ", ".join(clauses)


def _run_day(at, sleeve):
    return _at(at).astimezone(ET if sleeve in {"hold", "hunt"} else UTC).date().isoformat()


def _dated(value):
    """Only explicit ISO/compact trading dates qualify, never a numeric thesis id."""
    match = re.match(r"^(\d{4}-\d{2}-\d{2}|\d{8})(?:$|[-T :])", str(value or ""))
    if match:
        try:
            return date.fromisoformat(match[1])
        except ValueError:
            pass
    return None


def _record_date(payload, headline=None):
    return next((day for value in (payload.get("trading_date"), payload.get("date"),
                                  payload.get("run_id"), headline)
                 if (day := _dated(value)) is not None), None)


def _owner_day(at, zone, sleeve=None, trading_date=None):
    stamp = _at(at)
    if stamp is None:
        return None
    local_day = stamp.astimezone(zone).date()
    if sleeve in {"hold", "hunt"} and trading_date == local_day - timedelta(days=1):
        # Admit only the next owner day, through that day's New York session close.
        # A fill recovered on a later day stays on its actual timestamp's owner day.
        cutoff = datetime.combine(local_day, get_market_close(local_day), ET)
        if stamp <= cutoff:
            return trading_date
    return local_day


def _day_rows(rows, day, zone):
    """Resolve explicit stock runs before selecting, grouping and counting a day."""
    order_dates = {}
    stock_jobs = {"rebalance_snapshot", "rebalance_complete", "off_list_complete",
                  "score_complete", "judge_complete", "order_intent"}
    event_dates = {}
    for event in rows["events"]:
        sleeve = event.get("source", "").removeprefix("v2-")
        payload = v2_data.event_payload(event)
        explicit = _record_date(payload, event.get("headline"))
        if sleeve in {"hold", "hunt"}:
            if event.get("event_type") == "order_intent" and explicit:
                order_dates[event.get("headline")] = explicit
            if event.get("event_type") == "rebalance_snapshot" and explicit:
                for fill in (payload.get("report") or payload).get("fills") or []:
                    if fill.get("client_order_id"):
                        order_dates[fill["client_order_id"]] = explicit
        event_dates[id(event)] = _owner_day(
            event.get("created_at"), zone,
            sleeve if event.get("event_type") in stock_jobs else None, explicit,
        )
    transactions = []
    for row in rows["transactions"]:
        explicit = (_record_date(row) or order_dates.get(row.get("client_order_id"))
                    or _dated(v2_views._client_run(row.get("client_order_id"), row["sleeve"], row["symbol"])))
        if _owner_day(row["at"], zone, row["sleeve"], explicit) == day:
            transactions.append(row)
    thesis_events = []
    for row in rows["thesis_events"]:
        explicit = _record_date(row.get("detail") or {})
        if _owner_day(row["at"], zone, "hunt", explicit) == day:
            thesis_events.append(row)
    judge_runs = []
    for row in rows.get("judge_runs", []):
        matching = next((event for event in rows["events"]
                         if event["source"] == "v2-hunt" and event["event_type"] == "judge_complete"
                         and event.get("headline") == _judge_slot(row["at"], rows["config"])), None)
        explicit = (_record_date(v2_data.event_payload(matching), matching.get("headline"))
                    if matching else _record_date(row))
        if _owner_day(row["at"], zone, "hunt", explicit) == day:
            judge_runs.append(row)
    return {**rows, "transactions": transactions, "thesis_events": thesis_events,
            "judge_runs": judge_runs,
            "events": [event for event in rows["events"] if event_dates[id(event)] == day]}


def _run_items(rows):
    items, jobs, represented, off_list_runs = [], [], set(), set()
    snapshots, covered, snapshot_symbols = [], set(), set()
    for event in rows["events"]:
        pair = (event["source"], event["event_type"])
        if pair not in {("v2-hold", "rebalance_snapshot"), ("v2-crypto", "daily_report")}:
            continue
        sleeve = "hold" if pair[0] == "v2-hold" else "crypto"
        payload = v2_data.event_payload(event)
        report = payload.get("report") or payload
        run = str(payload.get("run_id") or payload.get("date") or event.get("headline"))
        snapshots.append((event, sleeve, report))
        represented.add((sleeve, run))
        run_day = payload.get("date") or _run_day(event["created_at"], sleeve)
        orders = _orders([], report, sleeve)
        for side, values in orders.items():
            for key, symbol in values.items():
                covered.add((sleeve, key))
                snapshot_symbols.add((sleeve, symbol, side, run_day))
    remaining = [row for row in rows["transactions"]
                 if (row["sleeve"], row.get("client_order_id")) not in covered
                 and (row.get("client_order_id") or (
                     row["sleeve"], row["symbol"], row["side"], _run_day(row["at"], row["sleeve"])) not in snapshot_symbols)]
    activity = v2_views.activity(remaining, rows["thesis_events"], [event for event in rows["events"]
                                if event["event_type"] not in {"rebalance_snapshot", "daily_report"}],
                                theses=rows["theses"], accounts=(),
                                limit=len(rows["transactions"]) + len(rows["thesis_events"]) + len(rows["events"]) + 1)
    for entry in activity:
        kind, sleeve, detail = entry["kind"], entry["sleeve"], entry["detail"]
        if kind in {"rebalance", "off_list_exit", "daily_run", "trades"}:
            report = detail.get("report") or {}
            report = report.get("report") or report
            orders = _orders(detail.get("transactions", []), report, sleeve)
            traded = any(orders.values())
            failed = bool(report.get("aborted_reason") or report.get("unfilled"))
            if sleeve == "crypto":
                # A nightly report supplies one receipt, even when no trade happened.
                represented.add((sleeve, str(detail.get("run_id"))))
            elif sleeve == "hold":
                represented.add((sleeve, str(detail.get("run_id"))))
                if kind == "off_list_exit":
                    off_list_runs.add(str(detail.get("run_id")))
            title = _trade_title(sleeve, orders) if traded else f"{_label(sleeve)} checked its stocks, bought nothing"
            if failed and not traded:
                title = f"{_label(sleeve)} could not finish its check"
            body = f"The check stopped: {_cause(report, sleeve)}." if failed else ""
            items.append(_item(entry["at"], "trade" if traded else "job", sleeve, title, body,
                               "warn" if failed else "good" if traded else "info"))
            if sleeve in {"hold", "crypto"}:
                jobs.append((_at(entry["at"]), failed))
        elif kind in {"paused", "resumed"}:
            paused = kind == "paused"
            label = _label(sleeve) if sleeve else "All buying"
            items.append(_item(entry["at"], "pause" if paused else "resume", sleeve,
                               f"{label} {'paused' if paused else 'resumed'}", "",
                               "warn" if paused else "good"))
        elif kind in {"opened", "closed", "rejected", "triggered"}:
            thesis = next((row for row in rows["theses"] if row["id"] == detail.get("thesis_id")), {})
            title = (thesis.get("proposal") or {}).get("title") or f"idea #{detail.get('thesis_id')}"
            items.append(_item(entry["at"], "trade" if kind in {"opened", "closed"} else "job",
                               "hunt", f"Hunting {kind} {title}", "", "good" if kind != "rejected" else "info"))
    # Keep each saved attempt, including an earlier failure followed by recovery.
    for event, sleeve, report in snapshots:
        orders = _orders([], report, sleeve)
        traded = any(orders.values())
        failed = bool(report.get("aborted_reason") or report.get("unfilled"))
        # `skipped` is only a subset of examined coins, not a checked count.
        title = (_trade_title(sleeve, orders) if traded else
                 f"{_label(sleeve)} could not finish its check" if failed else
                 "Crypto finished its nightly check, bought nothing" if sleeve == "crypto" else
                 "Hold finished the monthly rebalance, bought nothing")
        detail = f"The check stopped: {_cause(report, sleeve)}." if failed else ""
        items.append(_item(event["created_at"], "trade" if traded else "job", sleeve, title, detail,
                           "warn" if failed else "good" if traded else "info"))
        jobs.append((_at(event["created_at"]), failed))
    for event in rows["events"]:
        kind = event["event_type"]
        if event["source"] == "v2-hold" and kind == "off_list_complete" and event.get("acted_on"):
            # Sales already constitute the receipt for their halal check.
            matching = str(event.get("headline")) in off_list_runs
            if not matching:
                items.append(_item(event["created_at"], "job", "hold", "Hold finished the halal check"))
                jobs.append((_at(event["created_at"]), False))
        elif (event["source"] == "v2-hunt" and kind == "judge_complete" and event.get("acted_on")
              and not any(_judge_slot(row["at"], rows["config"]) == event.get("headline")
                          for row in rows.get("judge_runs", []))):
            items.append(_item(event["created_at"], "job", "hunt", "Hunting finished an AI run"))
            jobs.append((_at(event["created_at"]), False))
        elif event["source"] == "v2-hold" and kind == "rebalance_complete" and event.get("acted_on"):
            month = str(event.get("headline"))
            if not any(sleeve == "hold" and run.replace("-", "").startswith(month) for sleeve, run in represented):
                items.append(_item(event["created_at"], "job", "hold", "Hold finished the monthly rebalance"))
                jobs.append((_at(event["created_at"]), False))
    return items, jobs


def _judge_slot(at, config):
    local = _at(at).astimezone(ET)
    slots = []
    for value in config.get("hunt", {}).get("run_times_et", ("10:15", "13:00", "15:15")):
        try:
            slot = time.fromisoformat(value)
        except (ValueError, TypeError):
            continue
        if slot <= local.time().replace(tzinfo=None):
            slots.append(slot)
    return f"{local:%Y%m%d}-{max(slots):%H:%M}" if slots else None


def _problem_strategy(key, strategy):
    # Older missing-close problems and their console events defaulted to Hold.
    return "hunt" if key == "close:hunt" else strategy


def _problem_items(problems, events, state):
    items, seen = [], set()
    titles = {}
    for problem in problems:
        title = problem.get("title") or ""
        if not title and (problem.get("cause_code") or problem.get("cause")):
            title = _cause(problem, _problem_strategy(problem.get("key"), problem.get("domain")))
        titles[(problem.get("key"), problem.get("episode"))] = title.removeprefix("Problem: ")
    for event in events:
        if event["event_type"] == "problem_opened":
            payload = v2_data.event_payload(event)
            if payload.get("title"):
                titles[(payload.get("problem_key"), payload.get("episode"))] = payload["title"].removeprefix("Problem: ")
    for event in events:
        if event["event_type"] not in {"problem_opened", "problem_fixed", "bot_started", "bot_stopped"}:
            continue
        payload = v2_data.event_payload(event)
        kind = {"problem_opened": "problem", "problem_fixed": "fixed",
                "bot_started": "start", "bot_stopped": "stop"}[event["event_type"]]
        seen.add((payload.get("problem_key"), payload.get("episode"), kind))
        strategy = _problem_strategy(payload.get("problem_key"), payload.get("strategy"))
        title = payload.get("title") or "The bot changed state"
        if kind == "fixed":
            problem_title = titles.get((payload.get("problem_key"), payload.get("episode")))
            if not problem_title and (payload.get("cause_code") or payload.get("cause")):
                problem_title = _cause(payload, strategy)
            if problem_title:
                title = "Problem fixed: " + problem_title
            elif not payload.get("title"):
                title = "Problem fixed: an earlier problem is resolved"
        items.append(_item(event["created_at"], kind, strategy, title,
                           payload.get("detail") or "", payload.get("severity") or "info"))
    for problem in problems:
        strategy = _problem_strategy(problem.get("key"), problem.get("domain"))
        cause = titles.get((problem.get("key"), problem.get("episode")))
        for field, kind, prefix, severity in (("first_seen", "problem", "Problem: ", "alarm" if problem.get("level") == "alarm" else "warn"),
                                              ("resolved_at", "fixed", "Problem fixed: ", "good")):
            if problem.get(field) and (problem.get("key"), problem.get("episode"), kind) not in seen:
                title = cause or ("an earlier problem is resolved" if kind == "fixed" else "")
                items.append(_item(problem[field], kind, strategy, prefix + title, "", severity))
    # Legacy state proves these specific timestamps only, not every past restart.
    centre = state.get("centre") or {}
    for stamp, kind, title in ((centre.get("feature_started_at"), "start", "The bot started"),
                               ((state.get("orderly_stop") or {}).get("at"), "stop", "The bot stopped")):
        if stamp and not any(item["kind"] == kind and _at(item["at"]) == _at(stamp) for item in items):
            items.append(_item(stamp, kind, None, title))
    lifecycle = sorted((item for item in items if item["kind"] in {"start", "stop"}
                        and item["at"] is not None), key=lambda item: _at(item["at"]))
    for stopped, started in pairwise(lifecycle):
        if stopped["kind"] != "stop" or started["kind"] != "start":
            continue
        gap = _at(started["at"]) - _at(stopped["at"])
        if timedelta() <= gap < timedelta(minutes=5):
            minutes = int(gap.total_seconds() // 60)
            duration = "under a minute" if not minutes else f"{minutes} minute" + ("s" if minutes != 1 else "")
            items.remove(stopped)
            items.remove(started)
            items.append(_item(started["at"], "restart", None,
                               f"The bot restarted (was off for {duration})", severity="info"))
    return items


def _launch(rows):
    """The funding transaction is durable even when no launch event was emitted."""
    events = [(stamp, event) for event in rows["events"]
              if event.get("event_type") in {"launch", "launched"}
              and (stamp := _at(event.get("created_at"))) is not None]
    budgets = {account["name"]: v2_views._number(account.get("budget"))
               for account in rows["accounts"]}
    if events:
        stamp, event = min(events, key=lambda pair: pair[0])
        saved = v2_data.event_payload(event).get("budgets")
        if isinstance(saved, dict):
            for name in budgets:
                amount = v2_views._number(saved.get(name, saved.get(_strategy(name))))
                if amount is not None and amount >= 0:
                    budgets[name] = amount
        return stamp, budgets
    starts = [_at(account.get("started_at")) for account in rows["accounts"]]
    return min((stamp for stamp in starts if stamp is not None), default=None), budgets


def _money(value_start, value_end):
    change = (v2_views._number(value_end - value_start)
              if value_start is not None and value_end is not None else None)
    return {"value_start": value_start, "value_end": value_end, "change": change,
            "change_pct": v2_views._return(value_end, value_start) if change is not None else None}


def _cash_boundaries(account, rows, budget, launch_at, boundaries, now):
    """Rebuild cash-only boundaries, declining incomplete or inconsistent ledgers."""
    unknown = [None] * len(boundaries)
    if launch_at is None or budget is None or budget < 0:
        return unknown
    name, cash, holdings = account["name"], budget, {}
    transactions = []
    for row in rows["transactions"]:
        if row.get("sleeve") != name:
            continue
        at, quantity = _at(row.get("at")), v2_views._number(row.get("quantity"))
        price, fees = v2_views._number(row.get("price")), v2_views._number(row.get("fees"))
        side, symbol = row.get("side"), row.get("symbol")
        if (at is None or not launch_at <= at <= now or not isinstance(symbol, str) or not symbol
                or quantity is None or price is None or fees is None or fees < 0
                or side not in {"buy", "sell", "adjustment"}
                or (side == "adjustment" and (price < 0 or fees != 0))
                or (side != "adjustment" and (quantity <= 0 or price <= 0))):
            return unknown
        transactions.append((at, row.get("id") or 0, side, symbol, quantity, price, fees))
    pending = iter(sorted(enumerate(boundaries), key=lambda pair: pair[1]))
    boundary = next(pending, None)
    values = list(unknown)

    def save_before(at):
        nonlocal boundary
        while boundary is not None and boundary[1] <= at:
            index, stamp = boundary
            if launch_at <= stamp <= now and not any(holdings.values()):
                values[index] = cash
            boundary = next(pending, None)

    for at, _, side, symbol, quantity, price, fees in sorted(transactions):
        save_before(at)
        held = holdings.get(symbol, 0.0)
        if side == "buy":
            cash -= quantity * price + fees
            holdings[symbol] = held + quantity
        elif side == "sell":
            if math.isclose(held, quantity, rel_tol=1e-12, abs_tol=0):
                holdings[symbol] = 0.0
            elif quantity > held:
                return unknown
            else:
                holdings[symbol] = held - quantity
            cash += quantity * price - fees
        else:
            if held <= 0 or held + quantity < 0:
                return unknown
            holdings[symbol] = held + quantity
        if v2_views._number(cash) is None or v2_views._number(holdings[symbol]) is None:
            return unknown
    save_before(now)
    recorded = {}
    for position in rows["positions"]:
        if position.get("sleeve") != name:
            continue
        quantity, symbol = v2_views._number(position.get("quantity")), position.get("symbol")
        if quantity is None or quantity < 0 or symbol in recorded:
            return unknown
        recorded[symbol] = quantity
    recorded_cash = v2_views._number(account.get("cash"))
    if (recorded_cash is None or not math.isclose(cash, recorded_cash, rel_tol=1e-12, abs_tol=1e-6)
            or any(not math.isclose(holdings.get(symbol, 0), recorded.get(symbol, 0),
                                    rel_tol=1e-12, abs_tol=0)
                   for symbol in holdings.keys() | recorded.keys())):
        return unknown
    return values


def _start_value(rows, name, day, *, now, zone, launch):
    """Start of ``day`` in the caller's calendar, from saved facts or cash history."""
    saved = v2_views._daily_rows(rows["daily"]).get(name, [])
    account = next((row for row in rows["accounts"] if row["name"] == name), None)
    launch_at, budgets = launch
    launch_day = launch_at.astimezone(zone).date() if launch_at else None
    before = [row for row in saved if row["date"] < day.isoformat()]
    exact = next((row for row in saved if row["date"] == day.isoformat()), None)
    baseline = exact if name == "crypto" else before[-1] if before else None
    start = v2_views._number(baseline.get("value")) if baseline else None
    # A first crypto row is post-fill; launch fees belong in the launch return.
    start_is_launch = not before and day == launch_day and account is not None
    if start_is_launch:
        start = budgets.get(name)
    from_cash = False
    if account is None:
        start = 0.0
    elif start is None:
        boundary = datetime.combine(day, time(), zone).astimezone(UTC)
        start = _cash_boundaries(account, rows, budgets.get(name), launch_at, [boundary], now)[0]
        from_cash = start is not None
    if launch_day is not None and day < launch_day:
        start, from_cash = None, False
    return start, start_is_launch, from_cash


async def _values(state, rows, day, now, zone, launch):
    """Project saved trading dates; current totals share the overview valuation."""
    grouped = v2_views._daily_rows(rows["daily"])
    accounts = {account["name"]: account for account in rows["accounts"]}
    launch_at, budgets = launch
    launch_day = launch_at.astimezone(zone).date() if launch_at else None
    is_today = day == now.astimezone(zone).date()
    end_boundary = datetime.combine(day + timedelta(days=1), time(), zone).astimezone(UTC)
    current = {}
    paused = trading_paused(state)
    if is_today:
        prices = await v2_data.valuation_prices(state, rows)
        paused = trading_paused(state)
        overview = v2_views.overview(
            rows["accounts"], rows["daily"], rows["positions"], prices, rows["config"],
            as_of=now, paused=paused, events=rows["events"], transactions=rows["transactions"],
        )
        current = {sleeve["name"]: sleeve["value"] for sleeve in overview["sleeves"]}
    strategies = []
    for name in v2_views.SLEEVE_NAMES:
        account = accounts.get(name)
        config = rows["config"].get("crypto_swing" if name == "crypto" else name, {})
        state_name = ("off" if not account or not config.get("enabled", False)
                      or account.get("state") == "off" else "paused"
                      if paused or account.get("state") != "active" else "active")
        saved = grouped.get(name, [])
        before = [row for row in saved if row["date"] < day.isoformat()]
        exact = next((row for row in saved if row["date"] == day.isoformat()), None)
        start, start_is_launch, from_cash = _start_value(
            rows, name, day, now=now, zone=zone, launch=launch)
        carried = False
        if is_today:
            end = current.get(name)
        elif name == "crypto":
            end_row = next((row for row in saved
                            if row["date"] == (day + timedelta(days=1)).isoformat()), None)
            end = v2_views._number(end_row.get("value")) if end_row else None
        else:
            end_row = exact
            if end_row is None and before and not is_trading_day(datetime.combine(day, time(12), ET)):
                end_row, carried = before[-1], True
            end = v2_views._number(end_row.get("value")) if end_row else None
        if account is None:
            end = 0.0
        elif end is None and not is_today:
            cash_end = _cash_boundaries(
                account, rows, budgets.get(name), launch_at, [end_boundary], now)[0]
            if cash_end is not None:
                end, from_cash = cash_end, True
        if launch_day is not None and day < launch_day:
            start = end = None
            from_cash = False
        if day > now.astimezone(zone).date():
            end = None
        value = {"strategy": _strategy(name), **_money(start, end), "state": state_name,
                 "start_is_launch": start_is_launch, "end_is_carried": carried,
                 "from_cash": from_cash}
        if start is None or end is None:
            value["value_note"] = "prices_unavailable" if is_today and end is None else "no_close_yet"
        strategies.append(value)
    value_start = v2_views._sum(row["value_start"] for row in strategies)
    value_end = overview["total"]["value"] if is_today else v2_views._sum(row["value_end"] for row in strategies)
    result = {**_money(value_start, value_end), "strategies": strategies,
              "start_is_launch": any(row["start_is_launch"] for row in strategies),
              "end_is_carried": any(row["end_is_carried"] for row in strategies)}
    if value_start is None or value_end is None:
        result["value_note"] = "prices_unavailable" if is_today and value_end is None else "no_close_yet"
    return result


def scheduled_jobs_for_day(config, telegram, day):
    """Nominal job slots inside one owner-calendar day, shared with the operator."""
    if hasattr(config, "model_dump"):
        config = config.model_dump()
    day = date.fromisoformat(day) if isinstance(day, str) else day
    zone = ZoneInfo(telegram.timezone)
    start = datetime.combine(day, time(), zone).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(), zone).astimezone(UTC)
    jobs = []

    def append(job, strategy, title, at):
        at = at.astimezone(UTC)
        if start <= at < end:
            jobs.append({"job": job, "strategy": _strategy(strategy), "title": title,
                         "at": at.isoformat()})

    eastern_day = start.astimezone(ET).date()
    while eastern_day <= end.astimezone(ET).date():
        if is_trading_day(datetime.combine(eastern_day, time(12), ET)):
            if config.get("hold", {}).get("enabled", True):
                at = datetime.combine(eastern_day, time(10), ET)
                append("halal_check", "hold", "Hold halal check", at)
                if v2_views.next_rebalance_date(eastern_day, False) == eastern_day.isoformat():
                    append("hold_rebalance", "hold", "Hold monthly rebalance", at)
            if config.get("hunt", {}).get("enabled", False):
                for slot in dict.fromkeys(config["hunt"].get("run_times_et", ("10:15", "13:00", "15:15"))):
                    try:
                        clock = time.fromisoformat(slot)
                    except (ValueError, TypeError):
                        continue
                    if time(9, 30) <= clock < get_market_close(eastern_day):
                        append("hunting_run", "hunt", "Hunting AI run", datetime.combine(eastern_day, clock, ET))
        eastern_day += timedelta(days=1)
    if config.get("crypto_swing", {}).get("enabled", False):
        clock = time.fromisoformat(config["crypto_swing"].get("run_after_utc", "00:05"))
        utc_day = start.date()
        while utc_day <= end.date():
            append("crypto_check", "crypto", "Crypto nightly check", datetime.combine(utc_day, clock, UTC))
            utc_day += timedelta(days=1)
    append("daily_backup", None, "Daily backup", datetime.combine(day, time(3, 30), zone))
    append("daily_summary", None, "Daily summary",
           datetime.combine(day, time.fromisoformat(telegram.summary_time), zone))
    return sorted(jobs, key=lambda job: (job["at"], job["job"]))


def next_jobs(config, telegram, events, now):
    """Reuse nominal slots, retaining Hold's existing overdue completion markers."""
    jobs = []
    eastern = now.astimezone(ET)
    zone = ZoneInfo(telegram.timezone)
    day = now.astimezone(zone).date()
    upcoming = [job for offset in range(10)
                for job in scheduled_jobs_for_day(config, telegram, day + timedelta(days=offset))
                if _at(job["at"]) > now]

    def append(job, strategy, title, at):
        jobs.append({"job": job, "strategy": _strategy(strategy), "title": title,
                     "at": at.astimezone(UTC).isoformat()})

    if config.get("hold", {}).get("enabled", True):
        complete = any(event["source"] == "v2-hold" and event["event_type"] == "rebalance_complete"
                       and event.get("headline") == eastern.strftime("%Y%m") and event.get("acted_on") for event in events)
        day = date.fromisoformat(v2_views.next_rebalance_date(eastern.date(), complete))
        append("hold_rebalance", "hold", "Hold monthly rebalance", datetime.combine(day, time(10), ET))
        halal_done = any(event["source"] == "v2-hold" and event["event_type"] == "off_list_complete"
                         and event.get("headline") == eastern.strftime("%Y%m%d") and event.get("acted_on") for event in events)
        if (not halal_done and is_trading_day(eastern)
                and time(10) <= eastern.time().replace(tzinfo=None) < get_market_close(eastern.date())):
            halal_at = datetime.combine(eastern.date(), time(10), ET)
            append("halal_check", "hold", "Hold halal check", halal_at)
        else:
            candidate = next((job for job in upcoming if job["job"] == "halal_check"
                              and (not halal_done or _at(job["at"]).astimezone(ET).date() > eastern.date())), None)
            if candidate:
                jobs.append(candidate)
    for key in ("crypto_check", "hunting_run", "daily_summary"):
        candidate = next((job for job in upcoming if job["job"] == key), None)
        if candidate:
            jobs.append(candidate)
    return sorted(jobs, key=lambda job: job["at"])


async def today_response(state, day=None, *, now=None):
    now = _at(now) or datetime.now(UTC)
    rows = await v2_data.load_rows(state, activity=True, snapshot=True)
    telegram = state.config.telegram
    zone = ZoneInfo(telegram.timezone)
    day = day or now.astimezone(zone).date()
    start = datetime.combine(day, time(), zone).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(), zone).astimezone(UTC)
    db = state.sleeve_ledger._db
    async with db.session() as session:
        lifecycle = [v2_data.row_dict(row) for row in await session.scalars(select(EventRecord).where(
            EventRecord.source == "v2-console",
            EventRecord.event_type.in_(("problem_opened", "problem_fixed", "bot_started", "bot_stopped")),
        ).order_by(EventRecord.id))]
        problems = [{"key": row.key, **row.payload} for row in await session.scalars(select(NotificationProblem))]
        saved_state = {row.key: row.payload for row in await session.scalars(select(NotificationState))}
        rows["judge_runs"] = [v2_data.row_dict(row) for row in await session.scalars(select(JudgeRun))]
        decisions = [v2_data.row_dict(row) for row in await session.scalars(select(Decision).where(
            Decision.at >= start.replace(tzinfo=None), Decision.at < end.replace(tzinfo=None)))]
        saved_checks = await session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-operator", EventRecord.event_type == "daily_checks",
            EventRecord.headline == day.isoformat(),
        ).order_by(EventRecord.id.desc()).limit(1))
    try:
        checks = json.loads(saved_checks) if saved_checks else None
        if not isinstance(checks, list):
            checks = None
        else:
            for check in checks:
                if isinstance(check, dict):
                    check.setdefault("title_failed", check.get("title"))
    except (TypeError, ValueError):
        checks = None
    requests = await console.list_requests(db, status="all")
    note = await console.get_note(db, day.isoformat())
    def inside(at):
        return at is not None and start <= at < end

    selected = _day_rows(rows, day, zone)
    items, jobs = _run_items(selected)
    items.extend(item for item in _problem_items(problems, lifecycle, saved_state)
                 if inside(_at(item["at"])))
    launch = _launch(rows)
    if launch[0] is not None and launch[0].astimezone(zone).date() == day:
        total = v2_views._sum(launch[1].values())
        count = {1: "one strategy", 2: "two strategies", 3: "three strategies"}.get(
            len(launch[1]), f"{len(launch[1])} strategies")
        title = f"Bot launched with ${total:,.0f} across {count}" if total is not None else f"Bot launched across {count}"
        items = [item for item in items if item["kind"] != "start"]
        items.append(_item(launch[0], "start", None, title, severity="good"))
    for run in selected["judge_runs"]:
        items.append(_item(run["at"], "job", "hunt", "Hunting finished an AI run" if run["ok"]
                           else "Hunting could not finish an AI run", "", "info" if run["ok"] else "warn"))
        jobs.append((_at(run["at"]), not run["ok"]))
    for row in requests:
        if inside(_at(row["created_at"])):
            items.append(_item(row["created_at"], "request", None, "Needs you: " + row["title"], row["detail"],
                               "alarm" if row["urgency"] == "urgent" else "warn"))
    for row in decisions:
        items.append(_item(row["at"], "decision", row["area"], row["title"],
                           row["what"] + "\nWhy: " + row["why"] + ("\nEvidence: " + row["evidence"] if row["evidence"] else "")))

    items.sort(key=lambda item: item["at"], reverse=True)
    orders = {(row["sleeve"], row.get("client_order_id") or
               f"run:{_run_day(row['at'], row['sleeve'])}:{row['side']}:{row['symbol']}")
              for row in selected["transactions"] if row.get("side") in {"buy", "sell"}
              and row.get("quantity", 0) > 0}
    known_orders = {(row["sleeve"], row.get("client_order_id")) for row in selected["transactions"]}
    known_symbols = {(row["sleeve"], row["symbol"], row["side"], _run_day(row["at"], row["sleeve"]))
                     for row in selected["transactions"] if row.get("quantity", 0) > 0}
    unidentified = {(row["sleeve"], row["symbol"], row["side"], _run_day(row["at"], row["sleeve"]))
                    for row in selected["transactions"] if not row.get("client_order_id") and row.get("quantity", 0) > 0}
    for event in selected["events"]:
        if (event["source"], event["event_type"]) not in {
                ("v2-hold", "rebalance_snapshot"), ("v2-crypto", "daily_report")}:
            continue
        sleeve = "hold" if event["source"] == "v2-hold" else "crypto"
        payload = v2_data.event_payload(event)
        report = payload.get("report") or payload
        run_day = payload.get("date") or _run_day(event["created_at"], sleeve)
        for side, values in _orders([], report, sleeve).items():
            for order, symbol in values.items():
                signature = (sleeve, symbol, side, run_day)
                if ((sleeve, order) not in known_orders and signature not in unidentified
                        and (order != symbol or signature not in known_symbols)):
                    key = order if order != symbol else f"run:{run_day}:{side}:{symbol}"
                    orders.add((sleeve, key))
    is_today = day == now.astimezone(zone).date()
    values = await _values(state, rows, day, now, zone, launch)
    return {"date": day.isoformat(), "is_today": is_today, "timezone": telegram.timezone,
            "summary": {**values,
                        "orders": len(orders), "jobs_ran": len(jobs),
                        "jobs_failed": sum(failed for _, failed in jobs),
                        "problems_opened": sum(item["kind"] == "problem" for item in items),
                        "problems_fixed": sum(item["kind"] == "fixed" for item in items),
                        "requests_open": sum(row["status"] == "open" for row in requests)},
            "items": items, "checks": checks,
            "operator_note": {key: note[key] for key in ("written_at", "text", "author")} if note else None,
            "next": next_jobs(rows["config"], telegram, rows["events"], now)}
