"""Read-only hunt measurements, stored weekly reports and bounded plain-text replies."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
from collections import OrderedDict, defaultdict
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, time, timedelta
from numbers import Real
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select

from mrmrktkt.core.scheduler import ET, is_trading_day
from mrmrktkt.dashboard import messages as msg
from mrmrktkt.hunt.analyst_test_result import (
    compact_result,
    read_analyst_test,
    result_data_dir,
)
from mrmrktkt.hunt.judge import mentioned_symbols
from mrmrktkt.hunt.plain_language import idea_plain_language_flags
from mrmrktkt.hunt.store import ThesisRecord, thesis_gain_state
from mrmrktkt.sleeves.price_cache import cached_prices
from mrmrktkt.storage.models import EventRecord

logger = logging.getLogger(__name__)


async def stock_list_members(supplier, now: datetime):
    """Use the shared per-run context supplier, retaining simple offline adapters."""
    try:
        kwargs = {"now": now} if "now" in inspect.signature(supplier).parameters else {}
    except (TypeError, ValueError):
        kwargs = {}
    if inspect.iscoroutinefunction(supplier):
        return await supplier(**kwargs)
    result = await asyncio.to_thread(supplier, **kwargs)
    return await result if inspect.isawaitable(result) else result


def _utc(value: datetime | str) -> datetime:
    at = datetime.fromisoformat(value) if isinstance(value, str) else value
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time.min, ET).astimezone(UTC)


def _trading(day: date) -> bool:
    return is_trading_day(datetime.combine(day, time(12), ET))


def _sessions(week_end: date) -> list[date]:
    days, day = [], week_end
    while len(days) < 6:
        if _trading(day):
            days.append(day)
        day -= timedelta(days=1)
    return list(reversed(days))


def _daily_frame(closes: pd.DataFrame) -> pd.DataFrame:
    frame = closes.copy()
    index = pd.DatetimeIndex(frame.index)
    frame.index = (index.tz_convert(ET) if index.tz is not None else index).date
    if frame.index.has_duplicates:
        raise ValueError("Duplicate daily close dates")
    return frame.sort_index()


def _picks(record: ThesisRecord, active_only: bool = False) -> set[str]:
    return {pick["symbol"] for scenario in record.proposal["scenarios"]
            if not active_only or scenario["name"] == record.active_scenario
            for pick in scenario["picks"]}


def _holdings(events: list[dict]) -> dict[str, float]:
    quantities = defaultdict(float)
    for event in events:
        if event["kind"] == "fill":
            fill = event["detail"]
            quantities[fill["symbol"]] += fill["shares"] * (1 if fill["side"] == "buy" else -1)
    return {symbol: qty for symbol, qty in quantities.items() if qty > 1e-9}


def _price(value) -> bool:
    return (isinstance(value, Real) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def _reported_gain_state(proposal: dict, events: list[dict]) -> dict:
    """Enrich the read response without changing the trading gain observations."""
    state = thesis_gain_state(proposal, events)
    purchases = {}
    for event in events:
        fill = event.get("detail", {})
        if event.get("kind") != "fill" or fill.get("side") != "buy":
            continue
        symbol, shares, price = fill.get("symbol"), fill.get("shares"), fill.get("average_price")
        if not isinstance(symbol, str) or not _price(shares) or not _price(price):
            continue
        bought, cost = purchases.get(symbol, (0.0, 0.0))
        purchases[symbol] = bought + shares, cost + shares * price
    for position in state["position_gains"]:
        bought, cost = purchases.get(position["symbol"], (0.0, 0.0))
        average = cost / bought if bought else None
        position["avg_cost"] = average if _price(average) else None
        position["value"] = 0.0 if position["quantity"] == 0 else None
    return state


def marked_holdings_return(events: list[dict], prices: dict) -> float | None:
    """Cost-weighted return of remaining shares, excluding realized sales and fees."""
    holdings = {}
    for event in sorted(events, key=lambda row: (_utc(row["at"]), row.get("id", 0))):
        if event["kind"] != "fill":
            continue
        fill = event["detail"]
        shares, price = fill.get("shares"), fill.get("average_price")
        if not _price(shares) or not _price(price):
            return None
        quantity, cost = holdings.get(fill["symbol"], (0.0, 0.0))
        if fill["side"] == "buy":
            quantity, cost = quantity + shares, cost + shares * price
        elif fill["side"] == "sell" and quantity > 0 and shares <= quantity + 1e-9:
            remaining = max(0.0, quantity - shares)
            quantity, cost = remaining, cost * remaining / quantity
        else:
            return None
        holdings[fill["symbol"]] = quantity, cost
    held = {symbol: values for symbol, values in holdings.items() if values[0] > 1e-9}
    if not held or any(not _price(prices.get(symbol)) for symbol in held):
        return None
    cost = math.fsum(values[1] for values in held.values())
    value = math.fsum(quantity * prices[symbol] for symbol, (quantity, _) in held.items())
    result = value / cost - 1 if cost > 0 else None
    return result if result is not None and math.isfinite(result) else None


def benchmark_return(closes: pd.DataFrame, symbols: list[str], start: date, end: date,
                     *, end_prices: dict | None = None) -> float | None:
    """Benchmark return with exact endpoints; legacy multi-symbol plans still read."""
    if not symbols or end < start or not isinstance(closes, pd.DataFrame):
        return None
    try:
        index = pd.DatetimeIndex(closes.index)
        dates = (index.tz_convert(ET) if index.tz is not None else index).date
        returns = []
        for symbol in symbols:
            opening = closes.loc[dates == start, symbol]
            closing = (end_prices.get(symbol) if end_prices is not None else
                       closes.loc[dates == end, symbol].iloc[-1])
            if opening.empty or not _price(opening.iloc[-1]) or not _price(closing):
                return None
            returns.append(float(closing / opening.iloc[-1] - 1))
        return math.fsum(returns) / len(returns)
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def missed_opportunities(
    closes: pd.DataFrame, listed: list[str], theses: list[ThesisRecord],
    hold_symbols: set[str], week_end: date, top_n: int = 20, *,
    briefs: list[dict] | None = None, events: dict[int, list[dict]] | None = None,
) -> list[dict]:
    """Signed returns ranked by absolute size, using six exact trading closes.

    Holdings are the week-end snapshot. Optional run briefs and lifecycle/fill events
    supply facts absent from ThesisRecord. Without events, only an opened active
    scenario can imply hunt ownership; rejection reasons remain unavailable.
    """
    if top_n <= 0 or closes.empty or not _trading(week_end):
        return []
    frame, days = _daily_frame(closes), _sessions(week_end)
    if any(day not in frame.index for day in days):
        return []
    start = _day_start(week_end - timedelta(days=week_end.weekday()))
    end = _day_start(week_end + timedelta(days=1))
    seen = {symbol for run in briefs or [] if start <= _utc(run["at"]) < end
            for symbol in mentioned_symbols(listed, run.get("brief") or "")}
    records = [record for record in theses if _utc(record.created_at) < end]
    facts = {}
    for record in records:
        history = sorted([event for event in (events or {}).get(record.id, [])
                          if _utc(event["at"]) < end], key=lambda event: (_utc(event["at"]), event["id"]))
        status, reason = record.status, "reason unavailable"
        if events is not None:
            status = "waiting" if record.proposal["kind"] == "wait_for_trigger" else "pending_entry"
            for event in history:
                if event["kind"] == "status":
                    status = event["detail"]["to"]
                    reason = event["detail"]["reason"]
            held = set(_holdings(history))
        else:
            held = _picks(record, active_only=True) if (
                record.opened_at and _utc(record.opened_at) < end
                and (record.closed_at is None or _utc(record.closed_at) >= end)
            ) else set()
        facts[record.id] = (status, reason, held)
    result = []
    for symbol in sorted(set(listed) & set(frame.columns)):
        prices = pd.to_numeric(frame.loc[days, symbol], errors="coerce")
        if any(not math.isfinite(value) or value <= 0 for value in prices):
            continue
        matches = [record for record in records if symbol in _picks(record)]
        hunt = any(symbol in facts[record.id][2] for record in records)
        waiting = any(facts[record.id][0] in ("waiting", "pending_entry") for record in matches)
        rejected = sorted([record for record in matches if facts[record.id][0] == "rejected"],
                          key=lambda record: (_utc(record.created_at), record.id), reverse=True)
        why = ("held" if hunt or symbol in hold_symbols else "thesis_waiting" if waiting else
               f"rejected:{facts[rejected[0].id][1]}" if rejected else
               "seen_not_chosen" if symbol in seen else "not_seen")
        result.append({"symbol": symbol, "ret_5d": float(prices.iloc[-1] / prices.iloc[0] - 1),
                       "had_thesis": bool(matches), "held_hunt": hunt,
                       "held_hold": symbol in hold_symbols, "why_not": why})
    return sorted(result, key=lambda row: (-abs(row["ret_5d"]), row["symbol"]))[:top_n]


def judge_track_record(scored: list[dict]) -> dict:
    """Returns/excess and hit rate are fractions; ties do not beat the benchmark."""
    valid = [score for score in scored if isinstance(score.get("excess"), (int, float))
             and math.isfinite(score["excess"])]

    def summary(rows):
        count = len(rows)
        return {"count": count,
                "hit_rate": sum(row["excess"] > 0 for row in rows) / count if count else None,
                "mean_excess": math.fsum(row["excess"] for row in rows) / count if count else None}

    return {**summary(valid), "by_conviction": {
        conviction: summary([row for row in valid if row.get("conviction") == conviction])
        for conviction in ("low", "medium", "high")}}


def _units(text: str) -> int:
    # Telegram counts UTF-16 units; astral characters take two.
    return len(text.encode("utf-16-le")) // 2


def _clip(text: str, limit: int) -> str:
    if _units(text) <= limit:
        return text
    prefix, used = [], 0
    for char in text:
        cost = _units(char)
        if used + cost > max(0, limit - 64):
            break
        prefix.append(char)
        used += cost
    return "".join(prefix) + f"… [{len(text) - len(prefix)} characters omitted]"


def bounded_message(header: str, entries: list[str], limit: int = 4096) -> str:
    """Bound plain text without splitting HTML; count truncated characters/list entries."""
    complete = "\n".join([header, *entries])
    if _units(complete) <= limit:
        return complete
    lines = [_clip(header, limit - 80)]
    for index, entry in enumerate(entries):
        remaining = limit - 80 - _units("\n".join(lines)) - 1
        if _units(entry) > remaining:
            if remaining >= 100:
                lines.append(_clip(entry, remaining))
                index += 1
            if index < len(entries):
                lines.append(f"… [{len(entries) - index} entries omitted]")
            break
        lines.append(entry)
    return "\n".join(lines)


def _percent(value) -> str:
    return "unavailable" if value is None else f"{value:+.2%}"


class HuntReporting:
    """Shares the hunt store, ledger and bars; never submits an order or calls the judge."""

    def __init__(self, store, ledger, bars, stock_list_fn, cfg, notify=None, *, stock_closes_fn=None, data_dir=None):
        self.store, self.ledger, self.bars = store, ledger, bars
        self.stock_list_fn, self.cfg, self.notify = stock_list_fn, cfg, notify
        self.stock_closes_fn = stock_closes_fn
        self._result_data_dir = result_data_dir(data_dir, db=getattr(store, "_db", None))
        self._lock = asyncio.Lock()
        self._benchmark_lock = asyncio.Lock()
        self._benchmark_cache = OrderedDict()

    @property
    def enabled(self) -> bool:
        return self.cfg.enabled and self.cfg.hunt.enabled

    async def analyst_test(self, now=None):
        return compact_result(await read_analyst_test(self._result_data_dir, now=now))

    async def thesis(self, thesis_id: int) -> dict:
        record = await self.store.get(thesis_id)
        events = await self.store.events(thesis_id)
        gains = {record.id: _reported_gain_state(record.proposal, events)}
        marks = await self._open_marks([record], {record.id: events}, gains=gains)
        learning_periods = (await self.store.run_learning_periods({record.run_id})
                            if record.run_id is not None else {})
        return {**asdict(record), **gains[record.id],
                **marks.get(record.id, {}), "jargon": idea_plain_language_flags(record.proposal),
                "learning_period": learning_periods.get(record.run_id),
                "events": events}

    async def theses(self) -> list[dict]:
        records = await self.store.all()
        histories = {record.id: await self.store.events(record.id) for record in records}
        gains = {record.id: _reported_gain_state(record.proposal, histories[record.id])
                 for record in records}
        marks = await self._open_marks(records, histories, gains=gains)
        run_ids = {record.run_id for record in records if record.run_id is not None}
        learning_periods = await self.store.run_learning_periods(run_ids) if run_ids else {}
        return [{**asdict(record), **gains[record.id],
                 **marks.get(record.id, {}), "jargon": idea_plain_language_flags(record.proposal),
                 "learning_period": learning_periods.get(record.run_id)}
                for record in records]

    async def _open_marks(self, records, histories, *, gains=None) -> dict:
        opened = [record for record in records if record.status == "open"]
        result = {record.id: {"marked_return_pct": None, "benchmark_return_pct": None,
                              "relative_pts": None} for record in opened}
        if not opened:
            return result
        benchmarks, symbols = {}, set()
        for record in opened:
            events = histories[record.id]
            plans = sorted((event for event in events if event["kind"] == "entry_plan"),
                           key=lambda event: (_utc(event["at"]), event.get("id", 0)))
            benchmarks[record.id] = plans[0]["detail"].get("benchmark_symbols", []) if plans else []
            symbols.update(_holdings(events))
            symbols.update(benchmarks[record.id])
        fresh = await cached_prices(self.bars, symbols)
        today = datetime.now(ET).date()
        cached, cached_day = {}, None
        if any(any(not _price(fresh.get(symbol)) for symbol in _holdings(histories[record.id]))
               for record in opened):
            try:
                cached, cached_day = await self._cached_prices()
                cached = cached if isinstance(cached, dict) else {}
            except Exception:
                logger.warning("Open thesis recorded prices unavailable", exc_info=True)
        starts = [_utc(record.opened_at).astimezone(ET).date()
                  for record in opened if record.opened_at]
        closes = pd.DataFrame()
        if starts and any(benchmarks.values()):
            closes = await self._benchmark_closes(set().union(*benchmarks.values()),
                                                  min(starts), today)
        for record in opened:
            events = histories[record.id]
            current = all(_price(fresh.get(symbol)) for symbol in _holdings(events))
            prices, priced_day = (fresh, today) if current else (cached, cached_day)
            marked = self._marked_return(events, prices, priced_day)
            if marked is None:
                continue
            if gains is not None:
                for position in gains[record.id]["position_gains"]:
                    if position["quantity"] > 0 and _price(prices.get(position["symbol"])):
                        value = position["quantity"] * prices[position["symbol"]]
                        position["value"] = value if math.isfinite(value) else None
            benchmark = benchmark_return(
                closes, benchmarks[record.id], _utc(record.opened_at).astimezone(ET).date(),
                priced_day, end_prices=prices,
            ) if record.opened_at else None
            result[record.id] = {
                "marked_return_pct": marked * 100,
                "benchmark_return_pct": benchmark * 100 if benchmark is not None else None,
                "relative_pts": (marked - benchmark) * 100 if benchmark is not None else None,
            }
        return result

    async def _benchmark_closes(self, symbols, start: date, today: date) -> pd.DataFrame:
        trading_day = today
        while not _trading(trading_day):
            trading_day -= timedelta(days=1)
        key = trading_day, tuple(sorted(set(symbols)))
        async with self._benchmark_lock:
            for old_key in list(self._benchmark_cache):
                if old_key[0] != trading_day:
                    del self._benchmark_cache[old_key]
            cached = self._benchmark_cache.get(key)
            # A shorter request must not replace history needed by a longer one.
            if cached is not None and (cached[0] is None or cached[0] <= start):
                self._benchmark_cache.move_to_end(key)
                return cached[1]
            try:
                closes = await self.bars.closes(list(key[1]), max(5, (today - start).days + 5))
                if not isinstance(closes, pd.DataFrame):
                    raise TypeError("Invalid benchmark history")
                coverage = start
            except Exception:
                logger.warning("Open thesis benchmark history unavailable", exc_info=True)
                coverage, closes = None, pd.DataFrame()
            self._benchmark_cache[key] = (coverage, closes)
            self._benchmark_cache.move_to_end(key)
            while len(self._benchmark_cache) > 32:
                self._benchmark_cache.popitem(last=False)
            return closes

    async def _cached_prices(self) -> tuple[dict, date | None]:
        async with self.store._db.session() as session:
            row = await session.scalar(select(EventRecord).where(
                EventRecord.source == "v2-monitor", EventRecord.event_type == "daily_prices",
                EventRecord.headline.like("hunt:%"),
            ).order_by(EventRecord.headline.desc(), EventRecord.id.desc()).limit(1))
        return (json.loads(row.content_snippet), date.fromisoformat(row.headline.split(":", 1)[1])) \
            if row else ({}, None)

    @staticmethod
    def _marked_return(events, prices, priced_day):
        fills = [event for event in events if event["kind"] == "fill"]
        if not fills or priced_day is None or any(
            _utc(event["at"]) >= _day_start(priced_day + timedelta(days=1)) for event in fills
        ):
            return None
        return marked_holdings_return(fills, prices)

    async def theses_message(self, now: datetime) -> str:
        records = await self.store.open_and_waiting()
        prices, priced_day = await self._cached_prices()
        entries = []
        for record in records:
            days, day = 0, (_utc(record.opened_at).astimezone(ET).date() if record.opened_at else None)
            while day is not None and day < now.astimezone(ET).date():
                day += timedelta(days=1)
                days += _trading(day)
            value = self._marked_return(await self.store.events(record.id), prices, priced_day)
            picks = "; ".join(f"{scenario['name']}: " + ", ".join(p["symbol"] for p in scenario["picks"])
                              for scenario in record.proposal["scenarios"])
            entries.append(f"#{record.id} {record.proposal['title']} [{record.status}]\n"
                           f"{record.proposal['kind']}; active scenario: {record.active_scenario or 'none'}\n"
                           f"Picks {picks}; held {days} trading days; return {_percent(value)}")
        header = f"Open and waiting theses; returns at recorded close {priced_day or 'unavailable'}"
        return bounded_message(header, entries or ["No open or waiting theses."])

    async def thesis_message(self, thesis_id: int) -> str:
        row = await self.thesis(thesis_id)
        proposal = row["proposal"]
        entries = [f"{key}: {value}" for key, value in proposal.items() if key != "scenarios"]
        entries += [f"Scenario {scenario['name']}: {scenario['description']}\n" +
                    "\n".join(f"{pick['symbol']}: {pick['reason']}" for pick in scenario["picks"])
                    for scenario in proposal["scenarios"]]
        entries += [f"{event['at']} {event['kind']}: {json.dumps(event['detail'], ensure_ascii=False)}"
                    for event in row["events"]]
        return bounded_message(f"Thesis #{thesis_id}: {row['status']}\n"
                               "Complete text and event history: /api/theses/" + str(thesis_id), entries)

    async def judge_message(self, now: datetime) -> str:
        today = now.astimezone(ET).date()
        runs = await self.store.runs(_day_start(today), _day_start(today + timedelta(days=1)))
        errors = sum(not run["ok"] for run in runs)
        spend = math.fsum(run["cost_usd"] for run in runs)
        entries = [f"#{run['id']} {_utc(run['at']).astimezone(ET):%H:%M} ET "
                   f"{'ok' if run['ok'] else 'error: ' + str(run['error'])}; ${run['cost_usd']:.4f}"
                   for run in runs]
        return bounded_message(f"Judge {today} ET: {len(runs)} runs; {errors} errors; ${spend:.4f}", entries)

    async def maybe_weekly(self, now: datetime) -> dict | None:
        eastern = _utc(now).astimezone(ET)
        week_end = eastern.date() + timedelta(days=4 - eastern.weekday())
        while not _trading(week_end):
            week_end -= timedelta(days=1)
        if (not self.enabled or eastern.date() != week_end
                or (eastern.hour, eastern.minute) < (16, 10)
                or not await self.ledger.is_initialised()):
            return None
        analyst = await self.analyst_test(now=now)
        async with self._lock:
            if await self.store.weekly_report(week_end) is not None:
                return None
            members = await stock_list_members(self.stock_list_fn, now)
            listed = sorted({item[0] if isinstance(item, (tuple, list)) else item for item in members})
            if not listed:
                return None
            # Incomplete endpoint data must not permanently consume this week's marker.
            closes = (await self.stock_closes_fn(now) if self.stock_closes_fn is not None
                      else await self.bars.closes(listed, 6))
            frame = _daily_frame(closes)
            if any(day not in frame.index for day in _sessions(week_end)):
                return None
            records = await self.store.all()
            history = defaultdict(list)
            for event in await self.store.events():
                history[event["thesis_id"]].append(event)
            start_day = week_end - timedelta(days=week_end.weekday())
            start, end = _day_start(start_day), _day_start(week_end + timedelta(days=1))
            runs = await self.store.runs(start, end)
            moves = missed_opportunities(frame, listed, records,
                                         {p.symbol for p in await self.ledger.positions("hold")},
                                         week_end, briefs=runs, events=history)
            if not moves:
                return None
            scores = [{**record.score, "conviction": record.proposal["conviction"]}
                      for record in records if record.score is not None]
            report = {
                "week_start": start_day.isoformat(), "week_end": week_end.isoformat(),
                "generated_at": _utc(now).isoformat(), "missed_opportunities": moves,
                "opened": [{"id": r.id, "title": r.proposal["title"]} for r in records
                           if r.opened_at and start <= _utc(r.opened_at) < end],
                "closed": [{"id": r.id, "title": r.proposal["title"],
                            "return": r.score.get("return") if r.score else None} for r in records
                           if r.opened_at and r.closed_at and start <= _utc(r.closed_at) < end],
                "track_record": judge_track_record(scores),
                "judge_spend_usd": math.fsum(run["cost_usd"] for run in runs), "judge_runs": len(runs),
            }
            try:
                marks = await self._open_marks(records, history)
                costs, marked_values, symbols = {}, {}, set()
                for record in records:
                    if record.status != "open":
                        continue
                    held = _holdings(history[record.id])
                    symbols.update(held)
                    purchases = [event["detail"] for event in history[record.id]
                                 if event["kind"] == "fill" and event["detail"]["side"] == "buy"]
                    cost, before_fees = 0.0, 0.0
                    for symbol, quantity in held.items():
                        fills = [fill for fill in purchases if fill["symbol"] == symbol]
                        bought = sum(fill["shares"] for fill in fills)
                        if bought:
                            value = quantity * sum(fill["shares"] * fill["average_price"] for fill in fills) / bought
                            before_fees += value
                            cost += value + quantity * sum(fill.get("fees", 0) for fill in fills) / bought
                    costs[record.id] = cost
                    marked = marks.get(record.id, {}).get("marked_return_pct")
                    if marked is not None:
                        marked_values[record.id] = before_fees * (1 + marked / 100)
                complete = all(marks.get(identity, {}).get("marked_return_pct") is not None
                               for identity in costs)
                amount = sum(costs.values())
                report["open_amount"] = amount or None
                report["open_symbols"] = sorted(symbols)
                report["open_pct"] = ((sum(marked_values.values()) / amount - 1) * 100
                                      if complete and amount else None)
            except Exception:
                logger.exception("Hunt weekly open-idea marks could not be captured")
            if not await self.store.save_weekly_report(report, now):
                return None
            if analyst is not None:
                report = {**report, "track_record": {**report["track_record"], "analyst_test": analyst}}
            return report

    async def weekly_notification(self, now: datetime) -> msg.Message | None:
        """Read the last completed stock week; the notification clock owns delivery."""
        local = _utc(now).astimezone(ZoneInfo("Asia/Riyadh"))
        if not self.enabled or local.weekday() != 5 or local.hour < 8:
            return None
        week_end = local.date() - timedelta(days=1)
        while not _trading(week_end):
            week_end -= timedelta(days=1)
        report = await self.store.weekly_report(week_end)
        if report is None:
            return None
        track = report.get("track_record") or {}
        count, rate = track.get("count"), track.get("hit_rate")
        analyst = await self.analyst_test(now=now) or {}
        facts = analyst.get("facts") or {}
        closed = report.get("closed", [])
        return msg.hunt_weekly_report(msg.HuntWeeklyReportFacts(
            week_end=week_end, enabled=True, opened=len(report.get("opened", [])),
            closed_count=len(closed), closed_results=tuple(row["return"] * 100 for row in closed
                                                          if row.get("return") is not None),
            open_pct=report.get("open_pct"), open_amount=report.get("open_amount"),
            open_symbols=tuple(report.get("open_symbols", ())),
            closed_total=facts.get("total_closed_ideas", count),
            analyst_test_summary=analyst.get("summary"),
            beat_count=round(count * rate) if count is not None and rate is not None else None,
            ai_cost=report.get("judge_spend_usd"), ai_runs=report.get("judge_runs"),
            moves=tuple(msg.HuntingMove(symbol=row["symbol"], pct=row["ret_5d"] * 100)
                        for row in report.get("missed_opportunities", [])
                        if not row.get("held_hunt") and not row.get("held_hold")),
        ))

    async def summary_notifications(self, now: datetime) -> list[msg.Message]:
        """Daily-only observations, never an extra push for a failed AI request."""
        if not self.enabled:
            return []
        today = _utc(now).astimezone(ET).date()
        yesterday = today - timedelta(days=1)
        runs = await self.store.runs(_day_start(yesterday), _day_start(today))
        fragments = []
        if any(run.get("error") == "spend_cap" for run in runs):
            fragments.append(replace(msg.hunt_cycle_report(msg.HuntCycleReportFacts(
                now=now, enabled=True, event="budget", budget=self.cfg.hunt.daily_spend_cap_usd)),
                key=f"hunt:budget:{yesterday}"))
        elif (len(runs) >= max(1, len(self.cfg.hunt.run_times_et))
              and all(not run.get("ok") and run.get("error") == "api_error" for run in runs)):
            fragments.append(replace(msg.hunt_cycle_report(msg.HuntCycleReportFacts(
                now=now, enabled=True, event="ai_failed")), key=f"hunt:ai_failed:{yesterday}"))
        for record in await self.store.open_and_waiting():
            deadline = date.fromisoformat(record.proposal["deadline"])
            if record.opened_at and deadline - today == timedelta(days=3):
                fragments.append(replace(msg.hunt_cycle_report(msg.HuntCycleReportFacts(
                    now=now, enabled=True, event="ending", idea_id=record.id, end_date=deadline)),
                    key=f"hunt:ending:{record.id}:{deadline}"))
        return [replace(fragment, metadata={"summary_once": True}) for fragment in fragments]
