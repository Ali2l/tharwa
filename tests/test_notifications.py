"""Durable delivery and clock policies, using saved facts and no network or sleeps."""
import asyncio
import json
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy import text as sql_text

from mrmrktkt.core.config import AppConfig
from mrmrktkt.core.health import HealthCheck, HealthStatus
from mrmrktkt.dashboard import messages as m
from mrmrktkt.dashboard.controls import (
    TradingControl,
    trading_paused,
)
from mrmrktkt.dashboard.messages import Message
from mrmrktkt.dashboard.notifications import NotificationCentre
from mrmrktkt.dashboard.slack import current_topic
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import (
    EventRecord,
    MorningSnapshot,
    NotificationDelivery,
    NotificationProblem,
    Sleeve,
    SleeveDaily,
    SleeveTransaction,
)

RIYADH = ZoneInfo("Asia/Riyadh")
BUDGETS = {"hold": 77_000, "crypto": 19_000, "hunt": 32_000}


class Clock:
    def __init__(self, value="2026-11-27T02:00"):
        self.set(value)

    def set(self, value):
        self.value = datetime.fromisoformat(value).replace(tzinfo=RIYADH).astimezone(UTC)

    def __call__(self):
        return self.value


class Sender:
    def __init__(self):
        self.accept = True
        self.outcomes = []
        self.attempts = []
        self.accepted = []
        self.gate = None
        self.entered = asyncio.Event()

    async def __call__(self, text, silent=False):
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        self.attempts.append((text, silent))
        accepted = self.outcomes.pop(0) if self.outcomes else self.accept
        if accepted:
            self.accepted.append((text, silent))
        return accepted


async def halt(centre, *, orderly=True):
    if orderly:
        await centre.stop()
        return
    # A killed process never gets to write its orderly-stop marker.
    tasks = [task for task in (centre._worker_task, centre._clock_task, centre._delivery_task) if task]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
async def rig(tmp_path):
    db = Database(tmp_path / "notifications.db")
    await db.initialize()
    async with db.session() as session:
        session.add_all([
            Sleeve(name=name, budget=budget, cash=budget, peak_value=budget,
                   state="active", started_at=datetime(2026, 11, 25, 12))
            for name, budget in BUDGETS.items()
        ])
        await session.commit()
    clock, sender = Clock(), Sender()
    config = AppConfig()
    config.v2.enabled = True
    config.v2.crypto_swing.enabled = False
    config.v2.hunt.enabled = False
    bootstrap = SimpleNamespace(config=config, trading_control=TradingControl(db=db),
                                system_state={}, health=None, telegram=None)
    bootstrap.trading_control.system_state = bootstrap.system_state
    centres = []

    async def create(*, start=True, sender_override=...):
        if centres:
            await bootstrap.trading_control.stop()
            bootstrap.trading_control = TradingControl(db=db, system_state=bootstrap.system_state)
        centre = NotificationCentre(db, sender if sender_override is ... else sender_override,
                                    config=config.telegram, clock=clock, bootstrap=bootstrap)
        centres.append(centre)
        if start:
            await centre.start(run_clock=False)
            await centre.flush()
        return centre

    yield SimpleNamespace(db=db, clock=clock, sender=sender, config=config,
                          bootstrap=bootstrap, create=create)
    for centre in centres:
        if any(task is not None and not task.done()
               for task in (centre._clock_task, centre._worker_task, centre._delivery_task)):
            await halt(centre, orderly=False)
    await bootstrap.trading_control.stop()
    await db.close()


async def advance(centre, clock, minutes, *, failing=None):
    """Observed running time: no jump exceeds the suspension threshold."""
    while minutes:
        step = min(5, minutes)
        clock.value += timedelta(minutes=step)
        centre.heartbeat("v2")
        if failing:
            await centre.report(*failing)
        await centre.tick()
        await centre.flush()
        minutes -= step


def texts(sender, needle):
    return [(text, silent) for text, silent in sender.accepted if needle in text]


@pytest.mark.parametrize("cleared", [False, True])
async def test_quiet_alarm_gets_one_morning_reminder_only_while_open(rig, cleared):
    rig.clock.set("2026-11-27T03:10")
    centre = await rig.create()
    await centre.report("problem:hold:counts", "mismatch", {
        "raw_text": "AAA differs", "mismatches": [{"symbol": "AAA", "recorded": 12, "alpaca": 11}],
    })
    await centre.report("problem:health:database", "database", {
        "health_check": "database", "failures": 3, "raw_text": "write failed",
    })
    await centre.report("problem:bot:stuck", "stuck", {
        "engine": "v2", "stalled_seconds": 2700, "raw_text": "no round finished",
    })
    await centre.flush()
    alarm = [item for item in rig.sender.accepted if item[0].startswith("🚨")]
    assert len(alarm) == 3 and all(silent for _, silent in alarm)
    assert "Alpaca shows 11 AAA shares · my records say 12." in texts(rig.sender, "share counts don't match")[0][0]
    if cleared:
        for key in ("problem:hold:counts", "problem:health:database", "problem:bot:stuck"):
            await centre.clear(key)
        await centre.flush()
    rig.clock.set("2026-11-27T08:00")
    await centre.tick()
    await centre.tick()
    ringing = [item for item in rig.sender.accepted if item[1] is False]
    assert len(ringing) == (0 if cleared else 1)
    if ringing:
        reminder = ringing[0][0]
        assert "3 things need you since last night" in reminder
        assert "share counts don't match" in reminder
        assert "can't save its records" in reminder
        assert "bot is stuck" in reminder.lower()
        assert reminder.count("Stock trading stopped:") == 1


async def test_problem_runtime_thresholds_recovery_and_restart_are_once(rig, caplog):
    rig.clock.set("2026-11-27T15:00")
    centre = await rig.create()
    key = "problem:hold:other_orders"
    failure = (key, "other_orders", {"job": "rebalance", "symbol": "MSFT", "raw_text": "RAW failure\non one line"})
    await centre.report(*failure)
    await centre.flush()
    await advance(centre, rig.clock, 25, failing=failure)
    await centre.clear(key)
    await centre.flush()
    assert not any("order" in text.lower() for text, _ in rig.sender.accepted)
    assert "PROBLEM problem:hold:other_orders RAW failure on one line" in caplog.text

    await centre.report(*failure)
    await centre.flush()
    await advance(centre, rig.clock, 30, failing=failure)
    warnings = [text for text, _ in rig.sender.accepted if text.startswith("⚠️")]
    assert len(warnings) == 1
    assert "open MSFT order that I didn't place" in warnings[0]
    await halt(centre, orderly=False)
    centre = await rig.create()
    await advance(centre, rig.clock, 90, failing=failure)
    alarms = [text for text, _ in rig.sender.accepted if text.startswith("🚨")]
    assert len(alarms) == 1
    await advance(centre, rig.clock, 15, failing=failure)
    assert len([text for text, _ in rig.sender.accepted if text.startswith("🚨")]) == 1
    await centre.clear(key)
    await centre.clear(key)
    await centre.flush()
    assert len(texts(rig.sender, "Fixed:")) == 1
    assert not centre.open_problems()


async def test_delivery_scopes_slack_topic_to_sender(rig):
    topics = []

    async def sender(text, silent=False):
        topics.append(current_topic.get())
        return True

    centre = await rig.create()
    # Stop the workers after loading so flush delivers in the task checking the reset.
    await halt(centre, orderly=False)
    rig.config.v2.hunt.enabled = True
    centre.sender = sender
    await centre.send(Message("✅ <b>Idea bought</b>", key="hunt:idea:7:bought"))
    await centre.flush()
    assert topics == ["hunting"]
    assert current_topic.get() is None


async def test_delivery_retries_persists_acceptance_and_drops_expired_or_overflow(rig, caplog):
    centre = await rig.create()
    rig.sender.accept = False
    message = Message("✅ <b>Saved receipt</b>", silent=True, key="receipt:one")
    await centre.send(message)
    await centre.flush()
    async with rig.db.session() as session:
        assert (await session.get(NotificationDelivery, message.key)).state == "waiting"
    await halt(centre, orderly=False)
    rig.clock.value += timedelta(minutes=1)
    rig.sender.accept = True
    centre = await rig.create()
    assert len(texts(rig.sender, "Saved receipt")) == 1
    await centre.send(message)
    await centre.flush()
    async with rig.db.session() as session:
        assert (await session.get(NotificationDelivery, message.key)).state == "sent"
    assert len(texts(rig.sender, "Saved receipt")) == 1

    rig.sender.accept = False
    for number in range(55):
        await centre.send(Message(f"✅ <b>Receipt {number}</b>", key=f"receipt:{number}"))
    await centre.flush()
    async with rig.db.session() as session:
        waiting = list(await session.scalars(select(NotificationDelivery).where(NotificationDelivery.state == "waiting")))
    assert len(waiting) == 50
    rig.clock.value += timedelta(hours=6, seconds=1)
    await centre.tick()
    async with rig.db.session() as session:
        assert not list(await session.scalars(select(NotificationDelivery).where(
            NotificationDelivery.state == "waiting", NotificationDelivery.key.like("receipt:%"),
        )))
    assert "expired without delivery" in caplog.text
    assert "waiting list full" in caplog.text

    # Production clock and producer paths keep working while Telegram hangs.
    await halt(centre, orderly=False)
    rig.clock.set("2026-11-27T15:00")
    rig.sender.gate = asyncio.Event()
    rig.sender.entered.clear()
    centre = await rig.create(start=False)
    await centre.start(run_clock=True)
    await asyncio.wait_for(rig.sender.entered.wait(), timeout=1)
    async with asyncio.timeout(1):
        await centre.report("problem:hold:nonblocking", "prices", {"raw_text": "late"})
        await centre.clear("problem:hold:nonblocking")
        await centre.add_summary_line("note:one", Message("A saved note", kind="fragment"))
        await centre.tick()
    assert not rig.sender.gate.is_set()
    rig.sender.gate.set()
    await centre.flush()


async def test_delivery_checkpoints_parts_and_cancels_healed_unsent_alarms(rig):
    centre = await rig.create()
    rig.sender.outcomes = [True, False]
    await centre.send(Message("<b>" + "Receipt line\n" * 600 + "</b>", key="receipt:parts"))
    await centre.flush()
    first = rig.sender.accepted[-1][0]
    await halt(centre, orderly=False)
    rig.clock.value += timedelta(minutes=1)
    centre = await rig.create()
    assert sum(text == first for text, _ in rig.sender.accepted) == 1
    async with rig.db.session() as session:
        assert (await session.get(NotificationDelivery, "receipt:parts")).state == "sent"
    rig.sender.accept = False
    await centre.report("problem:hold:quick", "mismatch", {"raw_text": "temporary mismatch"})
    await centre.flush()
    await centre.clear("problem:hold:quick")
    await centre.flush()
    rig.sender.accept = True
    await advance(centre, rig.clock, 1)
    assert not any(text.startswith("🚨") for text, _ in rig.sender.accepted)

    # Telegram can accept an in-flight alarm after the problem already cleared.
    rig.sender.gate = asyncio.Event()
    rig.sender.entered.clear()
    await centre.report("problem:hold:inflight", "mismatch", {"raw_text": "counts differ"})
    await asyncio.wait_for(rig.sender.entered.wait(), timeout=1)
    await centre.clear("problem:hold:inflight")
    await asyncio.wait_for(centre._queue.join(), timeout=1)
    assert not centre.open_problems()
    rig.sender.gate.set()
    await centre.flush()
    await centre.clear("problem:hold:inflight")
    await centre.flush()
    assert len([text for text, _ in rig.sender.accepted if text.startswith("🚨")]) == 1
    assert len(texts(rig.sender, "Fixed:")) == 1


@pytest.mark.parametrize("resolved", [False, True])
async def test_open_problem_survives_seven_hour_outage_and_appears_in_morning(rig, resolved):
    rig.clock.set("2026-11-27T03:00")
    centre = await rig.create()
    rig.sender.accept = False
    key = "problem:hold:long-outage"
    failure = (key, "mismatch", {
        "mismatches": [{"symbol": "AAA", "recorded": 12, "alpaca": 11}],
    })
    await centre.report(*failure)
    await centre.flush()
    await advance(centre, rig.clock, 5 * 60, failing=failure)
    morning = centre._deliveries["daily:2026-11-27"]["message"]["html"]
    assert "share counts don't match" in morning
    problem = centre.open_problems()[0]
    assert problem["announcement_due_at"] and not problem["announced_at"]
    delivery_key = f"{key}:{problem['episode']}:announcement"
    first_created = centre._deliveries[delivery_key]["created_at"]
    await advance(centre, rig.clock, 2 * 60, failing=failure)
    renewed = centre._deliveries[delivery_key]
    assert renewed["state"] == "waiting"
    assert datetime.fromisoformat(renewed["created_at"]) - datetime.fromisoformat(first_created) >= timedelta(hours=1)
    assert datetime.fromisoformat(renewed["expires_at"]) > rig.clock()
    if resolved:
        await centre.clear(key)
        await centre.flush()
    rig.sender.accept = True
    await advance(centre, rig.clock, 5)
    if not resolved:
        await centre.report(*failure)
    await centre.flush()
    alerts = [text for text, _ in rig.sender.accepted
              if text.startswith("🚨") and "Stock trading stopped:" in text]
    assert len(alerts) == (0 if resolved else 1)
    assert len(texts(rig.sender, "Fixed:")) == 0


@pytest.mark.parametrize("next_cause", ["other_orders", "mismatch"])
async def test_expired_escalation_retries_after_its_warning_was_delivered(rig, next_cause):
    rig.clock.set("2026-11-27T15:00")
    centre = await rig.create()
    failure = ("problem:hold:escalation-outage", "other_orders", {"job": "rebalance", "symbol": "MSFT"})
    await centre.report(*failure)
    await centre.flush()
    await advance(centre, rig.clock, 30, failing=failure)
    assert len([text for text, _ in rig.sender.accepted if text.startswith("⚠️")]) == 1
    rig.sender.accept = False
    await advance(centre, rig.clock, 90, failing=failure)
    problem = centre.open_problems()[0]
    assert problem["announced_at"] and problem["escalation_due_at"] and not problem["escalated_at"]
    delivery_key = f"{failure[0]}:{problem['episode']}:escalation"
    rig.clock.value = datetime.fromisoformat(centre._deliveries[delivery_key]["expires_at"]) + timedelta(seconds=1)
    await centre._deliver_one(delivery_key)
    assert centre._deliveries[delivery_key]["state"] == "expired"
    failure = (failure[0], next_cause, {"job": "rebalance", "symbol": "MSFT"})
    rig.sender.accept = True
    await advance(centre, rig.clock, 5, failing=failure)
    assert len([text for text, _ in rig.sender.accepted if text.startswith("🚨")]) == 1
    assert centre.open_problems()[0]["escalated_at"]


async def seed_daily(rig, rows):
    async with rig.db.session() as session:
        session.add_all([
            SleeveDaily(sleeve=name, date=day, value=value, cash=value,
                        benchmark_index=100, btc_index=100 if name == "crypto" else None)
            for name, day, value in rows
        ])
        await session.commit()


async def seed_weekly_closes(rig, saturday, *, launched=None):
    """Known closes, with a deliberately different Bitcoin and coin-basket return."""
    from mrmrktkt.core.scheduler import ET, get_market_close, is_trading_day
    from mrmrktkt.dashboard.weekly_snapshot import completed_week

    rig.clock.set(saturday + "T08:00")
    rig.config.v2.hunt.enabled = rig.config.v2.crypto_swing.enabled = True
    week = completed_week(rig.clock())
    deltas = {"hold": 1000, "hunt": 200, "crypto": -300}
    async with rig.db.session() as session:
        for name, budget in BUDGETS.items():
            account = await session.get(Sleeve, name)
            account.started_at = launched or datetime(2026, 11, 1, 12, tzinfo=UTC)
            start = week.monday if name == "crypto" else week.stock_start
            end = week.crypto_end if name == "crypto" else week.stock_end
            dates = []
            while start <= end:
                close = (datetime.combine(start, time.min, UTC) if name == "crypto" else
                         datetime.combine(start, get_market_close(start), ET))
                if (name == "crypto" or is_trading_day(close)) and (launched is None or close >= launched):
                    dates.append(start)
                start += timedelta(days=1)
            for index, day in enumerate(dates):
                fraction = (index + 1) / len(dates) if launched else index / (len(dates) - 1)
                session.add(SleeveDaily(sleeve=name, date=day.isoformat(),
                    value=budget + deltas[name] * fraction, cash=budget,
                    benchmark_index=100 + fraction * (18 if name == "crypto" else 1 if name == "hold" else 2),
                    btc_index=100 + fraction * 3 if name == "crypto" else None))
                session.add(EventRecord(source="v2-monitor",
                    event_type="crypto_benchmark" if name == "crypto" else "stock_benchmark",
                    headline=f"{name}:{day.isoformat()}", content_snippet=json.dumps({
                        "benchmark_complete": True, "btc_complete": True, "value_complete": True,
                    })))
        await session.commit()
    return week


@pytest.mark.parametrize("saturday,stock_end,holidays,early,rebalance", [
    ("2026-11-21", "2026-11-20", (date(2026, 11, 26),), (date(2026, 11, 27),), None),
    ("2026-11-28", "2026-11-27", (), (), date(2026, 12, 1)),
    ("2026-12-26", "2026-12-24", (date(2027, 1, 1),), (), None),
])
async def test_whole_week_uses_saved_sessions_and_bitcoin_not_coin_basket(
    rig, saturday, stock_end, holidays, early, rebalance,
):
    from mrmrktkt.dashboard.weekly_snapshot import build_weekly_facts

    week = await seed_weekly_closes(rig, saturday)
    await seed_weekly_trades(rig, week)
    facts = await build_weekly_facts(rig.db, rig.config, rig.clock())
    assert week.stock_end.isoformat() == stock_end
    assert facts.total == 128900
    assert facts.change.amount == 900
    assert float(facts.change.pct) == pytest.approx(900 / 128000 * 100)
    for strategy, delta, budget, benchmark in (
        (facts.hold, 1000, 77000, 1), (facts.hunting, 200, 32000, 2),
        (facts.crypto, -300, 19000, 3),
    ):
        assert strategy.change.amount == delta
        assert float(strategy.change.pct) == pytest.approx(delta / budget * 100)
        assert float(strategy.gap) == pytest.approx(delta / budget * 100 - benchmark)
    assert facts.launch_date is None
    assert (facts.holidays, facts.early_closes, facts.next_rebalance) == (holidays, early, rebalance)
    assert facts.hunting_report is None
    assert facts.hold.bought == ("AAA", "AAA") and facts.hold.sold == ()
    assert facts.crypto.sold == ("BTC",)


async def test_whole_week_launch_anchor_and_no_completed_close(rig):
    from mrmrktkt.dashboard.weekly_snapshot import build_weekly_facts

    await seed_weekly_closes(rig, "2026-11-28", launched=datetime(2026, 11, 25, 12, tzinfo=UTC))
    facts = await build_weekly_facts(rig.db, rig.config, rig.clock())
    assert facts.launch_date == date(2026, 11, 25)
    assert facts.total == 128900 and facts.change.amount == 900
    assert [item.gap for item in (facts.hold, facts.hunting, facts.crypto)] == [None, None, None]
    assert "since launch on 25 Nov" in m.weekly_report(facts).html
    # An allocation started after Friday's half-day close cannot use that close.
    async with rig.db.session() as session:
        (await session.get(Sleeve, "hold")).started_at = datetime(2026, 11, 27, 19, tzinfo=UTC)
        await session.commit()
    facts = await build_weekly_facts(rig.db, rig.config, rig.clock())
    assert facts.hold.change is None and facts.total is None


@pytest.mark.parametrize("missing", ["close", "comparison", "crypto_value", "legacy"])
async def test_whole_week_requires_full_period_values_and_comparisons(rig, missing):
    from mrmrktkt.dashboard.weekly_snapshot import build_weekly_facts

    await seed_weekly_closes(rig, "2026-11-21")
    async with rig.db.session() as session:
        if missing == "close":
            await session.delete(await session.get(SleeveDaily, ("hold", "2026-11-18")))
        elif missing == "legacy":
            events = list(await session.scalars(select(EventRecord).where(
                EventRecord.event_type == "stock_benchmark")))
            for event in events:
                await session.delete(event)
        else:
            event = await session.scalar(select(EventRecord).where(
                EventRecord.headline == "crypto:2026-11-18"))
            payload = json.loads(event.content_snippet)
            payload["btc_complete" if missing == "comparison" else "value_complete"] = False
            event.content_snippet = json.dumps(payload)
        await session.commit()
    facts = await build_weekly_facts(rig.db, rig.config, rig.clock())
    if missing == "close":
        assert facts.hold.change is None and facts.total is None
        assert "Hold figures not saved for the full week" in m.weekly_report(facts).html
    elif missing == "comparison":
        assert facts.crypto.change.amount == -300 and facts.crypto.gap is None
        assert facts.total == 128900
    elif missing == "crypto_value":
        assert facts.crypto.change is None and facts.total is None
    else:
        assert facts.hold.gap is not None and facts.hunting.gap is not None


async def seed_weekly_trades(rig, week):
    from mrmrktkt.core.scheduler import ET

    stock_start = datetime.combine(week.monday, time.min, ET).astimezone(UTC)
    crypto_start = datetime.combine(week.monday, time.min, UTC)
    async with rig.db.session() as session:
        for identity, sleeve, side, quantity, at in [
            ("one", "hold", "buy", 1, stock_start),
            ("one", "hold", "buy", 2, stock_start + timedelta(hours=1)),  # partial fill
            ("two", "hold", "buy", 1, stock_start + timedelta(days=1)),  # same symbol, another order
            ("early", "hold", "buy", 1, stock_start - timedelta(minutes=1)),
            ("late", "hold", "sell", 1, stock_start + timedelta(days=5)),
            ("crypto", "crypto", "sell", 1, crypto_start),
            ("later", "crypto", "sell", 1, crypto_start + timedelta(days=5)),
            ("empty", "hold", "buy", 0, stock_start + timedelta(hours=2)),
        ]:
            session.add(SleeveTransaction(sleeve=sleeve, symbol="BTC/USDT" if sleeve == "crypto" else "AAA",
                side=side, quantity=quantity, price=1, fees=0, filled_qty_total=quantity,
                client_order_id=identity, at=at))
        await session.commit()


async def test_whole_week_retries_build_once_restarts_and_replaces_pending_hunt_push(rig, monkeypatch):
    from mrmrktkt.dashboard import weekly_snapshot

    rig.clock.set("2026-11-28T07:59")
    rig.config.v2.hunt.enabled = True
    legacy_calls = []

    async def legacy_weekly(now):
        legacy_calls.append(now)
        raise AssertionError("The Hunting-only producer must no longer be called")

    async def prepare_weekly(now):
        return None

    rig.bootstrap.hunt_reporting = SimpleNamespace(weekly_notification=legacy_weekly,
                                                 maybe_weekly=prepare_weekly)
    centre = await rig.create()
    # Simulate the durable waiting payload left by the previous implementation.
    await centre._queue_delivery(m.Message("Old Hunting-only weekly", key="hunt:week:2026-11-27"))
    await halt(centre, orderly=False)
    centre = await rig.create()
    await centre.flush()
    assert centre.delivery_state("hunt:week:2026-11-27") == "cancelled"
    assert not texts(rig.sender, "Old Hunting-only")

    build = weekly_snapshot.build_weekly_facts
    attempts = []

    async def flaky(*args, **kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("Saved close read failed")
        return await build(*args, **kwargs)

    async def unavailable_report(*args):
        raise RuntimeError("Hunting's saved report is unreadable")

    monkeypatch.setattr(weekly_snapshot, "build_weekly_facts", flaky)
    monkeypatch.setattr(weekly_snapshot.ThesisStore, "weekly_report", unavailable_report)
    rig.clock.set("2026-11-28T08:00")
    await centre.tick()
    assert centre.delivery_state("week:2026-11-27") is None
    rig.clock.set("2026-11-28T08:01")
    await centre.tick()
    weekly = centre._deliveries["week:2026-11-27"]
    assert weekly["state"] == "sent"
    assert "Hunting report: not ready yet" in weekly["message"]["html"]
    assert weekly["silent"] is True
    daily_index = next(i for i, item in enumerate(rig.sender.accepted)
                       if item[0] == centre._deliveries["daily:2026-11-28"]["message"]["html"])
    weekly_index = next(i for i, item in enumerate(rig.sender.accepted) if item[0] == weekly["message"]["html"])
    assert daily_index < weekly_index
    await halt(centre, orderly=False)
    centre = await rig.create()
    await centre.tick()
    assert len(attempts) == 2 and not legacy_calls
    assert sum(text == weekly["message"]["html"] for text, _ in rig.sender.accepted) == 1


@pytest.mark.parametrize(("today", "previous_stock", "current_stock", "first", "closed"), [
    ("2026-11-26", None, "2026-11-25", True, False),
    ("2026-12-03", "2026-12-01", "2026-12-02", False, False),
    ("2026-11-29", "2026-11-27", "2026-11-27", False, True),
    ("2026-11-27", "2026-11-25", "2026-11-25", False, True),
])
async def test_morning_saved_values_missing_anchor_and_strategy_sum(rig, today, previous_stock, current_stock, first, closed):
    day = date.fromisoformat(today)
    rig.clock.set(today + "T09:30")
    rig.config.v2.crypto_swing.enabled = True
    rows = []
    for name, budget in BUDGETS.items():
        if name == "crypto":
            if not first:
                rows.append((name, (day - timedelta(days=1)).isoformat(), budget + 10))
            rows.append((name, today, budget + 40))
        else:
            if previous_stock and previous_stock != current_stock:
                rows.append((name, previous_stock, budget + 20))
            rows.append((name, current_stock, budget + 60))
    await seed_daily(rig, rows)
    async with rig.db.session() as session:
        session.add(EventRecord(
            source="v2-crypto", event_type="daily_report", headline=today,
            created_at=rig.clock(),
            content_snippet=json.dumps({"ran": True, "aborted_reason": None,
                "buys": [{"symbol": "SOL/USDT"}] if today == "2026-12-03" else [],
                "sells": [{"symbol": "BTC/USDT"}] if today == "2026-12-03" else []}),
        ))
        await session.commit()
    if today == "2026-12-03":
        rig.sender.outcomes = [False, True]
    centre = await rig.create()
    if today == "2026-12-03":
        assert rig.sender.accepted == []
        assert [text for text, _ in rig.sender.attempts] == ["✅ <b>Bot started</b>"]
        rig.clock.value += timedelta(minutes=1)
        await centre.tick()
        assert rig.sender.accepted[0][0] == "✅ <b>Bot started</b>"
    summaries = [item for item in rig.sender.accepted if "Total $" in item[0]]
    assert len(summaries) == 1
    message = summaries[0][0]
    assert ("since launch" in message) is first
    assert ("US market was closed" in message) is closed
    assert "Total $128,160" in message
    if today == "2026-12-03":
        assert "sold BTC, bought SOL" in message
    snapshot = centre.morning.last_snapshot()
    assert snapshot["total"] == sum(item["value"] for item in snapshot["strategies"].values())
    expected_change = 160 if first else 30 if closed else 110
    assert f"up ${expected_change}" in message
    await centre.tick()
    await halt(centre, orderly=False)
    await rig.create()
    assert len([item for item in rig.sender.accepted if "Total $" in item[0]]) == 1
    async with rig.db.session() as session:
        assert len(list(await session.scalars(select(MorningSnapshot)))) == 1


@pytest.mark.parametrize(("today", "aborted"), [("2026-11-27", False), ("2026-11-27", True), ("2026-12-01", False)])
async def test_morning_distinguishes_missing_crypto_report_from_aborted_check(rig, today, aborted):
    rig.clock.set(today + "T08:00")
    rig.config.v2.crypto_swing.enabled = True
    day = date.fromisoformat(today)
    await seed_daily(rig, [("crypto", today, 19_447)])
    async with rig.db.session() as session:
        session.add(EventRecord(source="v2-crypto", event_type="daily_report",
            headline=(day - timedelta(days=1)).isoformat(), created_at=rig.clock() - timedelta(days=1),
            content_snippet=json.dumps({"ran": True, "aborted_reason": None})))
        if aborted:
            session.add(EventRecord(source="v2-crypto", event_type="daily_report", headline=today,
                created_at=rig.clock() - timedelta(hours=5), content_snippet=json.dumps({
                    "ran": False, "aborted_reason": "crypto prices unavailable", "cause_code": "prices"})))
        await session.commit()
    centre = await rig.create()
    summary = next(text for text, _ in rig.sender.accepted if "Crypto " in text)
    if aborted:
        assert summary.startswith("⚠️")
        assert "Crypto check failed: coin prices won't load · next try tonight about 3 am" in summary
        assert "hasn't run yet" not in summary
    else:
        assert summary.startswith("✅")
        assert "last night's check hasn't run yet" in summary
        if day.day != 1:
            assert "Crypto $19,447 · last night's check hasn't run yet" in summary
        assert "failed" not in summary
    assert not [text for text, _ in rig.sender.accepted if text.startswith("🚨")]
    if not aborted:
        assert not any(p["key"] == "problem:crypto:run" for p in centre.open_problems())
        await advance(centre, rig.clock, 15)
    assert next(p for p in centre.open_problems() if p["key"] == "problem:crypto:run")["facts"]["nights"] == 1


@pytest.mark.parametrize(("run_after", "retry_minutes", "attempts", "before", "due"), [
    ("00:05", 30, 6, 14 * 60 + 59, 15 * 60),
    ("04:50", 10, 3, 20 * 60, 20 * 60 + 1),
])
async def test_missing_crypto_report_waits_for_startup_and_configured_retry_window(
    rig, run_after, retry_minutes, attempts, before, due,
):
    rig.clock.set("2026-11-27T08:00")
    config = rig.config.v2.crypto_swing
    config.enabled, config.run_after_utc = True, run_after
    config.retry_minutes, config.max_attempts_per_day = retry_minutes, attempts
    started = rig.clock()
    centre = await rig.create()
    assert not any(p["key"] == "problem:crypto:run" for p in centre.open_problems())
    for seconds in (15 * 60 - 1, before):
        rig.clock.value = started + timedelta(seconds=seconds)
        await centre.morning.refresh(centre)
        await centre.flush()
        assert not any(p["key"] == "problem:crypto:run" for p in centre.open_problems())
    rig.clock.value = started + timedelta(seconds=due)
    await centre.morning.refresh(centre)
    await centre.flush()
    assert next(p for p in centre.open_problems() if p["key"] == "problem:crypto:run")["cause"] == "no_report"


async def test_crypto_startup_grace_resets_on_restart_and_running_check_is_not_missing(rig):
    rig.clock.set("2026-11-27T08:00")
    rig.config.v2.crypto_swing.enabled = True
    centre = await rig.create()
    await halt(centre)
    rig.clock.value += timedelta(hours=1)
    restarted = await rig.create()
    assert restarted.feature_started_at() < restarted.started_at()
    assert not any(p["key"] == "problem:crypto:run" for p in restarted.open_problems())
    async with rig.db.session() as session:
        claim = EventRecord(source="v2-crypto", event_type="daily_run", headline="2026-11-27",
            created_at=rig.clock(), content_snippet=json.dumps({
                "status": "running", "last_attempt_at": rig.clock().isoformat()}))
        session.add(claim)
        await session.commit()
    await advance(restarted, rig.clock, 15)
    assert not any(p["key"] == "problem:crypto:run" for p in restarted.open_problems())
    async with rig.db.session() as session:
        session.add(EventRecord(source="v2-crypto", event_type="daily_report", headline="2026-11-27",
            created_at=rig.clock(), content_snippet=json.dumps({"ran": True, "aborted_reason": None})))
        await session.commit()
    await advance(restarted, rig.clock, 5)
    async with rig.db.session() as session:
        problems = list(await session.scalars(select(EventRecord).where(
            EventRecord.event_type.in_(("problem_opened", "problem_fixed")),
            EventRecord.content_snippet.contains('"problem_key": "problem:crypto:run"'))))
    assert problems == []


@pytest.mark.parametrize(("cause", "title"), [
    ("no_report", "there is no saved report"),
    ("prices", "coin prices won't load"),
])
async def test_resolved_problem_event_names_its_plain_problem_title(rig, cause, title):
    centre = await rig.create()
    await centre.report("problem:crypto:run", cause, {"domain": "crypto"})
    await centre.flush()
    await centre.clear("problem:crypto:run")
    await centre.flush()
    async with rig.db.session() as session:
        fixed = await session.scalar(select(EventRecord).where(EventRecord.event_type == "problem_fixed"))
    assert json.loads(fixed.content_snippet)["title"] == "Problem fixed: " + title


async def test_two_missing_crypto_nights_escalate_once_and_catchup_clears(rig):
    rig.clock.set("2026-11-26T08:00")
    rig.config.v2.crypto_swing.enabled = True
    centre = await rig.create()
    assert not texts(rig.sender, "Crypto hasn't run for")
    rig.clock.set("2026-11-27T07:59")
    await centre.tick()
    assert not texts(rig.sender, "Crypto hasn't run for")
    rig.clock.set("2026-11-27T08:00")
    await centre.tick()
    await centre.flush()
    assert len(texts(rig.sender, "Crypto hasn't run for 2 nights")) == 1
    await centre.tick()
    assert len(texts(rig.sender, "Crypto hasn't run for 2 nights")) == 1
    async with rig.db.session() as session:
        session.add(EventRecord(source="v2-crypto", event_type="daily_report", headline="2026-11-27",
            created_at=rig.clock(), content_snippet=json.dumps({"ran": True, "aborted_reason": None})))
        await session.commit()
    await advance(centre, rig.clock, 5)
    assert not any(p["key"] == "problem:crypto:run" for p in centre.open_problems())
    rig.clock.set("2026-11-28T08:00")
    await centre.tick()
    summary = texts(rig.sender, "Total $")[-1][0]
    assert "hasn't run for" not in summary
    assert "Crypto check failed" not in summary
    assert "last night's check hasn't run yet" in summary
    assert len(texts(rig.sender, "Crypto hasn't run for 2 nights")) == 1
    assert next(p for p in centre.open_problems() if p["key"] == "problem:crypto:run")["facts"]["nights"] == 1


async def test_morning_uses_real_earlier_snapshot_and_week_or_month_period(rig):
    rig.clock.set("2026-11-28T08:00")
    await seed_daily(rig, [(name, "2026-11-27", budget + 100) for name, budget in BUDGETS.items()])
    centre = await rig.create()
    assert len(texts(rig.sender, "This week (since launch):")) == 1
    rig.clock.set("2026-11-30T08:00")
    await seed_daily(rig, [("crypto", "2026-11-30", 19_150)])
    await centre.tick()
    assert len(texts(rig.sender, "since Sat 28 Nov")) == 1
    # Simulate a missing last-day snapshot while its saved coin value survives.
    async with rig.db.session() as session:
        await session.delete(await session.get(MorningSnapshot, "2026-11-30"))
        await session.commit()
    await seed_daily(rig, [("crypto", "2026-12-01", 19_170),
                          ("hold", "2026-11-30", 77_100),
                          ("hunt", "2026-11-30", 32_100)])
    rig.clock.set("2026-12-01T08:00")
    await centre.tick()
    assert len(texts(rig.sender, "November:")) == 1
    assert "Yesterday: +$20" in texts(rig.sender, "November:")[0][0]
    assert not any("Total" in text.split("\n")[0] and "since yesterday" in text
                   for text, _ in rig.sender.accepted[-1:])


@pytest.mark.parametrize("saved_closes", [1, 2])
async def test_monthly_comparison_requires_distinct_saved_closes(rig, saved_closes):
    from mrmrktkt.dashboard.notification_snapshots import MorningSnapshots

    rig.clock.set("2027-01-01T08:00")
    rig.config.v2.crypto_swing.enabled = True
    first_day = date(2026, 11, 30)
    async with rig.db.session() as session:
        for offset, day in enumerate((first_day, date(2026, 12, 31))[:saved_closes]):
            for name in ("hold", "crypto"):
                first_value = BUDGETS[name] * 1.1
                session.add(SleeveDaily(sleeve=name, date=day.isoformat(),
                    value=first_value * (1 + offset * 0.01), cash=BUDGETS[name],
                    benchmark_index=100 + offset * 0.4))
        # Keep the existing full-period metadata requirement satisfied.
        for offset in range(32):
            day = first_day + timedelta(days=offset)
            session.add(EventRecord(source="v2-monitor", event_type="crypto_benchmark",
                headline=f"crypto:{day.isoformat()}",
                content_snippet=json.dumps({"benchmark_complete": True})))
        await session.commit()
    morning = MorningSnapshots(rig.db, rig.config, rig.clock)
    data = await morning._read()
    current = await morning.snapshot()
    previous = morning._derive(date(2026, 12, 31), data)
    report = await morning._month(current, previous, None, (), None, data)
    if saved_closes == 1:
        assert not any(phrase in report.html for phrase in ("ahead of", "behind", "level with"))
    else:
        assert "0.6% ahead of the halal market" in report.html
        assert "0.6% ahead of the top-20 coins" in report.html


async def test_daily_delivery_expires_at_two_and_offline_logs_plain_text(rig, caplog):
    rig.clock.set("2026-11-27T07:59")
    centre = await rig.create()
    rig.sender.accept = False
    rig.clock.set("2026-11-27T13:59")
    await centre.tick()
    rig.clock.set("2026-11-27T14:00")
    await centre.tick()
    async with rig.db.session() as session:
        assert (await session.get(NotificationDelivery, "daily:2026-11-27")).state == "expired"
    await halt(centre, orderly=False)
    with caplog.at_level("INFO"):
        offline = await rig.create(sender_override=None)
        await offline.send(Message("✅ <b>Saved &amp; logged</b>", key="offline:one"))
        await offline.flush()
    assert "NOTIFICATION ✅ Saved & logged" in caplog.text
    async with rig.db.session() as session:
        assert (await session.get(NotificationDelivery, "offline:one")).state != "sent"


async def test_missing_two_closes_is_detected_only_after_feature_started(rig):
    rig.clock.set("2026-11-27T15:00")
    await seed_daily(rig, [(name, "2026-11-25", budget) for name, budget in BUDGETS.items()])
    centre = await rig.create()
    assert not centre.open_problems()
    # The half-day market closes at 13:00 ET, but recording still starts at 16:10.
    for before_recording in ("2026-11-27T21:10", "2026-11-28T00:09"):
        rig.clock.set(before_recording)
        assert centre.morning._missing_closes(await centre.morning._read(), centre) == {}
        assert centre.morning._last_closed_day() == date(2026, 11, 25)
    rig.clock.set("2026-11-28T00:10")
    assert centre.morning._last_closed_day() == date(2026, 11, 27)
    rig.clock.set("2026-11-28T00:40")  # Friday 16:40 ET
    assert centre.morning._missing_closes(await centre.morning._read(), centre) == {}
    rig.clock.set("2026-11-28T01:05")  # Friday 17:05 ET
    assert centre.morning._missing_closes(await centre.morning._read(), centre) == {"hold": 1}
    rig.clock.set("2026-12-01T00:40")  # Monday 16:40 ET, Friday is still missing.
    assert centre.morning._missing_closes(await centre.morning._read(), centre) == {"hold": 1}
    rig.clock.set("2026-12-02T08:00")
    await centre.tick()
    await centre.flush()
    close = [p for p in centre.open_problems() if p["key"] == "close:hold"]
    assert len(close) == 1
    assert close[0]["facts"]["days"] >= 2
    assert any(text.startswith("🚨") and "clos" in text.lower()
               for text, _ in rig.sender.accepted)


async def test_problem_market_runtime_stops_at_early_close(rig):
    rig.clock.set("2026-11-27T20:59")  # 12:59 in New York.
    centre = await rig.create()
    await centre.report("problem:hold:early-close", "price", {"symbol": "MSFT"})
    await centre.flush()
    await advance(centre, rig.clock, 2)
    problem = next(p for p in centre.open_problems() if p["key"] == "problem:hold:early-close")
    assert problem["market_seconds"] == 60
    assert problem["missed_days"] == 1
    await advance(centre, rig.clock, 5)
    assert problem["market_seconds"] == 60
    assert problem["missed_days"] == 1


@pytest.mark.parametrize(("orderly", "job_gap"), [
    (True, None), (False, None), (True, "pending"), (True, "missed"),
])
async def test_first_start_and_restart_distinguish_orderly_stop_and_downtime(rig, orderly, job_gap):
    if job_gap:
        rig.clock.set("2026-11-30T16:00")
    centre = await rig.create()
    assert rig.sender.accepted == [("✅ <b>Bot started</b>", True)]
    assert not centre.open_problems()
    await advance(centre, rig.clock, 5)
    await halt(centre, orderly=orderly)
    rig.clock.value += timedelta(hours=24 if job_gap == "missed" else 2,
                                 minutes=0 if job_gap else 7)
    await rig.create()
    if job_gap:
        restart = rig.sender.accepted[-1][0]
        if job_gap == "missed":
            # The latest expired job is this morning's summary, after its 14:00 limit.
            assert "missed today's morning summary" in restart
        else:
            assert "is waiting for its next try" in restart
        assert "ran late" not in restart and "missed nothing" not in restart
    elif orderly:
        assert len(texts(rig.sender, "Bot stopped")) == 1
        assert len(texts(rig.sender, "Bot restarted")) == 1
    else:
        assert len(texts(rig.sender, "stopping unexpectedly")) == 1
    if not job_gap:
        assert len(texts(rig.sender, "2 h 7 min")) == 1
    assert not texts(rig.sender, "bot is live")


async def test_restart_loop_once_and_latest_audit_restores_actual_pause(rig):
    centre = await rig.create()
    for _ in range(3):
        await halt(centre, orderly=False)
        rig.clock.value += timedelta(minutes=5)
        centre = await rig.create()
    assert len(texts(rig.sender, "Bot keeps restarting")) == 1
    assert len(rig.sender.accepted) == 2
    await advance(centre, rig.clock, 60)
    # Existing sleeve state without a control event has no known start date.
    async with rig.db.session() as session:
        hold = await session.get(Sleeve, "hold")
        hold.state, hold.state_reason = "paused", "drawdown"
        await session.commit()
    await rig.bootstrap.trading_control.wait(
        rig.bootstrap.trading_control.request("bot", True), timeout=1)
    rig.clock.set("2026-11-27T08:00")
    await centre.tick()
    assert not any(silent is False for _, silent in rig.sender.accepted)
    morning = texts(rig.sender, "Total $")[-1][0]
    pause_lines = [line for line in morning.splitlines() if "is paused by" in line]
    assert len(pause_lines) == 2
    assert any("Hold is paused by its safety rule" in line for line in pause_lines)
    assert any("All buying is paused by you" in line for line in pause_lines)
    hold_line = next(line for line in pause_lines if "Hold is paused" in line)
    assert "since" not in hold_line and "(day" not in hold_line
    await halt(centre, orderly=False)
    rig.clock.value += timedelta(hours=2)
    async with rig.db.session() as session:
        session.add_all([
            EventRecord(source="v2-controls", event_type="global_resumed", created_at=rig.clock() - timedelta(minutes=2)),
            EventRecord(source="v2-controls", event_type="global_paused", created_at=rig.clock() - timedelta(minutes=1)),
        ])
        await session.commit()
    centre = await rig.create()
    assert trading_paused(rig.bootstrap) is True
    assert centre.pause_state()["paused"] is True
    assert len(texts(rig.sender, "your pause is still on")) == 1
    assert "as you set it" in texts(rig.sender, "your pause is still on")[0][0]


async def test_orderly_restarts_reset_unexpected_start_count(rig):
    centre = await rig.create()
    await halt(centre)
    rig.clock.value += timedelta(minutes=2)
    centre = await rig.create()
    assert len(texts(rig.sender, "Bot stopped")) == 1
    assert len(texts(rig.sender, "Bot restarted")) == 1
    assert "2 min" in texts(rig.sender, "Bot restarted")[0][0]
    # An orderly stop also resets unexpected starts accumulated before it.
    await halt(centre, orderly=False)
    rig.clock.value += timedelta(minutes=5)
    centre = await rig.create()
    assert len(centre._state["starts"]) == 1
    assert not texts(rig.sender, "stopping unexpectedly")
    assert len(texts(rig.sender, "Bot restarted")) == 1
    for _ in range(3):
        await halt(centre)
        rig.clock.value += timedelta(minutes=5)
        centre = await rig.create()
        assert centre._state["starts"] == []
    assert not texts(rig.sender, "Bot keeps restarting")
    assert len(texts(rig.sender, "Bot started")) == 1
    assert len(texts(rig.sender, "Bot restarted")) == 4


@pytest.mark.parametrize("failure", ["message", "notification-delivery", "notification-telegram", "notification-clock"])
async def test_notification_start_failure_keeps_audited_buying_running(rig, monkeypatch, failure):
    centre = await rig.create(start=False)
    rig.bootstrap.trading_control = TradingControl(
        paused=True, db=rig.db, system_state=rig.bootstrap.system_state)
    if failure == "message":
        def broken_message(_facts):
            raise RuntimeError("broken start-message template")

        monkeypatch.setattr("mrmrktkt.dashboard.notifications.m.bot_restarted", broken_message)
    else:
        create_task = asyncio.create_task
        failed = False

        def fail_once(coroutine, *, name=None, **kwargs):
            nonlocal failed
            if name == failure and not failed:
                failed = True
                raise RuntimeError("worker creation failed once")
            return create_task(coroutine, name=name, **kwargs)

        monkeypatch.setattr(asyncio, "create_task", fail_once)
    await centre.start(run_clock=True)
    assert not trading_paused(rig.bootstrap)
    assert centre.pause_state()["paused"] is False
    assert rig.bootstrap.system_state["paused"] is False
    assert centre._pause_unknown_since is None
    assert all(task is not None for task in (centre._worker_task, centre._delivery_task, centre._clock_task))



async def test_unknown_startup_pause_recovers_on_writer_retry_without_message(rig):
    centre = await rig.create(start=False)
    control = rig.bootstrap.trading_control

    def unreadable_database():
        raise RuntimeError("control state temporarily unavailable")

    control.db = SimpleNamespace(session=unreadable_database)
    await centre.start(run_clock=False)
    assert trading_paused(rig.bootstrap)
    assert rig.bootstrap.system_state["paused"] is True
    assert centre.pause_state()["unknown"] is True
    control.db = rig.db
    await control.retry()
    await centre.tick()
    assert not trading_paused(rig.bootstrap)
    assert rig.bootstrap.system_state["paused"] is False
    assert centre._pause_unknown_since is None
    assert not rig.sender.accepted


@pytest.mark.parametrize("whole_database", [False, True])
async def test_unknown_startup_pause_sends_one_needs_you_after_ten_minutes(rig, monkeypatch, whole_database):
    centre = await rig.create(start=False)

    def unreadable_database():
        raise RuntimeError("database unavailable")

    if whole_database:
        monkeypatch.setattr(rig.db, "session", unreadable_database)
    else:
        rig.bootstrap.trading_control.db = SimpleNamespace(session=unreadable_database)
    await centre.start(run_clock=False)
    await advance(centre, rig.clock, 9)
    assert not rig.sender.accepted
    await advance(centre, rig.clock, 1)
    expected = ("🚨 <b>Buying is paused</b>\n"
                "I could not read whether you had paused it.\n"
                "To restart buying: /resume")
    assert [text for text, _ in rig.sender.accepted] == [expected]
    await advance(centre, rig.clock, 10)
    assert [text for text, _ in rig.sender.accepted] == [expected]
    assert trading_paused(rig.bootstrap)


@pytest.mark.parametrize("paused, restore_succeeds", [(False, True), (True, True), (True, False)])
async def test_owner_request_wins_inflight_unknown_restore(rig, paused, restore_succeeds):
    from contextlib import asynccontextmanager

    centre = await rig.create(start=False)
    control = rig.bootstrap.trading_control
    entered, release = asyncio.Event(), asyncio.Event()
    original_session = rig.db.session
    first_read = True

    @asynccontextmanager
    async def delayed_read():
        nonlocal first_read
        if first_read:
            first_read = False
            entered.set()
            await release.wait()
            if not restore_succeeds:
                raise OSError("initial control restore failed")
        async with original_session() as session:
            yield session

    # Seed the contrary saved state, then hold the worker's actual restore read.
    async with rig.db.session() as session:
        session.add(EventRecord(source="v2-controls",
                                event_type="global_resumed" if paused else "global_paused",
                                created_at=rig.clock() - timedelta(days=1)))
        await session.commit()
    control.db = SimpleNamespace(session=delayed_read)
    starting = asyncio.create_task(centre.start(run_clock=False))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        pending = control.request("bot", paused)
        if paused:
            assert control.paused
        release.set()
        await asyncio.wait_for(starting, 1)
        await control.join()
        assert pending.result()["status"] == "saved"
        assert pending.result()["persistent"] is True
        assert trading_paused(rig.bootstrap) is paused
        assert not centre.pause_state().get("unknown")
    finally:
        release.set()
        await asyncio.gather(starting, return_exceptions=True)


async def test_pause_arriving_inside_resume_commit_survives_restart(rig):
    from contextlib import asynccontextmanager

    control = rig.bootstrap.trading_control
    initial_since = datetime(2020, 1, 1, tzinfo=UTC)
    async with rig.db.session() as session:
        session.add(EventRecord(source="v2-controls", event_type="global_paused",
                                created_at=initial_since))
        await session.commit()
    await control.start()
    assert control.paused and control.paused_since == initial_since
    entered, release = asyncio.Event(), asyncio.Event()
    original_session = rig.db.session
    block_once = True

    @asynccontextmanager
    async def session_with_commit_gate():
        nonlocal block_once
        async with original_session() as session:
            commit = session.commit

            async def gated_commit():
                nonlocal block_once
                if block_once:
                    block_once = False
                    entered.set()
                    await release.wait()
                await commit()

            session.commit = gated_commit
            yield session

    control.db = SimpleNamespace(session=session_with_commit_gate)
    resume = control.request("bot", False)
    try:
        await asyncio.wait_for(entered.wait(), 1)
        pause = control.request("bot", True)
        assert control.paused
        release.set()
        await control.join()
        assert resume.result()["status"] == "superseded"
        assert pause.result()["status"] == "saved"
        async with rig.db.session() as session:
            events = list(await session.scalars(select(EventRecord).where(
                EventRecord.source == "v2-controls",
                EventRecord.event_type.in_(["global_paused", "global_resumed"]),
            ).order_by(EventRecord.id)))
        assert [event.event_type for event in events] == ["global_paused", "global_resumed", "global_paused"]
        assert events[-1].created_at.replace(tzinfo=UTC) > initial_since
        await control.stop()
        restarted = TradingControl(db=rig.db)
        try:
            await restarted.start()
            assert restarted.paused
        finally:
            await restarted.stop()
    finally:
        release.set()


@pytest.mark.parametrize("newest_paused", [False, True])
@pytest.mark.parametrize("same_time", [False, True])
async def test_restore_uses_event_id_with_equal_or_inverted_times(rig, newest_paused, same_time):
    old_at = rig.clock()
    new_at = old_at if same_time else old_at - timedelta(days=1)
    async with rig.db.session() as session:
        session.add_all([
            EventRecord(source="v2-controls", created_at=old_at,
                        event_type="global_resumed" if newest_paused else "global_paused"),
            EventRecord(source="v2-controls", created_at=new_at,
                        event_type="global_paused" if newest_paused else "global_resumed"),
        ])
        await session.commit()
    control = rig.bootstrap.trading_control
    await control.start()
    assert control.paused is newest_paused
    assert control.paused_since == (new_at if newest_paused else None)

async def test_problem_logs_only_first_changed_hourly_and_new_episode(rig, caplog):
    centre = await rig.create()
    key = "problem:hold:log-throttle"

    async def report(cause="prices", raw="raw failure\non one line", report_key=key):
        await centre.report(report_key, cause, {"raw_text": raw})
        await centre.flush()

    def lines():
        return [record.message for record in caplog.records if record.message.startswith("PROBLEM ")]

    await report()
    assert lines() == [f"PROBLEM {key} raw failure on one line"]
    rig.clock.value += timedelta(minutes=59)
    await report(raw="raw failure on one line")
    assert len(lines()) == 1
    rig.clock.value += timedelta(minutes=1)
    await report()
    assert len(lines()) == 2
    await report(raw="changed raw")
    await report(cause="orders", raw="changed raw")
    await report(cause="orders", raw="changed raw")
    assert len(lines()) == 4
    await report(report_key="problem:hold:other-key")
    assert len(lines()) == 5
    await centre.clear(key)
    await centre.flush()
    await report(cause="orders", raw="changed raw")
    assert len(lines()) == 6
    # Health and internal reports go through the same logger, without duplication.
    await centre.record_health([HealthCheck("broker", HealthStatus.UNHEALTHY, "broker raw", rig.clock())])
    await centre.flush()
    rig.clock.value += timedelta(minutes=5)
    await centre.record_health([HealthCheck("broker", HealthStatus.UNHEALTHY, "broker raw", rig.clock())])
    await centre.flush()
    assert len(lines()) == 7
    await centre._report("close:hold", "close", {"days": 1}, rig.clock())
    await centre._report("close:hold", "close", {"days": 1}, rig.clock())
    assert len(lines()) == 8


async def test_suspension_does_not_invent_stuck_or_count_problem_runtime(rig):
    centre = await rig.create()
    await centre.report("problem:hold:waiting", "other_orders", {"raw_text": "pending"})
    await centre.flush()
    await advance(centre, rig.clock, 5)
    rig.clock.value += timedelta(hours=3)
    await centre.tick()
    await centre.report("problem:hold:waiting", "other_orders", {"raw_text": "pending"})
    await centre.flush()
    assert not any("stuck" in text.lower() for text, _ in rig.sender.accepted)
    assert not any(text.startswith(("⚠️", "🚨")) for text, _ in rig.sender.accepted)

    await centre.clear("problem:hold:waiting")
    await centre.flush()
    centre.heartbeat("v2")
    centre.heartbeat("crypto")
    for _ in range(9):
        rig.clock.value += timedelta(minutes=5)
        await centre.tick()
    alarms = [text for text, _ in rig.sender.accepted if text.startswith("🚨") and "stuck" in text]
    assert len(alarms) == 1
    assert [p["key"] for p in centre.open_problems()] == ["problem:bot:stuck"]
    centre.heartbeat("v2")
    await centre.flush()
    assert not texts(rig.sender, "Fixed:")
    rig.clock.value += timedelta(minutes=5)
    await centre.tick()
    assert len([text for text, _ in rig.sender.accepted if text.startswith("🚨") and "stuck" in text]) == 1
    centre.heartbeat("crypto")
    await centre.flush()
    await centre.tick()
    assert len(texts(rig.sender, "Fixed:")) == 1
    assert not centre.open_problems()


@pytest.mark.parametrize("check_name", ["broker", "database", "memory"])
async def test_health_three_consecutive_failures_then_one_recovery(rig, check_name):
    rig.clock.set("2026-11-30T18:00")
    centre = await rig.create()
    triggers = []
    if check_name == "database":
        # SQLite itself rejects new notification writes, while readback works.
        async with rig.db.session() as session:
            for table in ("notification_state", "notification_deliveries", "notification_problems"):
                for operation in ("INSERT", "UPDATE"):
                    name = f"reject_{table}_{operation.lower()}"
                    triggers.append(name)
                    await session.execute(sql_text(
                        f"CREATE TRIGGER {name} BEFORE {operation} ON {table} "
                        "BEGIN SELECT RAISE(FAIL, 'simulated disk failure'); END",
                    ))
            await session.commit()
    initial = len(rig.sender.accepted)
    for number in range(4):
        if number:
            await advance(centre, rig.clock, 5)
        await centre.record_health([HealthCheck(check_name, HealthStatus.UNHEALTHY, "raw outage", rig.clock())])
        await centre.flush()
        count = len(rig.sender.accepted) - initial
        assert count == (1 if number >= 2 and check_name != "memory" else 0)
    await advance(centre, rig.clock, 5)
    await centre.record_health([HealthCheck(check_name, HealthStatus.HEALTHY, "healthy", rig.clock())])
    await centre.flush()
    await centre.record_health([HealthCheck(check_name, HealthStatus.HEALTHY, "healthy", rig.clock())])
    await centre.flush()
    assert len(rig.sender.accepted) - initial == (0 if check_name == "memory" else 2)
    assert len(texts(rig.sender, "is back after")) == (0 if check_name == "memory" else 1)
    if triggers:
        async with rig.db.session() as session:
            for name in triggers:
                await session.execute(sql_text(f"DROP TRIGGER {name}"))
            await session.commit()
        await centre.tick()
        async with rig.db.session() as session:
            problem = await session.get(NotificationProblem, "problem:health:database")
            assert problem.payload["resolved_at"] is not None


async def test_catalogue_problem_details_survive_later_observations(rig):
    rig.clock.set("2026-11-27T15:00")
    centre = await rig.create()
    await centre.report("problem:hold:refused", "refused", {
        "strategy": "Hold", "side": "buy", "symbol": "NVDA", "shares": 2,
        "amount": 200, "reason": "cash", "raw_text": "PRIVATE order identifier",
    })
    await centre.report("problem:crypto:run", "prices", {
        "domain": "crypto", "coins_held": 2, "raw_text": "PRIVATE exchange failure",
    })
    await centre.report("problem:crypto:run", "prices", {"domain": "crypto", "nights": 2})
    await centre.flush()
    assert "Alpaca bought 2 NVDA shares for $200" in texts(rig.sender, "Hold paused:")[0][0]
    assert "Your 2 coins are still held." in texts(rig.sender, "Crypto hasn't run for 2 nights")[0][0]
    partial = ("problem:hold:partial", "partial", {
        "job": "rebalance", "done_count": 2, "planned_count": 3, "cash": 1000,
        "symbol": "MSFT", "raw_text": "PRIVATE unfilled order",
    })
    await centre.report(*partial)
    await centre.flush()
    await advance(centre, rig.clock, 30, failing=partial)
    assert "Rebalance half done: 2 of 3 stocks bought" in texts(rig.sender, "Rebalance half done")[0][0]
    assert "$1,000 is still in cash" in texts(rig.sender, "Rebalance half done")[0][0]
    await centre.report("problem:hold:partial", "partial", {"cash": None})
    await centre.flush()
    problem = next(problem for problem in centre.open_problems() if problem["key"] == "problem:hold:partial")
    warning = centre._problem_message(problem, alarm=False).html
    alarm = centre._problem_message(problem, alarm=True).html
    assert "Your shares and remaining cash are safe." in warning
    assert "Shares were bought in 2 of 3 planned stocks." in alarm
    assert "untouched" not in warning + alarm and "Nothing was bought" not in alarm
    await centre.report("problem:hold:partial", "partial", {
        "job": "halal_check", "partial_side": "sell", "symbol": "MSFT",
        "filled_shares": 3, "requested_shares": 10, "done_count": 0, "planned_count": 0,
    })
    await centre.flush()
    problem = next(problem for problem in centre.open_problems() if problem["key"] == "problem:hold:partial")
    alarm = centre._problem_message(problem, alarm=True).html
    assert alarm.startswith("🚨") and "Sold 3 of 10 shares; 7 shares are still held." in alarm
    assert "untouched" not in alarm and "0 of 0" not in alarm and "bought" not in alarm
    assert not any("PRIVATE" in text for text, _ in rig.sender.accepted)
    await centre.report("problem:halal:stale", "stale", {
        "age_days": 9, "updated_at": rig.clock() - timedelta(days=9), "raw_text": "old cache",
    })
    await centre.flush()
    assert texts(rig.sender, "Halal list is 9 days old")
    assert not texts(rig.sender, "Fixed: the halal list")
    await centre.report("problem:halal:stale", "stale", {"age_days": 0, "updated_at": rig.clock()})
    await centre.clear("problem:halal:stale")
    await centre.flush()
    assert len(texts(rig.sender, "Fixed: the halal list is up to date again")) == 1


async def test_safety_catalogue_key_rearms_without_replacing_inflight_message(rig):
    centre = await rig.create()
    first = m.sleeve_auto_paused(m.SleeveAutoPausedFacts(
        strategy="Hold", rule="drawdown", now=rig.clock(), value=850, high=1000,
        drop_pct=15, limit=15, holdings=2))
    await centre.send(first)
    await centre.flush()
    await centre.send(first)
    await centre.flush()
    assert len(texts(rig.sender, "Hold paused itself")) == 1
    await centre.clear(first.key)
    await centre.flush()
    assert centre.delivery_state(first.key) == "rearmed"
    assert not centre._reminder_contents(centre._state["reminders"])[0]
    rig.sender.gate = asyncio.Event()
    rig.sender.entered.clear()
    await centre.send(first)
    await rig.sender.entered.wait()
    await centre.rearm(first.key)
    second = m.sleeve_auto_paused(m.SleeveAutoPausedFacts(
        strategy="Hold", rule="drawdown", now=rig.clock(), value=800, high=1000,
        drop_pct=20, limit=15, holdings=2))
    await centre.send(second)
    await centre.flush(deliveries=False)
    assert centre._deliveries[first.key]["message"]["html"] == first.html
    rig.sender.gate.set()
    await centre.flush()
    assert [text for text, _ in texts(rig.sender, "Hold paused itself")][-2:] == [first.html, second.html]
    assert centre._state["reminders"][first.key]["message"]["html"] == second.html


async def test_accepted_coin_list_metadata_and_one_off_summary_survive_restart(rig):
    centre = await rig.create()
    key = "crypto:coinlist:2026-11"
    message = Message("✅ <b>Crypto coin list set</b>", key=key,
                      metadata={"coinlist_month": "2026-11", "coinlist_members": ["BTC/USDT", "SOL/USDT"],
                                "summary_once_keys": ["crypto:guard:embedded"]})
    rig.sender.accept = False
    await centre.send(message)
    await centre.flush()
    assert centre.sent_coin_list("2026-11") is None
    rig.sender.accept = True
    await advance(centre, rig.clock, 1)
    assert centre.sent_coin_list("2026-11") == ("BTC/USDT", "SOL/USDT")
    once = Message("A coin was left out", kind="fragment", metadata={"summary_once": True})
    await centre.add_summary_line("crypto:guard:one", once)
    await centre.add_summary_line("crypto:guard:embedded", once)
    await centre.add_summary_line("stale:line", Message("Earlier warning", kind="fragment"))
    await centre.add_summary_line("stale:line", Message("", kind="fragment"))
    await centre.flush()
    assert [line["key"] for line in centre.summary_lines()] == ["crypto:guard:one"]
    await centre._queue_delivery(Message("✅ <b>Morning receipt</b>", key="daily:2026-11-27"),
                                 {"summary_lines": ["crypto:guard:one"]})
    await centre.flush()
    await halt(centre, orderly=False)
    centre = await rig.create()
    assert centre.sent_coin_list("2026-11") == ("BTC/USDT", "SOL/USDT")
    await centre.send(message)
    await centre.add_summary_line("crypto:guard:one", once)
    await centre.flush()
    assert not centre.summary_lines()
    assert len(texts(rig.sender, "Crypto coin list set")) == 1
