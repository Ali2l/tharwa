"""Readiness facts from real SQLite records, without engines or external prices."""
from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import delete, select

from mrmrktkt.core.config import AppConfig
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.core.scheduler import ET, get_market_close, is_trading_day
from mrmrktkt.dashboard.app import create_app
from mrmrktkt.dashboard.mirror import create_mirror_app
from mrmrktkt.dashboard.readiness import _format_day, readiness_response
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.storage import readiness as store
from mrmrktkt.storage.backup import run_backup
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import (
    EventRecord,
    JudgeRun,
    ReadinessItem,
    Sleeve,
    SleeveDaily,
    SleevePosition,
    SleeveTransaction,
    Thesis,
    ThesisEvent,
)

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
ZONE = ZoneInfo("Asia/Riyadh")
BUDGETS = {"hold": 600.0, "hunt": 250.0, "crypto": 150.0}
KEYS = {
    "uptime", "daily_checks", "records_match", "backups", "problems",
    "hold_rebalances", "hold_record", "hunting_runs", "hunting_record",
    "crypto_checks", "crypto_orders", "safety",
}
DISCLAIMER = (
    "These are facts about the bot and its paper record. "
    "They are not advice and do not predict profit."
)
CHECKS = {
    "bot_up": "The bot stayed running",
    "jobs_ran": "The scheduled checks ran",
    "records_match": "The records match the accounts",
    "problems": "Problems are being resolved",
    "safety": "The strategies are within their safety limits",
    "spend": "The analyst stayed within the spending limit",
    "backup": "A backup was saved",
}


@pytest.fixture
async def readiness_db(tmp_path):
    db = Database(tmp_path / "mrmrktkt.db")
    await db.initialize()
    try:
        yield db
    finally:
        await db.close()


def _event(source, kind, headline, at, payload=None, *, acted_on=True):
    return EventRecord(source=source, event_type=kind, headline=headline,
                       content_snippet=json.dumps(payload if payload is not None else {}),
                       created_at=at, acted_on=acted_on)


def _items(response):
    return {item["key"]: item for group in response["groups"] for item in group["items"]}


async def _state(db, *, now=NOW, days_live=1, hunting=True, crypto_mode="alpaca_paper"):
    cfg = AppConfig()
    cfg.v2.enabled = cfg.v2.crypto_swing.enabled = True
    cfg.v2.hunt.enabled = hunting
    cfg.v2.crypto_swing.mode = crypto_mode
    cfg.telegram.timezone = ZONE.key
    ledger = SleeveLedger(db)
    await ledger.initialise(BUDGETS)
    async with db.session() as session:
        for account in await session.scalars(select(Sleeve)):
            account.started_at = now - timedelta(days=days_live)
        await session.commit()
    return SimpleNamespace(db=db, config=cfg, sleeve_ledger=ledger,
                           data_dir=db._db_path.parent, backup_location="bot")


async def _checks(db, *, now=NOW, count=14, failures=None, nulls=()):
    last = now.astimezone(ZONE).date() - timedelta(days=1)
    failures = failures or {}
    async with db.session() as session:
        for age in range(count):
            day = last - timedelta(days=age)
            checks = [{"key": key, "title": title, "title_failed": title + " failed",
                       "ok": None if key in nulls else key not in failures.get(age + 1, ()),
                       "detail": "A scheduled check did not finish." if key in failures.get(age + 1, ())
                       else "The saved check passed."} for key, title in CHECKS.items()]
            session.add(_event("v2-operator", "daily_checks", day.isoformat(),
                               min(now, datetime.combine(day + timedelta(days=1), time(4, 30), UTC)), checks))
        await session.commit()


async def _backups(db, *, now=NOW, count=14):
    last = now.astimezone(ZONE).date() - timedelta(days=1)
    for age in range(count):
        day = last - timedelta(days=age)
        await run_backup(db, now=datetime.combine(day, time(3, 30), ZONE).astimezone(UTC),
                         timezone=ZONE.key)


async def _hold(db, *, months=("2026-11-02", "2026-12-01")):
    async with db.session() as session:
        for stamp in months:
            day = date.fromisoformat(stamp)
            at = datetime.combine(day, time(10), ET).astimezone(UTC)
            session.add(_event("v2-hold", "rebalance_snapshot", day.strftime("%Y%m%d"), at,
                               {"date": stamp, "run_id": day.strftime("%Y%m%d"),
                                "report": {"aborted_reason": None, "unfilled": [], "fills": []}}))
            session.add(_event("v2-hold", "rebalance_complete", day.strftime("%Y%m"),
                               at + timedelta(seconds=1)))
        for day, value, comparison in (("2026-11-30", 620, 100), ("2026-12-15", 589, 102),
                                       ("2026-12-30", 660, 105)):
            session.add(SleeveDaily(sleeve="hold", date=day, value=value, cash=value,
                                    benchmark_index=comparison))
        await session.commit()


def _trading_days(count, *, now=NOW):
    days = []
    day = now.astimezone(ET).date() - timedelta(days=1)
    while len(days) < count:
        if is_trading_day(datetime.combine(day, time(12), ET)):
            days.append(day)
        day -= timedelta(days=1)
    return list(reversed(days))


async def _hunting(db, *, days=15, missing=0, duplicates=0, ideas=10, benchmark="SPY"):
    slots = [datetime.combine(day, time.fromisoformat(slot), ET).astimezone(UTC)
             for day in _trading_days(days) for slot in ("10:15", "13:00", "15:15")
             if time.fromisoformat(slot) < get_market_close(day)]
    async with db.session() as session:
        for index, at in enumerate(slots):
            # Retain failed attempts so missing slots cannot move the observed start.
            session.add(JudgeRun(at=at, ok=index not in range(0, missing * 3, 3), cost_usd=0.1, usage={}))
        for index in range(duplicates):
            session.add(JudgeRun(at=slots[-1] + timedelta(seconds=index + 1),
                                 ok=True, cost_usd=0.1, usage={}))
        for index in range(ideas):
            opened, closed = NOW - timedelta(days=25), NOW - timedelta(days=2)
            thesis = Thesis(proposal={"title": f"Idea {index + 1}"}, status="closed",
                            created_at=opened, updated_at=closed, opened_at=opened, closed_at=closed,
                            score={"return": 0.03, "benchmark_return": 0.01,
                                   "excess": 0.02 if index < 6 else -0.01})
            session.add(thesis)
            await session.flush()
            session.add(ThesisEvent(thesis_id=thesis.id, kind="entry_plan", at=opened,
                                    detail={"benchmark_symbols": [benchmark]}))
        await session.commit()
    return slots


async def _crypto(db, ledger, *, real=True, comparisons=True, sell=True, count=20, ran=True):
    async with db.session() as session:
        for age in range(1, count + 1):
            day = NOW.date() - timedelta(days=age)
            at = datetime.combine(day, time(0, 5), UTC)
            session.add(_event("v2-crypto", "daily_report", day.isoformat(), at,
                               {"date": day.isoformat(), "ran": ran, "buys": [], "sells": [],
                                "unfilled": [], "aborted_reason": None}))
            if comparisons:
                session.add(_event("v2-crypto", "reconciliation", "crypto", at + timedelta(minutes=5),
                                   {"account": "crypto", "ok": True, "detail": "The records match."}))
        await session.commit()
    for side, age in (("buy", 16), ("sell", 15)):
        if side == "sell" and not sell:
            continue
        at = datetime.combine(NOW.date() - timedelta(days=age), time(0, 6), UTC)
        coid = f"v2-crypto-{at:%Y%m%d}-1-BTC"
        await ledger.record_fill("crypto", "BTC/USDT", side, 1, 10, 0.01, coid, at)
        if real:
            async with db.session() as session:
                session.add(_event("v2-crypto", "order_intent", coid, at,
                                   {"symbol": "BTC/USDT", "side": side, "quantity": 1,
                                    "min_trade_increment": 0.000001, "at": at.isoformat(),
                                    "booking": {"quantity": 1, "price": 10, "fees": 0.01,
                                                "filled_quantity": 1, "unfilled_quantity": 0,
                                                "status": "filled", "at": at.isoformat()}}))
                await session.commit()


async def _all_met(db):
    state = await _state(db, days_live=90)
    await _checks(db)
    await _hold(db)
    await _hunting(db)
    await _crypto(db, state.sleeve_ledger)
    await _backups(db)
    return state


@pytest.mark.parametrize("day,current,expected", [
    (date(2026, 12, 1), date(2026, 11, 27), "1 Dec"),
    (date(2025, 11, 25), date(2026, 11, 27), "25 Nov 2025"),
    (date(2027, 1, 4), date(2026, 12, 31), "4 Jan 2027"),
])
def test_readiness_date_format_uses_plain_dates_and_only_other_years(day, current, expected):
    assert _format_day(day, current) == expected


@pytest.mark.parametrize("source", ["checks", "daily", "empty", "today"])
async def test_machine_window_never_predates_its_first_saved_daily_record(readiness_db, source):
    state = await _state(readiness_db, days_live=90)
    history_days = 3 if source in {"checks", "daily"} else 0
    first = NOW.astimezone(ZONE).date() - timedelta(days=history_days)
    if source == "checks":
        await _checks(readiness_db, count=3)
    async with readiness_db.session() as session:
        if source != "empty":
            # Earlier daily values must not override the first saved check.
            saved = first - timedelta(days=20) if source == "checks" else first
            session.add(SleeveDaily(sleeve="hold", date=saved.isoformat(), value=600,
                                    cash=600, benchmark_index=100))
        for kind, at in (("problem_opened", NOW - timedelta(days=10)),
                         ("problem_fixed", NOW - timedelta(days=8))):
            session.add(_event("v2-console", kind, "old-problem", at,
                               {"problem_key": "old", "episode": "old", "title": "Old problem"}))
        for kind, age in (("sleeve_paused", 10), ("sleeve_resumed", 8)):
            session.add(_event("v2-controls", kind, "hold", NOW - timedelta(days=age),
                               {"sleeve": "hold", "reason": "drawdown"}))
        await session.commit()
    await _backups(readiness_db, count=14)
    items = _items(await readiness_response(state, now=NOW))
    for key in ("uptime", "daily_checks", "records_match", "backups", "problems", "safety"):
        item = items[key]
        assert item["state"] == "not_yet"
        assert item["detail"].endswith(f"The bot has {history_days} days of history.")
        assert "missing" not in item["detail"].lower()
        assert not re.search(r"\d{4}-\d{2}-\d{2}", item["detail"])
    assert items["backups"]["progress"] == {"have": history_days, "need": 14}
    assert items["daily_checks"]["progress"] == {"have": 3 if source == "checks" else 0, "need": 14}


async def test_two_day_bot_has_short_owner_friendly_readiness_details(readiness_db):
    now = datetime(2026, 11, 27, 12, tzinfo=UTC)
    state = await _state(readiness_db, now=now, days_live=2)
    async with readiness_db.session() as session:
        checks = [{"key": key, "ok": None if key in {"bot_up", "backup"} else True}
                  for key in CHECKS]
        session.add(_event("v2-operator", "daily_checks", "2026-11-25",
                           datetime(2026, 11, 26, 4, 30, tzinfo=UTC), checks))
        comparison = {"key": "records_match", "ok": None,
                      "detail": "Stock account: no comparison was saved; Crypto account: records match."}
        session.add(_event("v2-operator", "daily_checks", "2026-11-26",
                           datetime(2026, 11, 27, 4, 30, tzinfo=UTC), [comparison]))
        session.add(SleeveDaily(sleeve="hold", date="2026-11-25", value=617.76,
                                cash=617.76, benchmark_index=100))
        # A schedule marker alone does not prove a completed rebalance report.
        session.add(_event("v2-hold", "rebalance_complete", "202611",
                           datetime(2026, 11, 25, 16, tzinfo=UTC)))
        session.add(_event("v2-crypto", "daily_report", "2026-11-26",
                           datetime(2026, 11, 26, 0, 5, tzinfo=UTC),
                           {"date": "2026-11-26", "ran": True, "unfilled": []}))
        session.add(_event("v2-crypto", "reconciliation", "crypto",
                           datetime(2026, 11, 26, 0, 10, tzinfo=UTC),
                           {"account": "crypto", "ok": True}))
        await session.commit()
    await _backups(readiness_db, now=now, count=2)
    items = _items(await readiness_response(state, now=now))
    assert {key: item["detail"] for key, item in items.items()} == {
        "uptime": "No full day checked yet. The bot has 2 days of history.",
        "daily_checks": "All checks passed on 1 day so far (5 of 5 checks). The bot has 2 days of history.",
        "records_match": "2 of 2 due days passed so far. The bot has 2 days of history.",
        "backups": "Backups exist for 2 days so far. The bot has 2 days of history.",
        "problems": "No problem stayed open for more than a day. The bot has 2 days of history.",
        "hold_rebalances": "None completed yet. The next one is on 1 Dec.",
        "hold_record": "2 days live; return since launch: +2.96%; worst drop so far: 0.0%. A comparison with the halal list needs at least two daily closes.",
        "hunting_runs": "No analyst runs have been saved yet.",
        "hunting_record": "No ideas yet. Analyst cost so far: $0.00.",
        "crypto_checks": "1 nightly check on the Alpaca account so far, with records matching.",
        "crypto_orders": "No real orders yet. One buy and one sale, both recorded correctly, are needed.",
        "safety": "No strategy had a safety pause. The bot has 2 days of history.",
    }
    assert items["daily_checks"]["progress"] == {"have": 1, "need": 14}
    for item in items.values():
        assert len(item["detail"]) <= 220
        assert not re.search(r"\d{4}-\d{2}-\d{2}|\b(?:benchmark|sleeve|gate|thesis|ledger|broker)\b",
                             item["detail"], re.IGNORECASE)


@pytest.mark.parametrize("days_live", [1, 90])
async def test_every_gate_needs_saved_history(readiness_db, days_live):
    state = await _state(readiness_db, days_live=days_live)
    result = await readiness_response(state, now=NOW)
    items = _items(result)
    assert set(items) == KEYS
    assert {key: item["state"] for key, item in items.items()} == dict.fromkeys(KEYS, "not_yet")
    assert all(item["detail"] and item["source"] == "computed" for item in items.values())
    async with readiness_db.session() as session:
        assert not list(await session.scalars(select(ReadinessItem)))


async def test_every_gate_is_met_by_the_required_saved_facts(readiness_db):
    state = await _all_met(readiness_db)
    result = await readiness_response(state, now=NOW)
    items = _items(result)
    assert {key: item["state"] for key, item in items.items()} == dict.fromkeys(KEYS, "done")
    assert result["counts"] == {"done": 12, "not_yet": 0, "attention": 0}
    assert items["uptime"]["progress"] == {"have": 14, "need": 14}
    # Every day has a saved pass, including the days when the stock market was closed.
    assert items["records_match"]["progress"] == {"have": 14, "need": 14}
    assert items["records_match"]["detail"] == "14 of 14 due days passed so far."
    assert items["backups"]["progress"] == {"have": 14, "need": 14}
    assert items["hold_rebalances"]["progress"] == {"have": 2, "need": 2}
    assert items["daily_checks"]["progress"] == {"have": 14, "need": 14}
    assert items["hold_rebalances"]["detail"] == "2 completed, most recently 1 Dec. The next one is on 4 Jan 2027."
    assert items["crypto_checks"]["progress"] == {"have": 20, "need": 20}
    assert "S&P 500" in items["hunting_record"]["detail"]
    assert "good" not in items["hunting_record"]["detail"].lower()
    assert "bad" not in items["hunting_record"]["detail"].lower()
    assert all(len(item["detail"]) <= 220 for item in items.values())
    assert "return since launch: +10.00%" in items["hold_record"]["detail"]
    assert "worst drop so far: 5.0%" in items["hold_record"]["detail"]
    assert ("Over the saved daily closes (30 Nov to 30 Dec) Hold returned +6.45% and the halal list +5.00%."
            in items["hold_record"]["detail"])
    assert items["problems"]["detail"] == "No problem stayed open for more than a day in the last 14 days."
    assert items["safety"]["detail"] == "No strategy had a safety pause in the last 14 days."


@pytest.mark.parametrize("missing,passed,state_name", [(None, 9, "done"), (date(2026, 12, 30), 8, "not_yet")])
async def test_records_match_counts_unknown_days_only_when_stocks_traded(readiness_db, missing, passed, state_name):
    state = await _state(readiness_db, days_live=90, crypto_mode="paper")
    async with readiness_db.session() as session:
        for age in range(1, 15):
            day = NOW.astimezone(ZONE).date() - timedelta(days=age)
            trading = is_trading_day(datetime.combine(day, time(), ET))
            checks = [{"key": "records_match", "ok": True if trading and day != missing else None}]
            session.add(_event("v2-operator", "daily_checks", day.isoformat(), NOW, checks))
        await session.commit()
    item = _items(await readiness_response(state, now=NOW))["records_match"]
    assert item["state"] == state_name
    assert item["progress"] == {"have": passed, "need": 9}
    assert item["detail"] == (f"{passed} of 9 due days passed so far. The stock market was closed on the other 5 days."
                              + (" 1 day still needs a passing check." if missing else ""))


async def _store_comparisons(db, unknown_day, **fields):
    async with db.session() as session:
        for age in range(1, 15):
            day = NOW.astimezone(ZONE).date() - timedelta(days=age)
            check = {"key": "records_match", "ok": True}
            if day == unknown_day:
                check.update(ok=None, **fields)
            session.add(_event("v2-operator", "daily_checks", day.isoformat(), NOW, [check]))
        await session.commit()


async def test_records_match_keeps_legacy_trading_day_due_after_stocks_disabled(readiness_db):
    state = await _state(readiness_db, days_live=90, hunting=False, crypto_mode="paper")
    state.config.v2.hold.enabled = False
    await _store_comparisons(readiness_db, date(2026, 12, 30),
                             detail="Stock account: no comparison was saved; Crypto account: records match.")
    item = _items(await readiness_response(state, now=NOW))["records_match"]
    assert item["state"] == "not_yet"
    assert item["progress"] == {"have": 13, "need": 14}


@pytest.mark.parametrize("detail,passed,need,state_name", [
    ("Stock account: no comparison was saved; Crypto account: records match.", 14, 14, "done"),
    ("Stock account: no comparison was saved; Crypto account: no comparison was saved.", 13, 14, "not_yet"),
    ("Stock account: no comparison was saved.", 13, 13, "done"),
])
async def test_records_match_uses_legacy_saturday_detail(readiness_db, detail, passed, need, state_name):
    state = await _state(readiness_db, days_live=90, crypto_mode="paper")
    await _store_comparisons(readiness_db, date(2026, 12, 26), detail=detail)
    item = _items(await readiness_response(state, now=NOW))["records_match"]
    assert item["state"] == state_name
    assert item["progress"] == {"have": passed, "need": need}
    assert item["detail"] == (f"{passed} of {need} due days passed so far."
                              + (" The stock market was closed on the other 1 day." if need == 13 else "")
                              + (" 1 day still needs a passing check." if passed < need else ""))


@pytest.mark.parametrize("required,need,state_name", [([], 13, "done"), (["crypto"], 14, "not_yet")])
async def test_records_match_uses_stored_saturday_requirements(readiness_db, required, need, state_name):
    state = await _state(readiness_db, days_live=90, crypto_mode="paper")
    await _store_comparisons(readiness_db, date(2026, 12, 26), required=required)
    item = _items(await readiness_response(state, now=NOW))["records_match"]
    assert item["state"] == state_name
    assert item["progress"] == {"have": 13, "need": need}


@pytest.mark.parametrize("crypto_mode", ("alpaca_paper", "paper"))
async def test_records_match_counts_saturday_without_daily_check(readiness_db, crypto_mode):
    state = await _state(readiness_db, days_live=90, crypto_mode=crypto_mode)
    async with readiness_db.session() as session:
        for age in range(1, 15):
            day = NOW.astimezone(ZONE).date() - timedelta(days=age)
            if day == date(2026, 12, 26):
                continue
            trading = is_trading_day(datetime.combine(day, time(), ET))
            ok = True if trading or crypto_mode == "alpaca_paper" else None
            session.add(_event("v2-operator", "daily_checks", day.isoformat(), NOW,
                               [{"key": "records_match", "ok": ok}]))
        await session.commit()
    item = _items(await readiness_response(state, now=NOW))["records_match"]
    need = 14 if crypto_mode == "alpaca_paper" else 10
    assert item["state"] == "not_yet"
    assert item["progress"] == {"have": need - 1, "need": need}
    assert item["detail"].endswith(" 1 day still needs a passing check.")


@pytest.mark.parametrize("key,check", [("uptime", "bot_up"), ("daily_checks", "jobs_ran"),
                                        ("records_match", "records_match")])
async def test_failed_check_yesterday_needs_attention(readiness_db, key, check):
    state = await _state(readiness_db, days_live=90)
    await _checks(readiness_db, failures={1: {check}})
    item = _items(await readiness_response(state, now=NOW))[key]
    assert item["state"] == "attention"
    if key == "daily_checks":
        assert item["detail"] == "1 check failed in the last 7 days, most recently 30 Dec. 14 days with all checks passed are needed."
    else:
        assert item["progress"] == {"have": 13, "need": 14}


@pytest.mark.parametrize("age,expected", [(3, "attention"), (7, "not_yet"), (8, "not_yet")])
async def test_daily_check_failures_age_out_of_the_three_and_seven_day_rules(readiness_db, age, expected):
    state = await _state(readiness_db, days_live=90)
    await _checks(readiness_db, failures={age: {"jobs_ran"}}, nulls={"spend"})
    item = _items(await readiness_response(state, now=NOW))["daily_checks"]
    assert item["state"] == expected
    assert item["progress"] == {"have": 13, "need": 14}


async def test_missing_check_day_is_incomplete_not_a_failure(readiness_db):
    state = await _state(readiness_db, days_live=90)
    await _checks(readiness_db, count=13)
    items = _items(await readiness_response(state, now=NOW))
    for key in ("uptime", "daily_checks", "records_match", "problems"):
        assert items[key]["state"] == "not_yet"
    assert items["uptime"]["progress"] == {"have": 13, "need": 14}


async def test_window_uses_complete_owner_days_instead_of_utc_dates(readiness_db):
    now = datetime(2026, 12, 31, 22, tzinfo=UTC)  # Already January 1 for the owner.
    state = await _state(readiness_db, now=now, days_live=90)
    await _checks(readiness_db, now=now)
    async with readiness_db.session() as session:
        for day in (date(2027, 1, 1), date(2026, 12, 17)):
            session.add(_event("v2-operator", "daily_checks", day.isoformat(), now,
                               [{"key": "bot_up", "title": "Bot stopped", "ok": False, "detail": "Stopped"}]))
        await session.commit()
    items = _items(await readiness_response(state, now=now))
    assert items["uptime"]["state"] == "done"
    assert items["uptime"]["progress"] == {"have": 14, "need": 14}


@pytest.mark.parametrize("missing,covered", [("20261225", 13), ("20261217", 13), ("all", 0)])
async def test_missing_backup_inside_an_established_record_needs_attention(readiness_db, missing, covered):
    state = await _state(readiness_db, days_live=90)
    await _checks(readiness_db)
    await _backups(readiness_db)
    folder = readiness_db._db_path.parent / "backups"
    for path in folder.glob("*.db") if missing == "all" else (folder / f"mrmrktkt-{missing}.db",):
        path.unlink()
    item = _items(await readiness_response(state, now=NOW))["backups"]
    assert item["state"] == "attention"
    assert item["progress"] == {"have": covered, "need": 14}
    if missing != "all":
        assert _format_day(date.fromisoformat(missing), NOW.date()) in item["detail"]
    assert len(item["detail"]) <= 220


@pytest.mark.parametrize("hours,expected", [(24, "done"), (25, "attention")])
async def test_resolved_problem_still_counts_if_it_was_open_too_long_in_window(readiness_db, hours, expected):
    state = await _state(readiness_db, days_live=90)
    await _checks(readiness_db)
    opened = NOW - timedelta(days=5)
    async with readiness_db.session() as session:
        for kind, at in (("problem_opened", opened), ("problem_fixed", opened + timedelta(hours=hours))):
            session.add(_event("v2-console", kind, "internet:old-episode", at,
                               {"problem_key": "problem:internet", "episode": "old-episode",
                                "title": "The internet connection stopped " * 40, "strategy": "system"}))
        await session.commit()
    item = _items(await readiness_response(state, now=NOW))["problems"]
    assert item["state"] == expected
    assert len(item["detail"]) <= 220


@pytest.mark.parametrize("failure", ["aborted_reason", "unfilled"])
async def test_rebalance_failure_is_not_erased_by_successful_retries(readiness_db, failure):
    state = await _state(readiness_db, days_live=90)
    await _hold(readiness_db)
    report = {"aborted_reason": "Prices unavailable" if failure == "aborted_reason" else None,
              "unfilled": [{"symbol": "MSFT", "quantity": 1}] if failure == "unfilled" else [], "fills": []}
    async with readiness_db.session() as session:
        session.add(_event("v2-hold", "rebalance_snapshot", "20261201-retry", NOW - timedelta(days=30),
                           {"date": "2026-12-01", "run_id": "20261201-retry", "report": report}))
        await session.commit()
    assert _items(await readiness_response(state, now=NOW))["hold_rebalances"]["state"] == "attention"


async def test_two_rebalance_attempts_in_one_month_are_one_completed_month(readiness_db):
    state = await _state(readiness_db, days_live=90)
    await _hold(readiness_db, months=("2026-12-01", "2026-12-02"))
    item = _items(await readiness_response(state, now=NOW))["hold_rebalances"]
    assert item["state"] == "not_yet"
    assert item["progress"] == {"have": 1, "need": 2}


@pytest.mark.parametrize("days,missing,expected", [(14, 0, "not_yet"), (15, 4, "done"),
                                                    (15, 5, "not_yet")])
async def test_hunting_requires_distinct_trading_days_and_ninety_percent_of_slots(readiness_db, days, missing, expected):
    state = await _state(readiness_db, days_live=90)
    await _hunting(readiness_db, days=days, missing=missing, duplicates=10, ideas=0)
    assert _items(await readiness_response(state, now=NOW))["hunting_runs"]["state"] == expected


async def test_custom_benchmark_scores_are_not_claimed_as_sp500_results(readiness_db):
    state = await _state(readiness_db, days_live=90)
    await _hunting(readiness_db, benchmark="HLAL")
    item = _items(await readiness_response(state, now=NOW))["hunting_record"]
    assert item["state"] == "done"  # Ten closed ideas establish quantity, not investment merit.
    assert "unavailable" in item["detail"].lower() or "unknown" in item["detail"].lower()


@pytest.mark.parametrize("key", ["hold_record", "hunting_record", "crypto_checks"])
async def test_nonzero_record_just_below_the_required_minimum_is_not_yet(readiness_db, key):
    state = await _state(readiness_db, days_live=90)
    if key == "hold_record":
        first, last = NOW.date() - timedelta(days=30), NOW.date() - timedelta(days=1)
        async with readiness_db.session() as session:
            account = await session.get(Sleeve, "hold")
            account.started_at = datetime.combine(first, time(12), UTC)
            for day, value, benchmark in ((first, 600, 100), (last, 601, 101)):
                session.add(SleeveDaily(sleeve="hold", date=day.isoformat(), value=value,
                                        cash=value, benchmark_index=benchmark))
            await session.commit()
    elif key == "hunting_record":
        await _hunting(readiness_db, ideas=9)
    else:
        await _crypto(readiness_db, state.sleeve_ledger, count=19)
    assert _items(await readiness_response(state, now=NOW))[key]["state"] == "not_yet"


@pytest.mark.parametrize("mode,comparisons,ran", [("paper", False, True),
                                                  ("alpaca_paper", False, True),
                                                  ("alpaca_paper", True, False)])
async def test_crypto_evidence_does_not_count_simulated_or_unrun_reports(readiness_db, mode, comparisons, ran):
    state = await _state(readiness_db, days_live=90, crypto_mode=mode)
    await _crypto(readiness_db, state.sleeve_ledger, real=False, comparisons=comparisons, ran=ran)
    items = _items(await readiness_response(state, now=NOW))
    assert items["crypto_checks"]["state"] == "not_yet"
    assert items["crypto_orders"]["state"] == "not_yet"


async def test_crypto_nightly_account_mismatch_needs_attention(readiness_db):
    state = await _state(readiness_db, days_live=90)
    await _crypto(readiness_db, state.sleeve_ledger)
    async with readiness_db.session() as session:
        session.add(_event("v2-crypto", "reconciliation", "crypto",
                           datetime.combine(NOW.date() - timedelta(days=1), time(0, 11), UTC),
                           {"account": "crypto", "ok": False, "detail": "The records and account differ."}))
        await session.commit()
    item = _items(await readiness_response(state, now=NOW))["crypto_checks"]
    assert item["state"] == "attention"
    assert item["progress"] == {"have": 19, "need": 20}


@pytest.mark.parametrize("defect", ["missing_sell", "unbooked", "no_later_comparison"])
async def test_real_crypto_orders_need_both_sides_booked_and_a_later_comparison(readiness_db, defect):
    state = await _state(readiness_db, days_live=90)
    await _crypto(readiness_db, state.sleeve_ledger, sell=defect != "missing_sell")
    async with readiness_db.session() as session:
        if defect == "unbooked":
            await session.execute(delete(SleeveTransaction).where(SleeveTransaction.side == "sell"))
        elif defect == "no_later_comparison":
            await session.execute(delete(EventRecord).where(EventRecord.event_type == "reconciliation"))
            session.add(_event("v2-crypto", "reconciliation", "crypto", NOW - timedelta(days=30),
                               {"account": "crypto", "ok": True}))
        await session.commit()
    assert _items(await readiness_response(state, now=NOW))["crypto_orders"]["state"] != "done"


@pytest.mark.parametrize("reason,resumed,expected", [("drawdown", False, "attention"),
                                                    ("underperformance", True, "attention"),
                                                    ("manual", False, "done")])
async def test_safety_pause_history_is_distinct_from_manual_controls(readiness_db, reason, resumed, expected):
    state = await _state(readiness_db, days_live=90)
    await _checks(readiness_db)
    async with readiness_db.session() as session:
        account = await session.get(Sleeve, "hold")
        if not resumed:
            account.state, account.state_reason = "paused", reason
        session.add(_event("v2-controls", "sleeve_paused", "hold", NOW - timedelta(days=2),
                           {"sleeve": "hold", "reason": reason}))
        if resumed:
            session.add(_event("v2-controls", "sleeve_resumed", "hold", NOW - timedelta(days=1),
                               {"sleeve": "hold", "reason": "manual"}))
        await session.commit()
    assert _items(await readiness_response(state, now=NOW))["safety"]["state"] == expected


async def test_manual_items_are_cleaned_updated_ordered_removed_and_cannot_shadow_computed_keys(readiness_db):
    row = await store.set_item(readiness_db, key=" owner\u200b-check ", group="owner",
                               title="  A\n B\u0000 " + "T" * 110, state="not_yet",
                               detail="D" * 650, sort=20, now=NOW)
    assert row["key"] == "owner-check" and " ".join(row["title"].split()).startswith("A B ")
    assert not any(char in row["title"] for char in ("\n", "\u0000", "\u200b"))
    assert len(row["title"]) == 100 and len(row["detail"]) == 600
    assert row["source"] == "manual" and row["progress"] is None
    await store.set_item(readiness_db, key="second", group="owner", title="First", state="done", sort=-1)
    updated = await store.set_item(readiness_db, key="owner-check", group="evidence", title="Updated",
                                  state="attention", detail="Saved evidence", now=NOW + timedelta(hours=1))
    assert updated["updated_at"] != row["updated_at"]
    assert [item["key"] for item in await store.list_items(readiness_db)] == ["owner-check", "second"]
    for key in KEYS:
        with pytest.raises(ValueError):
            await store.set_item(readiness_db, key=key, group="owner", title="Not a replacement", state="done")
    assert await store.remove_item(readiness_db, "owner-check") is True
    assert await store.remove_item(readiness_db, "owner-check") is False
    assert [item["key"] for item in await store.list_items(readiness_db)] == ["second"]


async def test_readiness_commands_round_trip_a_real_database(tmp_path):
    async def command(*args):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "mrmrktkt.ops", "--data", str(tmp_path), "readiness", *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await process.communicate()
        assert process.returncode == 0, stderr.decode()
        return stdout.decode()

    await command("set", "--key", "cash-plan", "--group", "owner", "--title", "Set a limit",
                  "--state", "not_yet", "--detail", "Write it down", "--sort", "2")
    assert "cash-plan [owner; not_yet] Set a limit" in await command("list")
    await command("remove", "--key", "cash-plan")
    assert "No manual readiness items" in await command("list")


async def seed_readiness_example(db):
    """Seed the real endpoint example used in the final task report."""
    state = await _state(db, now=datetime.now(UTC), hunting=False)
    await store.set_item(db, key="owner-limit", group="owner", title="Write down the money limit",
                         state="done", detail="The paper account limit is recorded.", sort=10)
    await store.set_item(db, key="review-method", group="evidence", title="Review the method",
                         state="attention", detail="One review is still open.", sort=10)
    return state


def _app(state):
    app = create_app(EventBus(), state.db, config=state.config, data_dir=state.data_dir)
    app.state.sleeve_ledger = state.sleeve_ledger
    return app


def _assert_no_score(value):
    if isinstance(value, dict):
        assert not set(value).intersection({"score", "overall_score", "percent", "percentage", "percent_ready"})
        for item in value.values():
            _assert_no_score(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_score(item)


async def test_api_merges_manual_items_with_empty_hunting_off_history(readiness_db):
    state = await _state(readiness_db, now=datetime.now(UTC), hunting=False)
    app = _app(state)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
                                 base_url="http://localhost") as client:
        empty = (await client.get("/api/v2/readiness")).json()
        assert empty["counts"] == {"done": 0, "not_yet": 12, "attention": 0}
        await store.set_item(readiness_db, key="machine-review", group="machine", title="Review the machine",
                             state="done", sort=15)
        await store.set_item(readiness_db, key="owner-limit", group="owner", title="Set a limit", state="not_yet")
        response = await client.get("/api/v2/readiness")
    assert response.status_code == 200
    result = response.json()
    assert [group["key"] for group in result["groups"]] == ["machine", "strategies", "evidence", "owner"]
    assert [group["title"] for group in result["groups"]] == [
        "The bot as a machine", "The paper record", "The evidence", "Your part"]
    assert [item["key"] for item in result["groups"][0]["items"]][:3] == ["uptime", "machine-review", "daily_checks"]
    assert result["counts"] == {"done": 1, "not_yet": 13, "attention": 0}
    assert result["window_days"] == 14 and result["disclaimer"] == DISCLAIMER
    assert _items(result)["hunting_runs"]["state"] == "not_yet"
    _assert_no_score(result)


async def test_real_api_example_has_manual_and_computed_facts(readiness_db):
    state = await seed_readiness_example(readiness_db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(state), client=("127.0.0.1", 1234)),
                                 base_url="http://localhost") as client:
        response = await client.get("/api/v2/readiness")
    assert response.status_code == 200
    assert response.json()["counts"] == {"done": 1, "not_yet": 12, "attention": 1}
    assert _items(response.json())["owner-limit"]["source"] == "manual"
    _assert_no_score(response.json())


async def test_readiness_never_asks_live_providers_for_first_day_prices(readiness_db):
    state = await _state(readiness_db)

    class ForbiddenProvider:
        async def last_prices(self, *args, **kwargs):
            pytest.fail("Readiness must use saved data, not a price provider")

    state.sleeve_monitor = SimpleNamespace(bars=ForbiddenProvider(), crypto_market=ForbiddenProvider())
    async with readiness_db.session() as session:
        session.add(SleevePosition(sleeve="hold", symbol="MSFT", quantity=1, avg_cost=10))
        await session.commit()
    assert _items(await readiness_response(state, now=NOW))["hold_record"]["state"] == "not_yet"


async def test_mirror_serves_readiness_from_its_saved_snapshot(tmp_path, monkeypatch):
    monkeypatch.delenv("MRMRKTKT_ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("MRMRKTKT_ALPACA_API_SECRET", raising=False)
    path = tmp_path / "snapshots" / "mrmrktkt-20261231T120000Z.db"
    db = Database(path)
    await db.initialize()
    try:
        await seed_readiness_example(db)
    finally:
        await db.close()
    (tmp_path / "config.yaml").write_text("v2:\n  enabled: true\n  crypto_swing:\n    enabled: false\n")
    (tmp_path / "current.json").write_text(json.dumps({"db": path.name, "taken_at": NOW.isoformat()}))
    app = create_mirror_app(tmp_path, None)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://localhost",
    ) as client:
        response = await client.get("/api/v2/readiness")
    assert response.status_code == 200
    assert response.headers["x-mrmrktkt-source"] == "copy"
    assert response.json()["as_of"] == NOW.isoformat()
    assert _items(response.json())["owner-limit"]["state"] == "done"
    _assert_no_score(response.json())
