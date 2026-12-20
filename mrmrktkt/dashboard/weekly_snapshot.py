"""Whole-bot weekly facts, read only from saved closes and the strategy ledger."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from mrmrktkt.core.scheduler import ET, get_market_close
from mrmrktkt.dashboard import messages as m
from mrmrktkt.dashboard.console import list_requests
from mrmrktkt.dashboard.notification_snapshots import (
    _change,
    _number,
    _paused,
    _payload,
    _setting,
    _sum,
    _trading,
    _utc,
)
from mrmrktkt.dashboard.v2_views import next_rebalance_date
from mrmrktkt.hunt.analyst_test_result import read_analyst_test, result_data_dir
from mrmrktkt.hunt.store import ThesisStore
from mrmrktkt.storage.models import (
    EventRecord,
    Sleeve,
    SleeveDaily,
    SleevePosition,
    SleeveTransaction,
    Thesis,
)

logger = logging.getLogger(__name__)
NAMES = ("hold", "hunt", "crypto")
RIYADH = ZoneInfo("Asia/Riyadh")


@dataclass(frozen=True)
class Week:
    monday: date
    stock_start: date
    stock_end: date
    crypto_end: date


def completed_week(now: datetime, zone: ZoneInfo = RIYADH) -> Week:
    """Stock sessions end on Friday (or its preceding session), including half days."""
    local = _utc(now).astimezone(zone).date()
    saturday = local - timedelta(days=(local.weekday() - 5) % 7)
    monday = saturday - timedelta(days=5)
    stock_start, stock_end = monday - timedelta(days=1), saturday - timedelta(days=1)
    while not _trading(stock_start):
        stock_start -= timedelta(days=1)
    while not _trading(stock_end):
        stock_end -= timedelta(days=1)
    return Week(monday, stock_start, stock_end, _utc(now).date())


def _days(start: date, end: date):
    while start <= end:
        yield start
        start += timedelta(days=1)


def _close(name: str, day: date) -> datetime:
    return (datetime.combine(day, time.min, UTC) if name == "crypto" else
            datetime.combine(day, get_market_close(day), ET).astimezone(UTC))


def _period_values(name, account, saved, metadata, week):
    """Require every scheduled close; never substitute the latest earlier value."""
    if account is None:
        return None, None, None
    start = week.monday if name == "crypto" else week.stock_start
    end = week.crypto_end if name == "crypto" else week.stock_end
    launched = _utc(account.started_at) > _close(name, start)
    expected = [day for day in _days(start, end)
                if (name == "crypto" or _trading(day))
                and (not launched or _close(name, day) >= _utc(account.started_at))]
    if not expected or expected[-1] != end:
        return None, None, None
    rows = [saved.get((name, day.isoformat())) for day in expected]
    if any(row is None or _number(row.value) is None for row in rows):
        return None, None, None
    if name == "crypto" and any(
        not metadata.get((name, day.isoformat()))
        or metadata[(name, day.isoformat())].get("value_complete", True) is not True
        for day in expected
    ):
        return None, None, None
    baseline = _number(account.budget) if launched else rows[0].value
    value = rows[-1].value
    gap = None
    # A first saved close's index does not measure movement from the launch instant.
    if not launched and len(rows) >= 2:
        flag = "btc_complete" if name == "crypto" else "benchmark_complete"
        indexes = [row.btc_index if name == "crypto" else row.benchmark_index for row in rows]
        complete = all(metadata.get((name, day.isoformat()), {}).get(flag, name != "crypto") is True
                       for day in expected)
        if complete and all(_number(index) is not None and index > 0 for index in indexes):
            own, benchmark = _change(value, baseline), _change(indexes[-1], indexes[0])
            if own.pct is not None and benchmark.pct is not None:
                gap = own.pct - benchmark.pct
    return baseline, value, gap


def _trade_symbols(name, side, trades, week):
    zone = UTC if name == "crypto" else ET
    start = datetime.combine(week.monday, time.min, zone)
    end_day = week.crypto_end if name == "crypto" else week.monday + timedelta(days=5)
    end = datetime.combine(end_day, time.min, zone)
    seen, symbols = set(), []
    for row in trades:
        if (row.sleeve != name or row.side != side or row.quantity <= 0
                or not start <= _utc(row.at) < end):
            continue
        identity = ("order", row.client_order_id) if row.client_order_id else ("fill", row.id)
        if identity in seen:
            continue
        seen.add(identity)
        symbols.append(row.symbol.split("/", 1)[0] if name == "crypto" else row.symbol)
    return tuple(symbols)


async def _hunting_report(db, week_end, *, now=None):
    """The optional saved report must never delay or prevent the account's report."""
    try:
        report = await asyncio.wait_for(ThesisStore(db).weekly_report(week_end), timeout=1)
        if report is None:
            return None
        track, closed = report.get("track_record") or {}, report.get("closed", [])
        count, rate = track.get("count"), track.get("hit_rate")
        analyst = await read_analyst_test(result_data_dir(db=db), now=now) or {}
        facts = analyst.get("facts") or {}
        return m.HuntWeeklyReportFacts(
            week_end=week_end, opened=len(report.get("opened", [])), closed_count=len(closed),
            closed_results=tuple(row["return"] * 100 for row in closed if _number(row.get("return")) is not None),
            open_pct=report.get("open_pct"), open_amount=report.get("open_amount"),
            open_symbols=tuple(report.get("open_symbols", ())),
            closed_total=facts.get("total_closed_ideas", facts.get("closed_ideas", count)),
            beat_count=round(count * rate) if count is not None and rate is not None else None,
            analyst_test_summary=analyst.get("summary"),
            ai_cost=report.get("judge_spend_usd"), ai_runs=report.get("judge_runs"),
            moves=tuple(m.HuntingMove(symbol=row["symbol"], pct=row["ret_5d"] * 100)
                        for row in report.get("missed_opportunities", [])
                        if _number(row.get("ret_5d")) is not None and row["ret_5d"] > 0
                        and not row.get("held_hunt") and not row.get("held_hold")),
        )
    except Exception:
        logger.exception("Optional saved Hunting weekly report could not be read")
        return None


async def build_weekly_facts(db, config, now: datetime, *, globally_paused=False) -> m.WeeklyReportFacts:
    """Use a strict weekly close window, with launch cash as the only partial-week anchor."""
    now = _utc(now)
    telegram = _setting(config, "telegram", config)
    zone = ZoneInfo(_setting(telegram, "timezone", "Asia/Riyadh"))
    v2 = _setting(config, "v2", config)
    week = completed_week(now, zone)
    async with db.session() as session:
        accounts = {row.name: row for row in await session.scalars(select(Sleeve))}
        saved = {(row.sleeve, row.date): row for row in await session.scalars(select(SleeveDaily).where(
            SleeveDaily.date >= week.stock_start.isoformat(),
            SleeveDaily.date <= week.crypto_end.isoformat(),
        ))}
        events = list(await session.scalars(select(EventRecord).where(
            EventRecord.source == "v2-monitor",
            EventRecord.event_type.in_(("stock_benchmark", "crypto_benchmark")),
        ).order_by(EventRecord.id)))
        trades = list(await session.scalars(select(SleeveTransaction).order_by(
            SleeveTransaction.at, SleeveTransaction.id)))
        history_names = set(await session.scalars(select(SleeveDaily.sleeve).distinct()))
        positions = set(await session.scalars(select(SleevePosition.sleeve).where(
            SleevePosition.quantity != 0,
        )))
        ideas = list(await session.scalars(select(Thesis.status).where(Thesis.status.in_(("open", "closing")))))
    metadata = {tuple(event.headline.split(":", 1)): _payload(event) for event in events}
    strategies, baselines, values = {}, [], []
    for name in NAMES:
        account = accounts.get(name)
        enabled = bool(_setting(_setting(v2, "crypto_swing" if name == "crypto" else name, {}),
                                "enabled", name == "hold"))
        baseline, value, gap = _period_values(name, account, saved, metadata, week)
        strategies[name] = m.WeeklyStrategy(
            enabled=enabled, change=_change(value, baseline) if value is not None else None,
            gap=gap, paused=_paused({"state": account.state, "state_reason": account.state_reason})
            if account is not None and account.state == "paused" else "manual" if globally_paused else None,
            bought=_trade_symbols(name, "buy", trades, week), sold=_trade_symbols(name, "sell", trades, week),
        )
        # The monitor intentionally does not save closes for unused Hunting cash.
        # Cash with no positions or ledger activity is an exact allocation, even if disabled.
        untouched = (account is not None and name not in positions and name not in history_names
                     and not any(row.sleeve == name for row in trades)
                     and _number(account.cash) is not None and account.cash == account.budget
                     and _utc(account.started_at) <= now)
        baselines.append(baseline if baseline is not None else account.budget if untouched else None)
        values.append(value if value is not None else account.budget if untouched else None)
    starts = [_utc(account.started_at) for account in accounts.values()]
    launch = min(starts) if starts else None
    launch_date = (launch.astimezone(zone).date() if launch
                   and datetime.combine(week.monday, time.min, UTC) <= launch <= now else None)
    next_monday, next_sunday = week.monday + timedelta(days=7), week.monday + timedelta(days=13)
    rebalance = date.fromisoformat(next_rebalance_date(next_sunday, False))
    next_rebalance = rebalance if strategies["hold"].enabled and next_monday <= rebalance <= next_sunday else None
    weekdays = [day for day in _days(next_monday, next_sunday) if day.weekday() < 5]
    total, previous = _sum(values), _sum(baselines)
    return m.WeeklyReportFacts(
        now=now, week_end=week.stock_end, total=total, change=_change(total, previous),
        hold=strategies["hold"], hunting=strategies["hunt"], crypto=strategies["crypto"],
        launch_date=launch_date,
        hunting_report=await _hunting_report(db, week.stock_end, now=now) if strategies["hunt"].enabled else None,
        ideas_open=len(ideas) if strategies["hunt"].enabled else None,
        requests_open=len(await list_requests(db)), next_rebalance=next_rebalance,
        holidays=tuple(day for day in weekdays if not _trading(day)),
        early_closes=tuple(day for day in weekdays if _trading(day) and get_market_close(day) < time(16)),
    )
