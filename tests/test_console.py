"""Owner console behavior against real SQLite, including the operator process."""
import asyncio
import json
import os
import sqlite3
import sys
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from mrmrktkt.core.config import AppConfig
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.dashboard import console
from mrmrktkt.dashboard.app import create_app
from mrmrktkt.dashboard.mirror import create_mirror_app
from mrmrktkt.dashboard.notifications import NotificationCentre
from mrmrktkt.dashboard.telegram_commands import V2Commands
from mrmrktkt.dashboard.today import today_response
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.storage.backup import backup_status, run_backup
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import (
    EventRecord,
    NotificationProblem,
    Sleeve,
    SleeveDaily,
    SleevePosition,
    SleeveTransaction,
)
from scripts.mirror_sync import keep_daily_snapshot, publish_snapshot


@pytest.fixture
async def console_db(tmp_path):
    db = Database(tmp_path / "mrmrktkt.db")
    await db.initialize()
    yield db
    await db.close()


async def _state(db):
    config = AppConfig()
    config.v2.enabled = True
    config.v2.hunt.enabled = False
    config.v2.crypto_swing.enabled = True
    ledger = SleeveLedger(db)
    await ledger.initialise({"hold": 600, "hunt": 250, "crypto": 150})
    async with db.session() as session:
        for row in await session.scalars(select(Sleeve)):
            row.started_at = datetime(2026, 11, 1, tzinfo=UTC)
        await session.commit()
    return SimpleNamespace(db=db, config=config, sleeve_ledger=ledger)


async def _client(state):
    app = create_app(EventBus(), state.db, config=state.config)
    app.state.sleeve_ledger = state.sleeve_ledger
    app.state.sleeve_monitor = getattr(state, "sleeve_monitor", None)
    return AsyncClient(transport=ASGITransport(app, client=("127.0.0.1", 1234)),
                       base_url="http://localhost")


async def _stop(centre):
    tasks = [task for task in (centre._worker_task, centre._clock_task, centre._delivery_task)
             if task is not None]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_requests_upsert_complete_cancel_and_automatic_recovery(console_db):
    now = datetime(2026, 11, 26, 10, tzinfo=UTC)
    first = await console.add_request(console_db, key="account", title="Add keys\x00",
                                      detail="First\u202e detail", steps=["Log in\tthere"], now=now)
    updated = await console.add_request(console_db, key="account", title="Use the right keys",
                                        detail="Updated", urgency="urgent", now=now + timedelta(minutes=1))
    assert updated["id"] == first["id"]
    assert updated["created_at"] == first["created_at"]
    assert first["title"] == "Add keys" and first["detail"] == "First detail"
    assert first["steps"] == ["Log in there"]
    assert len(await console.list_requests(console_db)) == 1
    done = await console.finish_request(console_db, first["id"], via="dashboard", now=now)
    assert done["status"] == "done" and done["done_via"] == "dashboard" and done["key"] is None
    assert await console.finish_request(console_db, first["id"], via="telegram") == done
    replacement = await console.add_request(console_db, key="account", title="New episode", detail="")
    assert replacement["id"] != first["id"]
    cancelled = await console.finish_request(console_db, replacement["id"], status="cancelled")
    assert cancelled["status"] == "cancelled" and cancelled["done_at"]
    automatic = await console.sync_request(console_db, "bot:credentials", True,
                                           title="Add access", detail="AI needs access", now=now)
    closed = await console.sync_request(console_db, "bot:credentials", False,
                                        title="Add access", detail="AI needs access", now=now)
    assert closed["id"] == automatic["id"] and closed["done_via"] == "auto"
    assert await console.list_requests(console_db) == []
    assert len(await console.list_requests(console_db, "all")) == 3


async def test_requests_telegram_quiet_hours_urgent_inbox_done_and_summary(console_db):
    state = await _state(console_db)
    state.config.v2.crypto_swing.enabled = False
    clock = SimpleNamespace(now=datetime(2026, 11, 26, 23, tzinfo=UTC))  # 02:00 owner time
    delivered = []

    async def sender(message, silent=False):
        delivered.append((message, silent))
        return True

    await run_backup(console_db, now=clock.now)
    centre = NotificationCentre(console_db, sender, config=state.config.telegram,
                                clock=lambda: clock.now, bootstrap=state)
    state.notifications = centre
    await centre.start(run_clock=False)
    try:
        normal = await console.add_request(console_db, title="Check the account", detail="Sign in once.",
                                           steps=["Open Alpaca", "Confirm access"], now=clock.now)
        urgent = await console.add_request(console_db, title="Restore access", detail="Access stopped.",
                                           urgency="urgent", now=clock.now)
        await centre.tick()
        await centre.flush()
        pushed = [(message, silent) for message, silent in delivered if message.startswith("Needs you: ")]
        assert len(pushed) == 1 and pushed[0][0].startswith("Needs you: Restore access")
        assert pushed[0][1] is False
        assert (await console.get_request(console_db, normal["id"]))["announced_at"] is None
        commands = V2Commands(state, None)
        inbox = (await commands.execute("inbox", [])).html
        assert f"/done_{normal['id']}" in inbox and f"/done_{urgent['id']}" in inbox
        clock.now = datetime(2026, 11, 27, 5, tzinfo=UTC)
        await centre.tick()
        await centre.flush()
        await centre.tick()
        await centre.flush()
        pushed = [(message, silent) for message, silent in delivered if message.startswith("Needs you: ")]
        assert len(pushed) == 2 and pushed[1][1] is True
        assert "1. Open Alpaca\n2. Confirm access" in pushed[1][0]
        assert any("2 things need you: /inbox" in message for message, _ in delivered)
        assert (await console.get_request(console_db, normal["id"]))["announced_at"] is not None
        reply = (await commands.execute(f"done_{normal['id']}", [])).html
        assert "done" in reply.lower()
        assert (await console.get_request(console_db, normal["id"]))["done_via"] == "telegram"
        assert "already" in (await commands.execute(f"done_{normal['id']}", [])).html.lower()
        assert "wasn't found" in (await commands.execute("done_99999", [])).html.lower()
        await commands.execute(f"done_{urgent['id']}", [])
        assert (await commands.execute("inbox", [])).html == "Nothing needs you."
        delivered.clear()
        clock.now += timedelta(days=1)
        await centre.tick()
        await centre.flush()
        assert any("Total" in message for message, _ in delivered)
        assert not any("things need you: /inbox" in message for message, _ in delivered)
    finally:
        await _stop(centre)


async def seed_today_example(db):
    """The deterministic, real-SQLite example used in the final API contract."""
    state = await _state(db)
    now = datetime(2026, 11, 26, 18, tzinfo=UTC)

    def event(source, kind, hour, payload, headline=""):
        return EventRecord(source=source, event_type=kind, headline=headline,
                           content_snippet=json.dumps(payload), acted_on=True,
                           created_at=now.replace(hour=hour))

    fills = []
    async with db.session() as session:
        hold = await session.get(Sleeve, "hold")
        hold.cash = 550
        for symbol, quantity, seq in (("AAA", 1, 0), ("AAA", 2, 0), ("BBB", 2, 1)):
            coid = f"v2-hold-20261102-{seq}-{symbol}"
            session.add(SleeveTransaction(sleeve="hold", symbol=symbol, side="buy", quantity=quantity,
                                         price=10, fees=0, filled_qty_total=quantity,
                                         client_order_id=coid, at=now.replace(hour=8)))
            fills.append({"symbol": symbol, "side": "buy", "client_order_id": coid})
        session.add_all([SleevePosition(sleeve="hold", symbol="AAA", quantity=3, avg_cost=10),
                         SleevePosition(sleeve="hold", symbol="BBB", quantity=2, avg_cost=10)])
        session.add_all([
            SleeveDaily(sleeve="hold", date="2026-11-25", value=600, cash=550, benchmark_index=100),
            SleeveDaily(sleeve="hold", date="2026-11-26", value=615, cash=550, benchmark_index=101),
            event("v2-hold", "rebalance_snapshot", 9,
                  {"date": "2026-11-26", "run_id": "20261102", "report": {"fills": fills, "unfilled": []}}),
            event("v2-crypto", "daily_report", 10,
                  {"date": "2026-11-26", "ran": True, "buys": [], "sells": [], "aborted_reason": None},
                  "2026-11-26"),
            event("v2-controls", "global_paused", 13, {"reason": "manual"}),
            event("v2-controls", "global_resumed", 14, {"reason": "manual"}),
            NotificationProblem(key="problem:hold:prices", payload={
                "key": "problem:hold:prices", "episode": "one", "domain": "hold", "cause": "prices",
                "first_seen": now.replace(hour=11).isoformat(), "resolved_at": now.replace(hour=12).isoformat(),
                "level": "warning", "open": False,
            }),
        ])
        await session.commit()
    await console.add_decision(db, area="hold", title="Keep the schedule", what="The next check stays scheduled.",
                               why="Prices are loading again.", now=now.replace(hour=15))
    await console.add_request(db, title="Confirm account access", detail="Open Alpaca once.",
                              now=now.replace(hour=16))
    await console.set_note(db, "2026-11-26", "The price interruption is fixed.", now=now.replace(hour=17))
    return state, await today_response(state, date(2026, 11, 26), now=now)


async def test_today_groups_runs_orders_counts_and_timeline(console_db):
    state, result = await seed_today_example(console_db)
    assert result["date"] == "2026-11-26" and result["is_today"] is True
    assert result["timezone"] == "Asia/Riyadh"
    summary = result["summary"]
    assert (summary["value_start"], summary["value_end"], summary["change"]) == (1000, 1015, 15)
    assert summary["change_pct"] == pytest.approx(1.5)
    assert {key: summary[key] for key in (
        "orders", "jobs_ran", "jobs_failed", "problems_opened", "problems_fixed", "requests_open",
    )} == {"orders": 2, "jobs_ran": 2, "jobs_failed": 0, "problems_opened": 1,
           "problems_fixed": 1, "requests_open": 1}
    assert [item["kind"] for item in result["items"]] == [
        "request", "decision", "resume", "pause", "fixed", "problem", "job", "trade",
    ]
    assert result["items"][-1]["title"] == "Hold bought 2 stocks"
    assert result["items"][-2]["title"] == "Crypto finished its nightly check, bought nothing"
    assert [item["at"] for item in result["items"]] == sorted(
        (item["at"] for item in result["items"]), reverse=True)
    assert result["operator_note"]["text"] == "The price interruption is fixed."
    assert {item["job"] for item in result["next"]} == {
        "hold_rebalance", "halal_check", "crypto_check", "daily_summary",
    }
    async with await _client(state) as client:
        response = await client.get("/api/v2/today?date=2026-11-26")
        assert response.status_code == 200
        assert response.json()["items"] == result["items"]
        overview = await client.get("/api/v2/overview")
        assert overview.status_code == 200
        assert summary["value_end"] == overview.json()["total"]["value"]

    # A report for AAA today cannot hide older legacy fills for the same stock.
    # Those incremental legacy fills still represent one order, not two.
    previous = datetime(2026, 11, 25, 10, tzinfo=UTC)
    async with console_db.session() as session:
        for quantity in (1, 2):
            session.add(SleeveTransaction(sleeve="hold", symbol="AAA", side="buy", quantity=quantity,
                                         price=10, fees=0, filled_qty_total=quantity, at=previous))
        await session.commit()
    older = await today_response(state, date(2026, 11, 25), now=datetime(2026, 11, 26, 18, tzinfo=UTC))
    assert [item["title"] for item in older["items"] if item["kind"] == "trade"] == ["Hold bought 1 stock"]
    assert older["summary"]["orders"] == 1
    async with console_db.session() as session:
        session.add(EventRecord(source="v2-hold", event_type="rebalance_snapshot", headline="20261125",
                                created_at=previous, content_snippet=json.dumps({
                                    "date": "2026-11-25", "run_id": "20261125",
                                    "report": {"fills": [{"symbol": "AAA", "side": "buy"}]}})))
        session.add(EventRecord(source="v2-crypto", event_type="daily_report", headline="2026-11-26",
                                created_at=datetime(2026, 11, 26, 9, 30, tzinfo=UTC),
                                content_snippet=json.dumps({"date": "2026-11-26", "ran": False,
                                    "buys": [], "sells": [], "aborted_reason": "recorded failure",
                                    "cause_code": "prices"})))
        await session.commit()
    older = await today_response(state, date(2026, 11, 25), now=datetime(2026, 11, 26, 18, tzinfo=UTC))
    assert older["summary"]["orders"] == 1
    retried = await today_response(state, date(2026, 11, 26), now=datetime(2026, 11, 26, 18, tzinfo=UTC))
    assert len([item for item in retried["items"] if item["strategy"] == "crypto"]) == 2
    assert retried["summary"]["jobs_ran"] == 3 and retried["summary"]["jobs_failed"] == 1
    # A later recovery receipt cannot erase a fill on the owner's previous day.
    async with console_db.session() as session:
        session.add(SleeveTransaction(sleeve="hold", symbol="AAA", side="buy", quantity=1,
                                     price=10, fees=0, filled_qty_total=1,
                                     client_order_id="v2-hold-20261102-0-AAA",
                                     at=datetime(2026, 11, 24, 12, tzinfo=UTC)))
        await session.commit()
    earlier = await today_response(state, date(2026, 11, 24), now=datetime(2026, 11, 26, 18, tzinfo=UTC))
    assert earlier["summary"]["orders"] == 1
    assert [item["title"] for item in earlier["items"] if item["kind"] == "trade"] == ["Hold bought 1 stock"]


async def test_today_empty_unknown_day_and_owner_timezone_boundary(console_db):
    state = await _state(console_db)
    empty = await today_response(state, date(2026, 10, 20), now=datetime(2026, 11, 26, tzinfo=UTC))
    assert empty["items"] == [] and empty["operator_note"] is None
    assert empty["summary"]["value_start"] is None and empty["summary"]["value_end"] is None
    assert empty["summary"]["change"] is None and empty["summary"]["change_pct"] is None
    await console.add_request(console_db, title="Yesterday", detail="", now=datetime(2026, 11, 25, 20, 59, tzinfo=UTC))
    await console.add_request(console_db, title="Today", detail="", now=datetime(2026, 11, 25, 21, tzinfo=UTC))
    result = await today_response(state, date(2026, 11, 26), now=datetime(2026, 11, 26, 12, tzinfo=UTC))
    assert [item["title"] for item in result["items"]] == ["Needs you: Today"]


@pytest.mark.parametrize(("seconds", "duration"), [
    (1, "under a minute"), (59, "under a minute"), (60, "1 minute"),
    (299, "4 minutes"), (300, None), (360, None),
])
async def test_today_merges_short_restarts_with_interleaved_events(console_db, seconds, duration):
    state = await _state(console_db)
    stopped = datetime(2026, 11, 26, 10, tzinfo=UTC)
    started = stopped + timedelta(seconds=seconds)
    async with console_db.session() as session:
        for kind, at, title in (("bot_stopped", stopped, "The bot stopped"),
                                ("problem_opened", stopped + timedelta(microseconds=1), "Problem: prices are missing"),
                                ("bot_started", started, "The bot started")):
            session.add(EventRecord(source="v2-console", event_type=kind,
                headline=kind, created_at=at, content_snippet=json.dumps({"title": title})))
        await session.commit()
    result = await today_response(state, date(2026, 11, 26), now=started)
    lifecycle = [item for item in result["items"] if item["kind"] in {"restart", "start", "stop"}]
    assert len([item for item in result["items"] if item["kind"] == "problem"]) == 1
    if duration:
        assert lifecycle == [{"at": started.isoformat(), "kind": "restart", "strategy": None,
            "title": f"The bot restarted (was off for {duration})", "detail": "", "severity": "info"}]
    else:
        assert [item["title"] for item in lifecycle] == ["The bot started", "The bot stopped"]


@pytest.mark.parametrize("records", ["problem", "both_events", "fixed_event", "no_title"])
async def test_today_resolved_problem_reuses_own_title_for_legacy_records(console_db, records):
    state = await _state(console_db)
    opened = datetime(2026, 11, 26, 10, tzinfo=UTC)
    fixed = opened + timedelta(minutes=1)
    problem = {"key": "problem:crypto:run", "episode": 1, "domain": "crypto", "cause": "no_report",
               "first_seen": opened.isoformat(), "resolved_at": fixed.isoformat()}
    async with console_db.session() as session:
        if records != "no_title":
            session.add(NotificationProblem(key=problem["key"], payload=problem))
        if records != "problem":
            for kind, at, title in (("problem_opened", opened, "Problem: there is no saved report"),
                                    ("problem_fixed", fixed, "Problem fixed: an earlier problem is resolved")):
                if kind == "problem_opened" and records != "both_events":
                    continue
                session.add(EventRecord(source="v2-console", event_type=kind,
                    headline=kind, created_at=at, content_snippet=json.dumps({
                        "title": None if records == "no_title" else title,
                        "problem_key": problem["key"], "episode": 1, "strategy": "crypto"})))
        await session.commit()
    result = await today_response(state, date(2026, 11, 26), now=fixed)
    assert [item["title"] for item in result["items"] if item["kind"] == "fixed"] == [
        "Problem fixed: " + ("an earlier problem is resolved" if records == "no_title" else "there is no saved report")]
    assert result["summary"]["problems_opened"] == (0 if records == "no_title" else 1)
    assert result["summary"]["problems_fixed"] == 1


async def test_today_labels_legacy_hunt_close_problem_and_recovery_as_hunting(console_db):
    state = await _state(console_db)
    opened = datetime(2026, 11, 30, 21, 12, tzinfo=UTC)
    fixed = opened + timedelta(minutes=20)
    async with console_db.session() as session:
        session.add(NotificationProblem(key="close:hunt", payload={
            "key": "close:hunt", "episode": "one", "domain": "hold", "cause": "close",
            "first_seen": opened.isoformat(), "resolved_at": fixed.isoformat(),
        }))
        # The opening is in the console log. Recovery comes from the saved problem.
        session.add(EventRecord(source="v2-console", event_type="problem_opened", created_at=opened,
            headline="close:hunt:one:problem", content_snippet=json.dumps({
                "problem_key": "close:hunt", "episode": "one", "strategy": "hold",
                "title": "Problem: the daily value wasn't saved",
            })))
        await session.commit()
    result = await today_response(state, date(2026, 12, 1), now=fixed)
    assert [(item["kind"], item["strategy"]) for item in result["items"]] == [
        ("fixed", "hunting"), ("problem", "hunting"),
    ]


async def test_today_saved_closes_launch_carried_days_and_strategy_boundaries(console_db):
    state = await _state(console_db)
    launched = datetime(2026, 11, 25, 15, tzinfo=UTC)
    async with console_db.session() as session:
        for account in await session.scalars(select(Sleeve)):
            account.started_at = launched
        hold = await session.get(Sleeve, "hold")
        hold.cash = 500
        crypto = await session.get(Sleeve, "crypto")
        crypto.cash, crypto.state = 100, "paused"
        session.add_all([
            SleevePosition(sleeve="hold", symbol="AAA", quantity=1, avg_cost=100),
            SleevePosition(sleeve="crypto", symbol="BTC/USDT", quantity=1, avg_cost=50),
            SleeveDaily(sleeve="hold", date="2026-11-25", value=620, cash=500, benchmark_index=100),
            SleeveDaily(sleeve="hold", date="2026-11-27", value=630, cash=500, benchmark_index=101),
            # The stock close is written at midnight Riyadh on the next calendar day.
            EventRecord(source="v2-monitor", event_type="daily_prices", headline="hold:2026-11-25",
                        created_at=datetime(2026, 11, 25, 21, tzinfo=UTC),
                        content_snippet=json.dumps({"AAA": 120})),
        ])
        # A launch-day crypto reading can already include fees; launch starts at its budget.
        for day, value in (("2026-11-25", 149), ("2026-11-26", 155), ("2026-11-27", 158),
                           ("2026-11-28", 160), ("2026-11-29", 161), ("2026-11-30", 162),
                           ("2026-12-01", 164)):
            session.add(SleeveDaily(sleeve="crypto", date=day, value=value, cash=100, benchmark_index=100))
        await session.commit()

    now = datetime(2026, 12, 1, 18, tzinfo=UTC)
    launch = await today_response(state, date(2026, 11, 25), now=now)
    assert (launch["summary"]["value_start"], launch["summary"]["value_end"]) == (1000, 1025)
    assert launch["summary"]["start_is_launch"] is True
    assert launch["summary"]["end_is_carried"] is False
    assert launch["summary"]["change"] == 25
    assert launch["summary"]["change_pct"] == pytest.approx(2.5)
    starts = [item for item in launch["items"] if item["kind"] == "start"]
    assert len(starts) == 1 and "$1,000" in starts[0]["title"]
    assert "three strategies" in starts[0]["title"]
    assert starts[0]["at"] == launched.isoformat()
    strategies = {item["strategy"]: item for item in launch["summary"]["strategies"]}
    assert set(strategies) == {"hold", "hunting", "crypto"}
    assert {name: item["state"] for name, item in strategies.items()} == {
        "hold": "active", "hunting": "off", "crypto": "paused",
    }
    assert (strategies["hold"]["value_start"], strategies["hold"]["value_end"]) == (600, 620)
    assert (strategies["hunting"]["value_start"], strategies["hunting"]["value_end"]) == (250, 250)
    assert (strategies["crypto"]["value_start"], strategies["crypto"]["value_end"]) == (150, 155)
    assert strategies["crypto"]["change"] == 5
    assert strategies["crypto"]["change_pct"] == pytest.approx(100 / 30)

    # Thanksgiving carries the last stock close, while crypto advances every UTC day.
    carried = await today_response(state, date(2026, 11, 26), now=now)
    assert (carried["summary"]["value_start"], carried["summary"]["value_end"]) == (1025, 1028)
    assert carried["summary"]["end_is_carried"] is True
    assert not any(item["kind"] == "start" for item in carried["items"])
    later = await today_response(state, date(2026, 11, 27), now=now)
    assert (later["summary"]["value_start"], later["summary"]["value_end"]) == (1028, 1040)
    assert later["summary"]["change"] == 12
    assert later["summary"]["end_is_carried"] is False
    assert not later["summary"].get("start_is_launch", False)
    strategies = {item["strategy"]: item for item in later["summary"]["strategies"]}
    assert (strategies["hold"]["value_start"], strategies["hold"]["value_end"]) == (620, 630)
    assert (strategies["crypto"]["value_start"], strategies["crypto"]["value_end"]) == (158, 160)
    missing = await today_response(state, date(2026, 11, 30), now=now)
    assert missing["summary"]["value_start"] == 1042
    assert missing["summary"]["value_end"] is None
    assert missing["summary"]["change"] is None and missing["summary"]["change_pct"] is None
    assert missing["summary"]["value_note"] == "no_close_yet"

    # Repeated launch receipts must not duplicate the account-derived start item.
    async with console_db.session() as session:
        for kind in ("launch", "launched"):
            session.add(EventRecord(source="v2-hold", event_type=kind, created_at=launched,
                                    content_snippet=json.dumps({"budgets": {"hold": 600, "hunt": 250, "crypto": 150}})))
        await session.commit()
    repeated = await today_response(state, date(2026, 11, 25), now=now)
    assert [item for item in repeated["items"] if item["kind"] == "start"] == starts


@pytest.mark.parametrize("crypto_activity", ["unused", "held", "round_trip"])
async def test_today_missing_closes_use_boundary_cash_only(console_db, crypto_activity):
    state = await _state(console_db)
    launched = datetime(2026, 11, 25, 15, tzinfo=UTC)
    boundary = datetime(2026, 11, 25, 21, tzinfo=UTC)  # Next owner-local midnight.
    now = datetime(2026, 11, 27, 18, tzinfo=UTC)
    async with console_db.session() as session:
        for account in await session.scalars(select(Sleeve)):
            account.started_at = launched
        session.add(SleeveDaily(sleeve="hold", date="2026-11-25", value=620,
                                cash=499, benchmark_index=100))
        await session.commit()
    ledger = state.sleeve_ledger
    await ledger.record_fill("hold", "AAA", "buy", 1, 100, 1, "hold-launch", launched)
    if crypto_activity != "unused":
        await ledger.record_fill("crypto", "BTC/USDT", "buy", 2, 20, 1,
                                 "crypto-launch", launched)
    if crypto_activity == "round_trip":
        await ledger.record_fill("crypto", "BTC/USDT", "sell", 2, 25, 2,
                                 "crypto-exit", boundary - timedelta(minutes=1))
        # Later holdings and a fill exactly at midnight cannot hide earlier cash.
        await ledger.record_fill("crypto", "BTC/USDT", "buy", 1, 40, 3,
                                 "crypto-next-day", boundary)

    result = await today_response(state, date(2026, 11, 25), now=now)
    summary = result["summary"]
    strategies = {row["strategy"]: row for row in summary["strategies"]}
    assert summary["value_start"] == 1000
    assert (strategies["hold"]["value_start"], strategies["hold"]["value_end"]) == (600, 620)
    assert strategies["hold"]["from_cash"] is False
    crypto = strategies["crypto"]
    assert crypto["value_start"] == 150
    if crypto_activity == "held":
        assert crypto["value_end"] is summary["value_end"] is None
        assert crypto["change"] is summary["change"] is summary["change_pct"] is None
        assert crypto["value_note"] == summary["value_note"] == "no_close_yet"
        assert crypto["from_cash"] is False
    else:
        cash = 157 if crypto_activity == "round_trip" else 150
        assert crypto["value_end"] == cash and crypto["change"] == cash - 150
        assert crypto["from_cash"] is True
        assert summary["value_end"] == 870 + cash
        assert summary["change"] == cash - 130
        assert summary["change_pct"] == pytest.approx((cash - 130) / 10)
        assert "value_note" not in summary and "value_note" not in crypto
    if crypto_activity == "round_trip":
        following = await today_response(state, date(2026, 11, 26), now=now)
        crypto = next(row for row in following["summary"]["strategies"] if row["strategy"] == "crypto")
        assert crypto["value_start"] == 157  # Entry/exit fees count; the next-day buy is excluded.
        assert crypto["value_end"] is None and crypto["from_cash"] is True
        assert crypto["value_note"] == "no_close_yet"


@pytest.mark.parametrize("price", [125, None])
async def test_today_current_held_value_equals_overview_or_explains_missing_prices(console_db, price):
    state = await _state(console_db)
    now = datetime(2026, 11, 25, 18, tzinfo=UTC)
    async with console_db.session() as session:
        for account in await session.scalars(select(Sleeve)):
            account.started_at = now - timedelta(hours=3)
        hold = await session.get(Sleeve, "hold")
        hold.cash = 500
        session.add(SleevePosition(sleeve="hold", symbol="AAA", quantity=1, avg_cost=100))
        await session.commit()

    class Prices:
        async def last_prices(self, symbols):
            return {symbol: price for symbol in symbols} if price is not None else {}

    state.sleeve_monitor = SimpleNamespace(bars=Prices(), crypto_market=None)
    current = await today_response(state, now.date(), now=now)
    summary = current["summary"]
    async with await _client(state) as client:
        response = await client.get("/api/v2/overview")
        assert response.status_code == 200
        overview = response.json()
    assert summary["value_start"] == 1000 and summary["start_is_launch"] is True
    assert summary["value_end"] == overview["total"]["value"]
    strategies = {item["strategy"]: item for item in summary["strategies"]}
    assert strategies["hold"]["value_end"] == overview["sleeves"][0]["value"]
    if price is None:
        assert summary["value_end"] is None and summary["change"] is None and summary["change_pct"] is None
        assert summary["value_note"] == strategies["hold"]["value_note"] == "prices_unavailable"
        assert strategies["hunting"]["value_end"] == 250
    else:
        assert summary["value_end"] == 1025 and summary["change"] == 25
        assert summary["change_pct"] == pytest.approx(2.5)
        assert not summary.get("value_note")


async def test_today_midnight_stock_run_keeps_trading_day_and_untagged_activity_uses_timestamp(console_db):
    state = await _state(console_db)
    midnight = datetime(2026, 11, 25, 21, tzinfo=UTC)
    tagged = "v2-hold-20261125-0-AAA"
    async with console_db.session() as session:
        session.add_all([
            SleeveTransaction(sleeve="hold", symbol="AAA", side="buy", quantity=1, price=100,
                              fees=0, filled_qty_total=1, client_order_id=tagged, at=midnight),
            EventRecord(source="v2-hold", event_type="rebalance_snapshot", created_at=midnight,
                        content_snippet=json.dumps({"date": "2026-11-25", "run_id": "20261125",
                            "report": {"fills": [{"symbol": "AAA", "side": "buy", "client_order_id": tagged}]}})),
            SleeveTransaction(sleeve="hold", symbol="BBB", side="buy", quantity=1, price=50,
                              fees=0, filled_qty_total=1, at=midnight + timedelta(minutes=1)),
            EventRecord(source="v2-hold", event_type="off_list_complete", acted_on=True,
                        created_at=midnight + timedelta(minutes=2), content_snippet="{}"),
        ])
        await session.commit()
    now = datetime(2026, 11, 27, 18, tzinfo=UTC)
    previous = await today_response(state, date(2026, 11, 25), now=now)
    assert previous["summary"]["orders"] == previous["summary"]["jobs_ran"] == 1
    assert [(item["kind"], item["at"]) for item in previous["items"]] == [("trade", midnight.isoformat())]
    following = await today_response(state, date(2026, 11, 26), now=now)
    assert following["summary"]["orders"] == 1
    assert len([item for item in following["items"] if item["kind"] == "trade"]) == 1
    assert not any(item["at"] == midnight.isoformat() for item in following["items"])
    assert any(item["title"] == "Hold finished the halal check" for item in following["items"])

    # In summer, a tagged late fill stays on its run day only until the next NY close.
    late_fill = datetime(2026, 5, 20, 21, 10, tzinfo=UTC)  # 00:10 Riyadh on May 21
    after_cutoff = datetime(2026, 5, 21, 20, 1, tzinfo=UTC)  # 16:01 New York
    async with console_db.session() as session:
        for symbol, at in (("CCC", late_fill), ("DDD", after_cutoff)):
            session.add(SleeveTransaction(sleeve="hold", symbol=symbol, side="buy", quantity=1, price=10,
                                         fees=0, filled_qty_total=1, at=at,
                                         client_order_id=f"v2-hold-20260520-0-{symbol}"))
        await session.commit()
    summer_run = await today_response(state, date(2026, 5, 20), now=now)
    assert summer_run["summary"]["orders"] == 1
    assert [item["at"] for item in summer_run["items"]] == [late_fill.isoformat()]
    summer_next = await today_response(state, date(2026, 5, 21), now=now)
    assert summer_next["summary"]["orders"] == 1
    assert [item["at"] for item in summer_next["items"]] == [after_cutoff.isoformat()]


async def test_system_reports_configured_bot_backups_and_mirror_daily_copies(console_db, tmp_path, monkeypatch):
    state = await _state(console_db)
    now = datetime(2026, 11, 26, 18, tzinfo=UTC)
    await run_backup(console_db, now=now)
    saved = tmp_path / "backups" / "mrmrktkt-20261126.db"
    bot = tmp_path / "bot-data"
    (bot / "backups").mkdir(parents=True)
    bot_copy = bot / "backups" / saved.name
    bot_copy.write_bytes(saved.read_bytes())
    os.utime(bot_copy, (now.timestamp(), now.timestamp()))
    app = create_app(EventBus(), console_db, config=state.config, data_dir=bot)
    app.state.sleeve_ledger = state.sleeve_ledger
    async with AsyncClient(transport=ASGITransport(app, client=("127.0.0.1", 1234)),
                           base_url="http://localhost") as client:
        response = await client.get("/api/v2/system")
        assert response.status_code == 200
        assert response.json()["backup"] == {
            "last_at": now.isoformat(), "count": 1, "last_error": None, "location": "bot",
        }

    mirror = tmp_path / "mirror-data"
    monkeypatch.setattr("scripts.mirror_sync.datetime", SimpleNamespace(now=lambda tz: now))
    publish_snapshot(saved, mirror)
    # Isolate this inventory fixture from publish_snapshot's current-day copy.
    for generated in (mirror / "daily").glob("*.db"):
        generated.unlink()
    for at in (now - timedelta(days=1), now):
        daily = keep_daily_snapshot(saved, mirror, now=at)
        os.utime(daily, (at.timestamp(), at.timestamp()))
    (mirror / "config.yaml").write_text("v2:\n  enabled: true\n  crypto_swing:\n    enabled: false\n")
    # Local copies must work without any market-data or upstream network clients.
    monkeypatch.delenv("MRMRKTKT_ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("MRMRKTKT_ALPACA_API_SECRET", raising=False)
    mirror_app = create_mirror_app(mirror)
    async with mirror_app.router.lifespan_context(mirror_app), AsyncClient(
        transport=ASGITransport(mirror_app, client=("127.0.0.1", 1234)), base_url="http://localhost",
    ) as client:
        response = await client.get("/api/v2/system")
        assert response.status_code == 200
        assert response.json()["backup"] == {
            "last_at": now.isoformat(), "count": 2, "last_error": None, "location": "mirror",
        }
        assert response.headers["x-mrmrktkt-source"] == "copy"


async def test_backup_valid_retention_failure_report_once_and_mirror_days(console_db, tmp_path):
    now = datetime(2026, 11, 26, 18, tzinfo=UTC)
    folder = tmp_path / "backups"
    folder.mkdir()
    for days_ago in range(1, 33):
        (folder / f"mrmrktkt-{now - timedelta(days=days_ago):%Y%m%d}.db").touch()
    status = await run_backup(console_db, now=now)
    assert status == {"last_at": now.isoformat(), "count": 30, "last_error": None}
    saved = folder / "mrmrktkt-20261126.db"
    with sqlite3.connect(saved) as snapshot:
        assert snapshot.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert snapshot.execute("SELECT count(*) FROM owner_requests").fetchone() == (0,)
    assert not (folder / "mrmrktkt-20261025.db").exists()
    mirror = tmp_path / "mirror"
    metadata = publish_snapshot(saved, mirror)
    assert (mirror / "snapshots" / metadata["db"]).exists()
    daily = keep_daily_snapshot(saved, mirror, now=now)
    await console.add_request(console_db, title="Saved later", detail="")
    await run_backup(console_db, now=now + timedelta(minutes=1))
    same_day = keep_daily_snapshot(saved, mirror, now=now + timedelta(minutes=1))
    assert daily == same_day
    with sqlite3.connect(same_day) as snapshot:
        assert snapshot.execute("SELECT count(*) FROM owner_requests").fetchone() == (1,)
    for days_ago in range(1, 33):
        keep_daily_snapshot(saved, mirror, now=now - timedelta(days=days_ago))
    assert len(list((mirror / "daily").glob("mrmrktkt-*.db"))) == 30
    other = Database(tmp_path / "failure" / "mrmrktkt.db")
    await other.initialize()
    blocked = tmp_path / "failure" / "backups"
    blocked.write_text("not a directory")
    config = AppConfig()
    config.v2.hunt.enabled = False
    delivered = []

    async def sender(message, silent=False):
        delivered.append(message)
        return True

    clock = SimpleNamespace(now=now)
    centre = NotificationCentre(other, sender, config=config.telegram,
                                clock=lambda: clock.now, bootstrap=SimpleNamespace(config=config))
    await centre.start(run_clock=False)
    try:
        await centre.tick()
        await centre.flush()
        first_count = len([text for text in delivered if "backup" in text.lower() and not text.startswith("Needs you:")])
        assert first_count == 1
        clock.now += timedelta(hours=1)
        await centre.tick()
        await centre.flush()
        assert len([text for text in delivered if "backup" in text.lower() and not text.startswith("Needs you:")]) == first_count
        assert (await backup_status(other))["last_error"]
    finally:
        await _stop(centre)
        await other.close()


async def test_operator_cli_writes_visible_in_api(console_db, tmp_path):
    state = await _state(console_db)

    async def command(*args):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "mrmrktkt.ops", "--data", str(tmp_path), *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        stdout, stderr = await process.communicate()
        assert process.returncode == 0, stderr.decode()
        assert len(stdout.decode().strip().splitlines()) == 1

    await command("request", "add", "--title", "Sign in", "--detail", "Use the account page.", "--step", "Open Alpaca")
    await command("decision", "add", "--area", "system", "--title", "Keep the schedule",
                  "--what", "No schedule changes.", "--why", "All checks completed.")
    await command("note", "set", "--day", "2026-11-26", "--text", "All checks completed.")
    async with await _client(state) as client:
        requests = (await client.get("/api/v2/requests")).json()
        decisions = (await client.get("/api/v2/decisions")).json()
        today = (await client.get("/api/v2/today?date=2026-11-26")).json()
        assert requests[0]["title"] == "Sign in" and requests[0]["steps"] == ["Open Alpaca"]
        assert decisions[0]["why"] == "All checks completed."
        assert today["operator_note"]["text"] == "All checks completed."
        response = await client.post(f"/api/v2/requests/{requests[0]['id']}/done")
        assert response.status_code == 200
        assert (await client.get("/api/v2/requests")).json() == []
