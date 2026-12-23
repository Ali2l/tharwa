"""The eight Task 4 scenarios, with isolated SQLite and no network clients."""

import asyncio
import html
import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest
from sqlalchemy import select

from mrmrktkt.core.config import HuntSleeveConfig, V2Config
from mrmrktkt.dashboard.notifications import NotificationCentre
from mrmrktkt.execution.base import BrokerOrder, BrokerUnavailableError, OrderStatus
from mrmrktkt.hunt.hunt_sleeve import HuntSleeve
from mrmrktkt.hunt.judge import JudgeResult
from mrmrktkt.hunt.schema import (
    JudgeDecision,
    Pick,
    Scenario,
    ThesisProposal,
    ThesisReview,
)
from mrmrktkt.hunt.store import ThesisStore
from mrmrktkt.sleeves.engine_v2 import V2Engine
from mrmrktkt.sleeves.execution import TERMINAL
from mrmrktkt.sleeves.ledger import SleeveLedger, make_client_order_id
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import EventRecord, Thesis, ThesisEvent
from mrmrktkt.strategy.signals import Action, Instrument

OPEN = datetime(2026, 11, 2, 16, tzinfo=UTC)  # Monday, 11:00 Eastern.


def proposal(symbols=("AAA",), *, title="Catalyst thesis", kind="enter_now",
             deadline=date(2026, 12, 1), conviction="medium"):
    scenarios = [Scenario(name="growth", description="Demand increases", picks=[
        Pick(symbol=symbol, reason="Demand beneficiary") for symbol in symbols
    ])]
    if kind == "wait_for_trigger":
        scenarios.append(Scenario(name="slowdown", description="Demand slows", picks=[
            Pick(symbol="CCC", reason="Defensive beneficiary"),
        ]))
    return ThesisProposal(kind=kind, title=title, story="A scheduled demand catalyst",
                          scenarios=scenarios, trigger="Published demand figures",
                          deadline=deadline, proven_wrong_if="Demand contracts",
                          conviction=conviction, holding_days=20, expected_gain_pct=100, max_loss_pct=5)


def decision(*proposals, reviews=()):
    return JudgeResult(True, JudgeDecision(market_view="Stable", new_theses=list(proposals),
                                          market_call={"direction": "flat", "reason": "Signals are mixed."},
                                          rank_best="", rank_worst="",
                                          reviews=list(reviews), briefing={
                                              "headline": "Markets are steady.", "mood": "calm",
                                              "moving": [], "calendar": [], "watching": [], "caveats": [],
                                          }), "scripted", 0, {}, None)


def review(thesis_id, verdict, scenario=None):
    return ThesisReview(thesis_id=thesis_id, verdict=verdict, scenario=scenario,
                        reason="New published evidence")


class FakeBroker:
    def __init__(self, clock):
        self.clock = clock
        self.positions, self.snapshots, self.prices = {}, {}, {}
        self.orders, self.attempts, self.cancelled = [], [], []
        self.fail_symbol = None
        self.partial = None

    async def get_positions(self):
        return [SimpleNamespace(symbol=symbol, quantity=quantity, instrument=Instrument.STOCK)
                for symbol, quantity in self.positions.items() if quantity]

    async def get_open_orders(self):
        return [order for order in self.snapshots.values() if order.status not in TERMINAL]

    async def get_order_by_client_order_id(self, client_order_id):
        return self.snapshots.get(client_order_id)

    async def place_order(self, order):
        self.attempts.append(order)
        if self.fail_symbol == order.symbol:
            self.fail_symbol = None
            raise BrokerUnavailableError("interrupted before broker acceptance")
        if order.client_order_id in self.snapshots:
            raise BrokerUnavailableError("422 duplicate client_order_id")
        self.orders.append(order)
        quantity, price = order.quantity, self.prices.get(order.symbol, 100.0)
        status = OrderStatus.FILLED
        if self.partial is not None and order.action == Action.BUY:
            quantity, price = self.partial
            status, self.partial = OrderStatus.PARTIALLY_FILLED, None
        self.positions[order.symbol] = self.positions.get(order.symbol, 0) + (
            quantity if order.action == Action.BUY else -quantity
        )
        result = BrokerOrder(order_id=f"broker-{len(self.orders)}", status=status,
                             filled_quantity=quantity, filled_price=price,
                             timestamp=self.clock.now, client_order_id=order.client_order_id,
                             symbol=order.symbol, side=order.action.value, quantity=order.quantity)
        self.snapshots[order.client_order_id] = result
        return result

    async def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        for order in self.snapshots.values():
            if order.order_id == order_id:
                order.status = OrderStatus.CANCELLED


class FakeJudge:
    def __init__(self):
        self.script, self.calls = [], []

    async def run(self, context, chart_fn, now):
        self.calls.append(now)
        result = self.script.pop(0) if self.script else decision()
        if isinstance(result, Exception):
            raise result
        return result


class FakeBars:
    def __init__(self, clock):
        self.clock = clock
        self.timestamps = {}
        self.prices = {}
        self.history = pd.DataFrame()
        self.completed = True
        self.daily_requests = []

    async def last_prices(self, symbols):
        return {symbol: self.prices.get(symbol, 100.0) for symbol in symbols}

    async def latest_trades(self, symbols):
        prices = await self.last_prices(symbols)
        return {symbol: (price, self.timestamps.get(symbol, self.clock.now))
                for symbol, price in prices.items()}

    async def closes(self, symbols, lookback_days):
        if not self.history.empty:
            return self.history.reindex(columns=symbols)
        return pd.DataFrame({symbol: [90.0, 95.0, 100.0] for symbol in symbols},
                            index=pd.date_range("2026-10-29", periods=3))

    async def daily_bars(self, symbols, lookback_days, *, now=None):
        self.daily_requests.append((symbols, now))
        frame = await self.closes(symbols, lookback_days)
        return (frame if self.completed else frame.iloc[:-1]), pd.DataFrame()


class FakeContext:
    def __init__(self, bars):
        self.bars, self.calls = bars, []

    async def build(self, now):
        self.calls.append(now)
        return SimpleNamespace(stock_symbols=["AAA", "BBB", "CCC"]), await self.bars.closes(
            ["AAA", "BBB", "CCC"], 90,
        )


@pytest.fixture
async def environment(tmp_path):
    db = Database(tmp_path / "hunt.db")
    await db.initialize()
    ledger, store = SleeveLedger(db), ThesisStore(db)
    await ledger.initialise({"hold": 60_000, "hunt": 25_000, "crypto": 15_000})
    clock = SimpleNamespace(now=OPEN)
    broker, bars, judge = FakeBroker(clock), FakeBars(clock), FakeJudge()
    context = FakeContext(bars)
    cfg = V2Config(enabled=True, hunt=HuntSleeveConfig(enabled=True))
    env = SimpleNamespace(db=db, ledger=ledger, store=store, clock=clock, broker=broker,
                          bars=bars, judge=judge, context=context, cfg=cfg,
                          listed=["AAA", "BBB", "CCC"], notes=[], executors=[])

    def executor():
        result = HuntSleeve(cfg, ledger, broker, bars, store, judge, context,
                           lambda: list(env.listed), env.notes.append)
        result._clock = lambda: clock.now
        result.poll_timeout = result.poll_interval = result.cancel_timeout = 0
        env.executors.append(result)
        return result

    async def drain():
        for executor in env.executors:
            if executor._notification_tasks:
                await asyncio.gather(*executor._notification_tasks)

    env.executor = executor
    env.drain = drain
    try:
        yield env
    finally:
        await drain()
        await db.close()


async def events(env, thesis_id, kind):
    async with env.db.session() as session:
        return list(await session.scalars(select(ThesisEvent).where(
            ThesisEvent.thesis_id == thesis_id, ThesisEvent.kind == kind,
        ).order_by(ThesisEvent.id)))


async def seed_holding(env, symbol, opened_at, *, deadline=date(2026, 12, 1), pending=False):
    """Seed real ledger fills and their durable thesis ownership without invoking a judge."""
    thesis_id = await env.store.create(proposal((symbol,), title=symbol, deadline=deadline),
                                       None, opened_at)
    item = env.executor()._order(thesis_id, "entry", symbol, 1, 100, "thesis entry")
    await env.store.add_event(thesis_id, "entry_plan", {"orders": [item]}, opened_at)
    await env.ledger.record_fill("hunt", symbol, "buy", 1, 100, 0,
                                 item["client_order_id"], opened_at)
    env.broker.positions[symbol] = env.broker.positions.get(symbol, 0) + 1
    await env.executor()._sync_fills()
    if not pending:
        await env.store.set_status(thesis_id, "open", "seeded fill", opened_at,
                                   opened_at=opened_at)
    return thesis_id


async def test_enter_now_persists_sizes_and_buys_with_hunt_cash(environment):
    env = environment
    # Hold positions contribute to total capital but never to hunt symbol exposure.
    await env.ledger.record_fill("hold", "AAA", "buy", 100, 100, 0, "hold-seed", OPEN)
    env.broker.positions["AAA"] = 100
    env.judge.script.append(decision(proposal()))
    report = await env.executor().cycle(OPEN, call_judge=True)
    assert report.aborted_reason is None and report.ran_judge
    record, = await env.store.open_and_waiting()
    assert record.status == "open" and record.opened_at == OPEN
    assert report.opened[0]["id"] == record.id
    order, = env.broker.orders
    assert (order.symbol, order.action, order.quantity) == ("AAA", Action.BUY, 20)
    assert order.client_order_id == make_client_order_id("hunt", "AAA", f"{record.id}-entry", 1)
    assert order.client_order_id.startswith("v2-hunt-") and len(order.client_order_id) <= 48
    assert order.stop_loss is None and order.take_profit is None
    assert await env.ledger.cash("hunt") == 23_000
    assert await env.ledger.cash("hold") == 50_000
    fill, = await events(env, record.id, "fill")
    assert {key: fill.detail[key] for key in ("symbol", "side", "shares", "average_price",
                                             "client_order_id")} == {
        "symbol": "AAA", "side": "buy", "shares": 20, "average_price": 100,
        "client_order_id": order.client_order_id,
    }


async def test_pending_entry_fill_after_cycle_start_opens_without_aborting(environment):
    env = environment
    filled_at = OPEN + timedelta(minutes=3)
    env.clock.now = filled_at
    thesis_id = await seed_holding(env, "AAA", filled_at, pending=True)

    report = await env.executor().cycle(OPEN, call_judge=False)

    record = await env.store.get(thesis_id)
    assert record.status == "open"
    assert record.opened_at == filled_at
    assert report.aborted_reason is None


async def test_hunting_multi_symbol_plan_uses_one_quote_batch(environment):
    env = environment
    env.judge.script.append(decision(proposal(("AAA", "BBB"))))
    executor, calls = env.executor(), []

    async def quotes(symbols, timeout):
        calls.append(symbols)
        assert env.broker.orders == []
        return {symbol: {"bid": 99.5, "ask": 100.5, "quote_at": datetime.now(UTC), "feed": "iex"}
                for symbol in symbols}

    executor.quote_source = quotes
    report = await executor.cycle(OPEN, call_judge=True)
    assert report.aborted_reason is None
    assert calls == [["AAA", "BBB"]]
    assert [order.symbol for order in env.broker.orders] == ["AAA", "BBB"]
    async with env.db.session() as session:
        rows = list(await session.scalars(select(EventRecord).where(
            EventRecord.source == "v2-hunt", EventRecord.event_type == "order_intent")))
    assert len(rows) == 2
    assert all(json.loads(row.content_snippet)["ref"]["usable"] for row in rows)


async def test_waiting_thesis_buys_only_the_triggered_scenarios_picks(environment):
    env = environment
    env.judge.script.append(decision(proposal(kind="wait_for_trigger")))
    first = await env.executor().cycle(OPEN, call_judge=True)
    record, = await env.store.open_and_waiting()
    assert record.status == "waiting" and first.waiting == [record.id]
    assert env.broker.orders == []
    env.judge.script.append(decision(reviews=[
        review(999, "keep"), review(record.id, "scenario_happened", "unknown"),
        review(record.id, "scenario_happened", "slowdown"),
    ]))
    second = await env.executor().cycle(OPEN, call_judge=True)
    record = await env.store.get(record.id)
    assert second.aborted_reason is None and len(second.rejected) == 2
    assert record.status == "open" and record.active_scenario == "slowdown"
    assert [(order.symbol, order.quantity) for order in env.broker.orders] == [("CCC", 20)]


async def test_close_other_cancels_waiting_idea_without_using_a_close_slot(environment):
    env = environment
    env.cfg.hunt.max_judge_closes_per_run = env.cfg.hunt.max_judge_closes_per_day = 1
    waiting = await env.store.create(proposal(kind="wait_for_trigger"), None, OPEN)
    held = await seed_holding(env, "BBB", OPEN)
    env.judge.script.append(decision(reviews=[review(waiting, "close_other"), review(held, "proven_wrong")]))

    report = await env.executor().cycle(OPEN, call_judge=True)

    assert report.aborted_reason is None and not report.rejected
    assert report.closed[0] == {"id": waiting, "title": "Catalyst thesis", "reason": "close_other", "return": None}
    assert (await env.store.get(waiting)).status == "closed"
    assert (await events(env, waiting, "review"))[0].detail["verdict"] == "close_other"
    assert not await events(env, waiting, "judge_close_reserved")
    assert len(await events(env, held, "judge_close_reserved")) == 1
    assert [(order.symbol, order.action) for order in env.broker.orders] == [("BBB", Action.SELL)]


async def test_proven_wrong_closes_early_but_discretionary_close_waits(environment):
    env = environment
    env.judge.script.append(decision(proposal(), proposal(("BBB",), title="Second")))
    await env.executor().cycle(OPEN, call_judge=True)
    first, second = await env.store.open_and_waiting()
    env.clock.now = OPEN + timedelta(days=2)
    env.judge.script.append(decision(reviews=[review(first.id, "proven_wrong"),
                                             review(second.id, "close_other")]))
    day_two = await env.executor().cycle(env.clock.now, call_judge=True)
    assert day_two.aborted_reason is None
    assert (await env.store.get(first.id)).status == "closed"
    assert (await env.store.get(second.id)).status == "open"
    assert [(r.item, r.reason) for r in day_two.rejected] == [(str(second.id), "minimum holding period")]
    assert [order.symbol for order in env.broker.orders if order.action == Action.SELL] == ["AAA"]
    env.clock.now = OPEN + timedelta(days=8)  # Six trading days, including the weekend gap.
    env.judge.script.append(decision(reviews=[review(second.id, "close_other")]))
    day_six = await env.executor().cycle(env.clock.now, call_judge=True)
    assert day_six.aborted_reason is None
    assert (await env.store.get(second.id)).status == "closed"
    assert day_six.closed[0]["reason"] == "close_other"
    assert await env.ledger.positions("hunt") == []
    waiting = await env.store.create(proposal(kind="wait_for_trigger"), None, env.clock.now)
    pending = await env.store.create(proposal(title="Never entered"), None, env.clock.now)
    env.judge.script.append(decision(reviews=[review(waiting, "proven_wrong"),
                                             review(pending, "proven_wrong")]))
    order_count = len(env.broker.orders)
    invalidated = await env.executor().cycle(env.clock.now, call_judge=True)
    assert invalidated.aborted_reason is None
    assert (await env.store.get(waiting)).status == "closed"
    assert (await env.store.get(pending)).status == "rejected"
    assert len(env.broker.orders) == order_count


async def test_missing_stock_list_blocks_new_ideas_but_manages_open_ideas(environment):
    env = environment
    env.judge.script.append(decision(proposal(deadline=date(2026, 11, 3)),
                                    proposal(("BBB", "CCC"), title="Two picks")))
    await env.executor().cycle(OPEN, call_judge=True)
    first, second = await env.store.open_and_waiting()
    env.clock.now = OPEN + timedelta(days=1)
    env.listed = []
    report = await env.executor().cycle(env.clock.now, call_judge=False)
    assert report.cause_code == "stock_list" and not report.ran_judge
    assert (await env.store.get(first.id)).status == "closed"
    assert (await env.store.get(second.id)).status == "open"
    assert {p.symbol for p in await env.ledger.positions("hunt")} == {"BBB", "CCC"}
    before = len(env.broker.orders)
    env.judge.script.extend([JudgeResult(False, None, "", 0, {}, "api_error"), RuntimeError("offline")])
    for _ in range(2):
        unavailable = await env.executor().cycle(env.clock.now, call_judge=True)
        assert unavailable.judge_error == "api_error" and unavailable.cause_code == "stock_list"
    assert len(env.broker.orders) == before
    env.judge.script.append(decision(proposal(), reviews=[review(second.id, "proven_wrong")]))
    report = await env.executor().cycle(env.clock.now, call_judge=True)
    assert report.cause_code == "stock_list"
    assert (await env.store.get(second.id)).status == "closed"
    assert await env.store.open_and_waiting() == []


@pytest.mark.parametrize("error,category,key", [
    ("api_error", "credit", "anthropic_credit"),
    ("api_error", "authentication", "anthropic_key"),
    ("no_credentials", "authentication", "anthropic_key"),
    ("api_error", "temporary", None),
    ("api_error", "other", None),
])
async def test_analyst_owner_request_lifecycle(environment, monkeypatch, error, category, key):
    from mrmrktkt.dashboard.console import add_request, list_requests
    from mrmrktkt.storage.backup import run_backup

    env, first_id = environment, None
    sleeve = env.executor()
    if error == "no_credentials":
        # The pre-existing startup request becomes the same episode used by runtime failures.
        old = await add_request(env.db, key="bot:hunt:credentials", source="bot",
                                title="Connect Hunting's AI", detail="No credentials", now=OPEN)
        first_id = old["id"]
        await run_backup(env.db, now=OPEN)
        centre = NotificationCentre(env.db, clock=lambda: OPEN,
                                    bootstrap=SimpleNamespace(config=SimpleNamespace(v2=env.cfg)))
        monkeypatch.setattr(centre, "_hunting_credentials", lambda: False)
        await centre._console_clock(OPEN)
        opened, = await list_requests(env.db)
        assert opened["id"] == first_id and opened["key"] == key
        monkeypatch.setattr(centre, "_hunting_credentials", lambda: True)
        await centre._console_clock(OPEN)
        assert (await list_requests(env.db))[0]["id"] == first_id
    for _ in range(2):
        env.judge.script.append(JudgeResult(False, None, "", 0, {}, error, category))
        report = await sleeve.cycle(OPEN, call_judge=True)
        assert report.judge_error == error and report.aborted_reason is None
        rows = await list_requests(env.db)
        if key is None:
            assert rows == []
        else:
            row, = rows
            assert (row["key"], row["source"], row["urgency"]) == (key, "bot", "urgent")
            first_id = first_id or row["id"]
            assert row["id"] == first_id
    env.judge.script.append(decision())
    recovered = await sleeve.cycle(OPEN, call_judge=True)
    assert recovered.judge_error is None and recovered.aborted_reason is None
    assert await list_requests(env.db) == []
    if key is not None:
        completed, = await list_requests(env.db, "all")
        assert (completed["id"], completed["status"], completed["done_via"]) == (first_id, "done", "auto")


async def test_restarts_resume_stored_and_partly_submitted_entries_once(environment, monkeypatch):
    env = environment
    stored_proposal = proposal(("AAA", "BBB"))
    thesis_id = await env.store.create(stored_proposal, None, OPEN)
    env.judge.script.append(decision(stored_proposal))
    env.broker.fail_symbol = "BBB"
    interrupted = await env.executor().cycle(OPEN, call_judge=True)
    assert "interrupted" in interrupted.aborted_reason
    assert interrupted.rejected
    assert [(order.symbol, order.quantity) for order in env.broker.orders] == [("AAA", 10)]
    assert (await env.store.get(thesis_id)).status == "pending_entry"
    resumed = await env.executor().cycle(OPEN, call_judge=False)
    assert resumed.aborted_reason is None
    assert (await env.store.get(thesis_id)).status == "open"
    assert [(order.symbol, order.quantity) for order in env.broker.orders] == [("AAA", 10), ("BBB", 10)]
    attempts = [o.client_order_id for o in env.broker.attempts if o.symbol == "BBB"]
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    await env.executor().cycle(OPEN, call_judge=False)
    assert len(env.broker.orders) == 2
    async with env.db.session() as session:
        assert len(list(await session.scalars(select(Thesis)))) == 1

    # A crash between the ledger commit and thesis-event commit repairs ownership.
    other_id = await env.store.create(proposal(("CCC",), title="Crash after fill"), None, OPEN)
    original_add_event = env.store.add_event
    fail_fill = True

    async def interrupted_event(thesis_id, kind, detail, at):
        nonlocal fail_fill
        if kind == "fill" and fail_fill:
            fail_fill = False
            raise RuntimeError("interrupted after ledger commit")
        await original_add_event(thesis_id, kind, detail, at)

    monkeypatch.setattr(env.store, "add_event", interrupted_event)
    failed = await env.executor().cycle(OPEN, call_judge=False)
    assert "ledger commit" in failed.aborted_reason
    repaired = await env.executor().cycle(OPEN, call_judge=False)
    assert repaired.aborted_reason is None
    assert (await env.store.get(other_id)).status == "open"
    assert len(await events(env, other_id, "fill")) == 1
    assert len([o for o in env.broker.orders if o.symbol == "CCC"]) == 1

    # A terminal partial entry owns its fill; its unfilled legs are never retried.
    partial_id = await env.store.create(proposal(("AAA", "BBB"), title="Partial"), None, OPEN)
    env.broker.partial = (3, 101)
    partial = await env.executor().cycle(OPEN, call_judge=False)
    assert partial.aborted_reason is None and partial.unfilled
    assert (await env.store.get(partial_id)).status == "open"
    partial_fills = await events(env, partial_id, "fill")
    assert [(f.detail["symbol"], f.detail["shares"], f.detail["average_price"])
            for f in partial_fills] == [("AAA", 3, 101)]
    count = len(env.broker.orders)
    await env.executor().cycle(OPEN, call_judge=False)
    assert len(env.broker.orders) == count

    # Restored sizing inputs do not revive an entry beyond its two-trading-day TTL.
    stale_id = await env.store.create(proposal(("BBB",), title="Expired pending entry"), None, OPEN)
    env.clock.now = OPEN + timedelta(days=2)
    expired = await env.executor().cycle(env.clock.now, call_judge=False)
    assert expired.aborted_reason is None
    assert (await env.store.get(stale_id)).status == "rejected"
    assert any(r.reason == "could not be sized" for r in expired.rejected)
    assert len(env.broker.orders) == count


async def test_closing_shared_symbol_sells_only_its_thesis_and_mismatch_aborts(environment):
    env = environment
    env.judge.script.append(decision(proposal(conviction="low"),
                                    proposal(title="Independent thesis", conviction="low")))
    entered = await env.executor().cycle(OPEN, call_judge=True)
    assert entered.aborted_reason is None
    first, second = await env.store.open_and_waiting()
    position, = await env.ledger.positions("hunt")
    assert position.quantity == 20
    env.judge.script.append(decision(reviews=[review(first.id, "proven_wrong")]))
    closed = await env.executor().cycle(OPEN, call_judge=True)
    assert closed.aborted_reason is None
    assert (await env.store.get(first.id)).status == "closed"
    assert (await env.store.get(second.id)).status == "open"
    position, = await env.ledger.positions("hunt")
    assert position.quantity == env.broker.positions["AAA"] == 10
    sells = [order for order in env.broker.orders if order.action == Action.SELL]
    assert len(sells) == 1 and sells[0].quantity == 10
    assert sells[0].client_order_id == make_client_order_id("hunt", "AAA", f"{first.id}-close", 0)
    # Even when broker and ledger agree, a thesis ownership difference aborts before the judge.
    await env.ledger.set_quantity("hunt", "AAA", 11, "injected ownership mismatch")
    env.broker.positions["AAA"] = 11
    count, calls = len(env.broker.orders), len(env.judge.calls)
    mismatch = await env.executor().cycle(OPEN, call_judge=True)
    assert "AAA: thesis 10, ledger 11" in mismatch.aborted_reason
    assert len(env.broker.orders) == count and len(env.judge.calls) == calls


async def test_eighth_thesis_limit_and_both_pause_modes_preserve_code_exits(environment):
    env = environment
    env.cfg.hunt.max_new_theses_per_run = 9  # This test isolates the standing position cap.
    symbols = [f"S{i}" for i in range(9)]
    env.listed = symbols
    proposals = [proposal((symbol,), title=symbol, conviction="low",
                          deadline=date(2026, 11, 3) if i == 0 else date(2026, 12, 1))
                 for i, symbol in enumerate(symbols)]
    env.judge.script.append(decision(*proposals))
    initial = await env.executor().cycle(OPEN, call_judge=True)
    assert initial.aborted_reason is None
    records = await env.store.open_and_waiting()
    assert [record.status for record in records] == ["open"] * 8 + ["pending_entry"]
    assert len(env.broker.orders) == 8
    calls = len(env.judge.calls)
    env.clock.now = OPEN + timedelta(days=1)
    await env.ledger.set_state("hunt", "paused", "test pause")
    paused = await env.executor().cycle(env.clock.now, call_judge=True)
    assert paused.aborted_reason is None and not paused.ran_judge
    assert (await env.store.get(records[0].id)).status == "closed"
    assert (await env.store.get(records[-1].id)).status == "pending_entry"
    assert len(env.broker.orders) == 9 and env.broker.orders[-1].action == Action.SELL
    await env.ledger.set_state("hunt", "active", "test resume")
    env.listed.remove("S1")
    globally_paused = env.executor()
    globally_paused.orders_allowed = lambda: False
    global_report = await globally_paused.cycle(env.clock.now, call_judge=True)
    assert global_report.aborted_reason is None and not global_report.ran_judge
    assert (await env.store.get(records[1].id)).status == "open"
    assert (await env.store.get(records[-1].id)).status == "pending_entry"
    assert len(env.judge.calls) == calls and len(env.broker.orders) == 9

    # A lower cap after restart must count a later pending thesis's recovered shares.
    partial_id = await env.store.create(proposal(("S2", "S3"), title="Recovered partial plan"),
                                       None, env.clock.now)
    planned = [{"symbol": symbol, "side": "buy", "quantity": 1, "est_price": 100,
                "reason": "thesis entry", "client_order_id": make_client_order_id(
                    "hunt", symbol, f"{partial_id}-entry", 1,
                )} for symbol in ("S2", "S3")]
    await env.store.add_event(partial_id, "entry_plan", {"orders": planned,
                             "benchmark_symbols": symbols}, env.clock.now)
    await env.ledger.record_fill("hunt", "S2", "buy", 1, 100, 0,
                                planned[0]["client_order_id"], env.clock.now)
    env.broker.positions["S2"] += 1
    env.cfg.hunt.max_open_theses = 7  # Six open theses plus the recovered partial holding.
    capped = await env.executor().cycle(env.clock.now, call_judge=False)
    assert capped.aborted_reason is None and len(env.broker.orders) == 9
    assert (await env.store.get(records[-1].id)).status == "pending_entry"
    assert (await env.store.get(partial_id)).status == "pending_entry"

    # Exercise real durable engine markers without invoking brokers or remote services.
    sequence = []

    class ScheduledHold:
        async def sell_off_list(self, now):
            sequence.append("off_list")
            return SimpleNamespace(aborted_reason=None, unfilled=[], planned=[])

        async def rebalance(self, now):
            sequence.append("hold")
            return SimpleNamespace(aborted_reason=None, unfilled=[], planned=[])

    class ScheduledHunt:
        pending_scores = True

        async def cycle(self, now, call_judge):
            sequence.append(("hunt", call_judge))
            return SimpleNamespace(ran_judge=call_judge)

        async def score_closed(self, now):
            sequence.append("score")
            return []

        async def has_pending_scores(self):
            return self.pending_scores

    scheduled = ScheduledHunt()
    bootstrap = SimpleNamespace(config=SimpleNamespace(v2=env.cfg), db=env.db,
                                sleeve_ledger=env.ledger, hold_sleeve=ScheduledHold(),
                                hunt_sleeve=scheduled, sleeve_monitor=None,
                                telegram=SimpleNamespace(paused=False))
    engine = V2Engine(bootstrap)
    late = OPEN.replace(hour=20, minute=30)
    await engine._cycle(late)
    assert sequence == ["off_list", "hold"]  # Hold gets its own pass before hunt.
    await engine._cycle(late)
    assert sequence[-1] == ("hunt", True)
    assert await engine._completed("judge_complete", "20261102-15:15", "v2-hunt")
    assert not await engine._completed("judge_complete", "20261102-10:15", "v2-hunt")
    assert not await engine._completed("judge_complete", "20261102-13:00", "v2-hunt")
    restarted = V2Engine(bootstrap)
    await restarted._cycle(late)
    assert sequence[-1] == ("hunt", False)  # No replay of old slots after restart.
    count = len(sequence)
    await restarted._cycle(late + timedelta(minutes=5))
    assert len(sequence) == count
    await restarted._cycle(late + timedelta(minutes=15))
    assert sequence[-1] == ("hunt", False) and len(sequence) == count + 1
    after_close = late.replace(hour=21, minute=11)
    await restarted._cycle(after_close)
    assert sequence.count("score") == 1
    assert not await restarted._completed("score_complete", "20261102", "v2-hunt")
    scheduled.pending_scores = False
    await V2Engine(bootstrap)._cycle(after_close + timedelta(minutes=15))
    await V2Engine(bootstrap)._cycle(after_close + timedelta(minutes=30))
    assert sequence.count("score") == 2
    assert await restarted._completed("score_complete", "20261102", "v2-hunt")
    bootstrap.telegram.paused = True
    next_day = OPEN.replace(hour=18, minute=5) + timedelta(days=1)
    await restarted._cycle(next_day)
    assert sequence[-1] == ("hunt", False) and not scheduled.orders_allowed()
    assert not await restarted._completed("judge_complete", "20261103-13:00", "v2-hunt")
    bootstrap.telegram.paused = False
    await restarted._cycle(next_day)
    assert sequence[-1] == ("hunt", True) and scheduled.orders_allowed()
    assert await restarted._completed("judge_complete", "20261103-13:00", "v2-hunt")


async def test_closed_score_matches_fill_return_and_spy_benchmark(environment):
    env = environment
    env.listed = ["AAA", "BBB"]
    env.judge.script.append(decision(proposal()))
    entered = await env.executor().cycle(OPEN, call_judge=True)
    assert entered.aborted_reason is None
    record, = await env.store.open_and_waiting()
    env.clock.now = OPEN + timedelta(days=2)
    env.broker.prices["AAA"] = env.bars.prices["AAA"] = 120
    env.judge.script.append(decision(reviews=[review(record.id, "proven_wrong")]))
    closed = await env.executor().cycle(env.clock.now, call_judge=True)
    assert closed.aborted_reason is None
    env.bars.history = pd.DataFrame({"AAA": [100.0, 120.0], "BBB": [200.0, 220.0], "SPY": [100.0, 115.0]},
                                    index=pd.to_datetime(["2026-11-02", "2026-11-04"]))
    env.bars.completed = False
    assert await env.executor().score_closed(env.clock.now) == []
    assert await env.executor().has_pending_scores()
    assert (await env.store.get(record.id)).score is None
    env.bars.completed = True
    score, = await env.executor().score_closed(env.clock.now)
    assert env.bars.daily_requests[-1] == (["SPY"], env.clock.now)
    assert not await env.executor().has_pending_scores()
    assert score["return"] == pytest.approx((20 * 120) / (20 * 100) - 1)
    assert score["benchmark_return"] == pytest.approx(0.15)
    assert score["excess"] == pytest.approx(0.05)
    assert score["days_held"] == 2 and score["scenario_happened"] is False
    assert score["position_gains"][0]["highest_gain_pct"] == pytest.approx(20)
    assert score["position_gains"][0]["close_gain_pct"] == pytest.approx(20)
    assert (await env.store.get(record.id)).score == score
    assert await env.executor().score_closed(env.clock.now) == []
    assert len(await events(env, record.id, "score")) == 1


async def test_judge_close_cap_prioritizes_longest_held_then_lowest_id(environment):
    env = environment
    env.listed = [f"S{i}" for i in range(5)]
    ids = [await seed_holding(env, symbol, OPEN - timedelta(days=age))
           for symbol, age in zip(env.listed, (0, 3, 10, 10, 1))]
    env.judge.script.append(decision(reviews=[review(i, "proven_wrong") for i in reversed(ids)]))
    result = await env.executor().cycle(OPEN, call_judge=True)
    assert result.aborted_reason is None
    assert [row["id"] for row in result.closed] == [ids[2], ids[3]]
    assert {r.item for r in result.rejected} == {str(i) for i in (ids[0], ids[1], ids[4])}
    assert {r.reason for r in result.rejected} == {"cap:judge_closes_per_run"}
    assert [row.id for row in await env.store.open_and_waiting()] == [ids[0], ids[1], ids[4]]
    await env.drain()
    assert len(env.notes) == 2
    assert {note.key for note in env.notes} == {f"hunt:idea:{identity}:closed" for identity in ids[2:4]}
    assert all("cap:" not in note.html for note in env.notes)


async def test_daily_judge_close_cap_survives_repeated_runs_and_new_sleeve(environment):
    env = environment
    env.listed = [f"S{i}" for i in range(6)]
    ids = [await seed_holding(env, symbol, OPEN) for symbol in env.listed]
    sleeve = env.executor()
    for group in (ids[:2], ids[2:4]):
        env.judge.script.append(decision(reviews=[review(i, "proven_wrong") for i in group]))
        result = await sleeve.cycle(OPEN, call_judge=True)
        assert result.aborted_reason is None and len(result.closed) == 2
    env.judge.script.append(decision(reviews=[review(i, "proven_wrong") for i in ids[4:]]))
    result = await env.executor().cycle(OPEN, call_judge=True)
    assert result.aborted_reason is None and not result.closed
    assert [(r.item, r.reason) for r in result.rejected] == [
        (str(i), "cap:judge_closes_per_day") for i in ids[4:]
    ]
    assert all([(await env.store.get(i)).status == "open" for i in ids[4:]])
    assert sum([len(await events(env, i, "judge_close_reserved")) for i in ids]) == 4
    await env.drain()
    assert all(note.key != "warn:hunt:limits" for note in env.notes)
    env.clock.now = OPEN + timedelta(days=1)
    env.judge.script.append(decision(reviews=[review(i, "proven_wrong") for i in ids[4:]]))
    result = await env.executor().cycle(env.clock.now, call_judge=True)
    assert result.aborted_reason is None and len(result.closed) == 2


async def test_new_thesis_cap_counts_valid_proposals_in_judge_order(environment):
    env = environment
    output = decision(
        proposal(("OFFLIST",), title="Invalid"),
        *(proposal(title=f"Idea {i}", kind="wait_for_trigger") for i in range(4)),
    )
    output.run_id = await env.store.record_run(OPEN, True, 0, {
        "ideas_proposed": 5, "ideas_rejected": 0, "reviews": 0,
    }, None)
    env.judge.script.append(output)
    result = await env.executor().cycle(OPEN, call_judge=True)
    assert result.aborted_reason is None
    records = await env.store.open_and_waiting()
    assert [record.proposal["title"] for record in records] == ["Idea 0", "Idea 1"]
    assert all(record.run_id == output.run_id for record in records)
    saved = (await env.store.runs())[0]
    assert (saved["ideas_proposed"], saved["ideas_opened"], saved["ideas_rejected"]) == (5, 0, 3)
    assert [(r.item, r.reason) for r in result.rejected if r.reason.startswith("cap:")] == [
        ("Idea 2", "cap:new_theses_per_run"), ("Idea 3", "cap:new_theses_per_run"),
    ]
    await env.drain()
    assert env.notes == []  # Waiting proposals and a single-day cap are command-only.


async def test_trigger_cap_enters_oldest_waiting_theses_and_defers_remainder(environment):
    env = environment
    ids = [await env.store.create(proposal((symbol,), title=symbol, kind="wait_for_trigger"),
                                  None, OPEN - timedelta(days=age))
           for symbol, age in zip(env.listed, (1, 5, 3))]
    env.judge.script.append(decision(reviews=[review(i, "scenario_happened", "growth") for i in ids]))
    result = await env.executor().cycle(OPEN, call_judge=True)
    assert result.aborted_reason is None
    assert {row["id"] for row in result.opened} == {ids[1], ids[2]}
    assert (await env.store.get(ids[0])).status == "waiting"
    assert [(r.item, r.reason) for r in result.rejected] == [(str(ids[0]), "cap:trigger_entries_per_run")]
    await env.drain()
    assert {note.key for note in env.notes} == {f"hunt:idea:{identity}:bought" for identity in ids[1:]}


async def test_cap_details_stay_in_command_and_long_legacy_titles_are_cut(environment):
    env = environment
    ids = [await seed_holding(env, "AAA", OPEN) for _ in range(13)]
    huge_title = "Untrusted title " + "X" * 5000
    # Legacy records predate title validation; their close report must remain safe.
    async with env.db.session() as session:
        for thesis_id in ids:
            record = await session.get(Thesis, thesis_id)
            record.proposal = {**record.proposal, "title": huge_title}
        await session.commit()
    env.judge.script.append(decision(proposal(title=huge_title), reviews=[
        review(thesis_id, "proven_wrong") for thesis_id in ids
    ]))
    report = await env.executor().cycle(OPEN, call_judge=True)
    assert report.aborted_reason is None
    await env.drain()
    assert len(env.notes) == 2
    assert all(note.key.endswith(":closed") for note in env.notes)
    assert all(huge_title not in note.html and "…" in note.html for note in env.notes)
    assert all(len(item.item) <= 80 for item in report.rejected)
    assert len(report.rejected) == 11 and report.rejected[-1].item == "+2 more"
    assert all(len(note.html) < 4096 for note in env.notes)
    async with env.db.session() as session:
        saved = await session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.event_type == "cap_deferred"))
    assert json.loads(saved)["counts"]["cap:judge_closes_per_run"] == 11
    assert len(json.loads(saved)["rejected"]) == 12  # 11 capped closes plus the invalid new title.


async def test_idea_receipts_escape_and_cut_titles_once_and_do_not_wait_for_sender(environment):
    env = environment
    title = '<Grid & "power"> ' + "equipment makers " * 5
    env.judge.script.append(decision(proposal(title=title)))
    sleeve = env.executor()
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def slow_sender(message):
        entered.set()
        await gate.wait()
        env.notes.append(message)

    sleeve.notify = slow_sender
    bought = await asyncio.wait_for(sleeve.cycle(OPEN, call_judge=True), timeout=2)
    assert len(bought.opened) == 1
    await entered.wait()
    assert not gate.is_set()  # The order cycle finished while sending remained blocked.
    gate.set()
    await env.drain()
    assert len(env.notes) == 1
    receipt = env.notes[0]
    assert receipt.key == f"hunt:idea:{bought.opened[0]['id']}:bought"
    assert receipt.html.startswith("✅ <b>Hunting bought a new idea for $2,000</b>")
    assert "&lt;Grid &amp;" in receipt.html and "<Grid" not in receipt.html
    assert len(html.unescape(receipt.html.splitlines()[1])) <= 60
    assert receipt.html.splitlines()[1].endswith("…")
    env.judge.script.append(decision(reviews=[review(bought.opened[0]["id"], "proven_wrong")]))
    env.broker.prices["AAA"] = 110
    closed = await sleeve.cycle(OPEN, call_judge=True)
    await env.drain()
    assert len(closed.closed) == 1 and len(env.notes) == 2
    receipt = env.notes[-1]
    assert receipt.key.endswith(":closed") and "+$200" in receipt.html
    assert "&lt;Grid &amp;" in receipt.html and "<Grid" not in receipt.html
    assert len(html.unescape(receipt.html.splitlines()[1])) <= 60
    await sleeve.cycle(OPEN, call_judge=False)
    await env.drain()
    assert len(env.notes) == 2


async def test_recovery_problem_uses_cause_code_and_pending_symbol(environment):
    env = environment
    identity = await seed_holding(env, "AAA", OPEN)
    sleeve = env.executor()
    reports, clears = [], []

    class Centre:
        async def send(self, message):
            env.notes.append(message)

        async def report(self, key, cause, facts):
            reports.append((key, cause, facts))

        async def clear(self, key):
            clears.append(key)

    sleeve.notifications = Centre()
    coid = make_client_order_id("hunt", "AAA", f"{identity}-close", 0)
    async with env.db.session() as session:
        session.add(EventRecord(source="v2-hunt", event_type="order_intent", headline=coid,
                                content_snippet=json.dumps({"symbol": "AAA", "side": "sell",
                                                           "quantity": 1, "reason": "deadline"}),
                                acted_on=False))
        await session.commit()

    async def unclear(_coid):
        raise BrokerUnavailableError("raw broker-secret order_id=123", cause_code="order_unclear")

    original = env.broker.get_order_by_client_order_id
    env.broker.get_order_by_client_order_id = unclear
    report = await sleeve.recover_pending(OPEN)
    await env.drain()
    assert report.cause_code == "order_unclear"
    assert len(reports) == 1 and reports[0][:2] == ("problem:hunt:order", "order_unclear")
    assert reports[0][2]["symbol"] == "AAA" and not env.notes
    assert clears == []
    env.broker.get_order_by_client_order_id = original
    await sleeve.recover_pending(OPEN)
    await env.drain()
    assert "problem:hunt:order" not in clears  # The pending intent is still unconfirmed.
    env.broker.snapshots[coid] = BrokerOrder(
        order_id="cancelled", status=OrderStatus.CANCELLED, filled_quantity=0,
        filled_price=0, timestamp=OPEN, client_order_id=coid, symbol="AAA", side="sell", quantity=1,
    )
    await sleeve.recover_pending(OPEN)
    await env.drain()
    assert "problem:hunt:order" in clears


async def test_recovery_probe_failures_warn_once_after_35_minutes(environment):
    env = environment
    identity = await seed_holding(env, "AAA", OPEN)
    sleeve = env.executor()
    coid = make_client_order_id("hunt", "AAA", f"{identity}-close", 0)
    async with env.db.session() as session:
        session.add(EventRecord(source="v2-hunt", event_type="order_intent", headline=coid,
                                content_snippet=json.dumps({"symbol": "AAA", "side": "sell",
                                                           "quantity": 1, "reason": "deadline"}),
                                acted_on=False))
        await session.commit()

    sent, looked_up = [], []

    async def sender(text, silent=False):
        sent.append(text)
        return True

    failure = BrokerUnavailableError("lookup failed", cause_code="order_unclear")

    async def unclear(client_id):
        looked_up.append(client_id)
        raise failure

    original = env.broker.get_order_by_client_order_id
    env.broker.get_order_by_client_order_id = unclear
    bootstrap = SimpleNamespace(config=SimpleNamespace(v2=env.cfg), db=env.db,
                                sleeve_ledger=env.ledger, broker=env.broker,
                                hold_sleeve=None, hunt_sleeve=sleeve)
    centre = NotificationCentre(env.db, sender, clock=lambda: env.clock.now, bootstrap=bootstrap)
    bootstrap.notifications = sleeve.notifications = centre
    engine = V2Engine(bootstrap)
    engine._clock = lambda: env.clock.now
    await centre.start(run_clock=False)
    try:
        for minute in range(0, 36, 5):
            env.clock.now = OPEN + timedelta(minutes=minute)
            with pytest.raises(BrokerUnavailableError) as raised:
                await engine._trading_cycle(env.clock.now)
            assert raised.value is failure
            assert engine._ranking_eligible  # The failed probe keeps the original scheduling state.
            await asyncio.gather(*tuple(engine._notification_tasks))
            centre.heartbeat("v2")
            await centre.tick()
            await centre.flush()

        warnings = [text for text in sent if "Hunting is stuck on an unfinished AAA order" in text]
        assert len(warnings) == 1
        problem, = [p for p in centre.open_problems() if p["key"] == "problem:hunt:order"]
        assert problem["cause"] == "order_unclear"
        assert problem["facts"]["symbol"] == "AAA"
        assert problem["facts"]["side"] == "sell"
        assert problem["facts"]["client_order_id"] == coid
        assert problem["failed_at_seconds"] == 35 * 60
        assert looked_up == [coid] * 8
        assert not env.broker.orders and not env.broker.cancelled
        async with env.db.session() as session:
            intent = await session.scalar(select(EventRecord).where(EventRecord.headline == coid))
            assert not intent.acted_on

        env.broker.get_order_by_client_order_id = original
        env.broker.snapshots[coid] = BrokerOrder(
            order_id="cancelled", status=OrderStatus.CANCELLED, filled_quantity=0,
            filled_price=0, timestamp=env.clock.now, client_order_id=coid,
            symbol="AAA", side="sell", quantity=1,
        )
        await engine._trading_cycle(env.clock.now)
        await asyncio.gather(*tuple(engine._notification_tasks))
        await env.drain()
        await centre.flush()
        assert not any(p["key"] == "problem:hunt:order" for p in centre.open_problems())
        assert len([text for text in sent if "Fixed: Hunting's AAA order is sorted" in text]) == 1
        assert not env.broker.orders and not env.broker.cancelled
    finally:
        await centre.stop()


async def test_zero_caps_preserve_code_exits_and_unfilled_cancellations(environment):
    env = environment
    env.cfg.hunt.max_judge_closes_per_run = env.cfg.hunt.max_judge_closes_per_day = 0
    env.listed = ["DEADLINE", "TIMELIMIT", "KEEP", "AAA", "CCC"]
    deadline_id = await seed_holding(env, "DEADLINE", OPEN, deadline=OPEN.date())
    offlist_id = await seed_holding(env, "OFFLIST", OPEN)
    time_id = await seed_holding(env, "TIMELIMIT", OPEN - timedelta(days=100))
    keep_id = await seed_holding(env, "KEEP", OPEN)
    waiting_id = await env.store.create(proposal(kind="wait_for_trigger"), None, OPEN)
    pending_id = await env.store.create(proposal(title="Never bought"), None, OPEN)
    env.judge.script.append(decision(reviews=[review(i, "proven_wrong")
                                             for i in (keep_id, waiting_id, pending_id)]))
    result = await env.executor().cycle(OPEN, call_judge=True)
    assert result.aborted_reason is None
    assert {row["id"]: row["reason"] for row in result.closed} == {
        deadline_id: "deadline", time_id: "time_limit",
        waiting_id: "proven_wrong",
    }
    assert (await env.store.get(keep_id)).status == "open"
    assert (await env.store.get(pending_id)).status == "rejected"
    assert len([order for order in env.broker.orders if order.action == Action.SELL]) == 2
    assert (await env.store.get(offlist_id)).status == "open"
    assert [(r.item, r.reason) for r in result.rejected if r.reason.startswith("cap:")] == [
        (str(keep_id), "cap:judge_closes_per_run"),
    ]
    assert not any(event["kind"] == "judge_close_reserved" for event in await env.store.events())


async def test_partially_filled_pending_entry_cannot_bypass_judge_close_cap(environment):
    env = environment
    env.cfg.hunt.max_judge_closes_per_run = 0
    thesis_id = await seed_holding(env, "AAA", OPEN, pending=True)
    env.judge.script.append(decision(reviews=[review(thesis_id, "proven_wrong")]))
    sleeve = env.executor()
    # Suppress unrelated pending-entry completion after the capped review.
    sleeve.cfg.hunt.max_open_theses = 0
    result = await sleeve.cycle(OPEN, call_judge=True)
    assert result.aborted_reason is None
    assert [(r.item, r.reason) for r in result.rejected] == [(str(thesis_id), "cap:judge_closes_per_run")]
    assert not env.broker.orders
    assert (await env.store.get(thesis_id)).status == "pending_entry"
    assert env.broker.positions["AAA"] == 1


async def test_judge_close_reservation_survives_crash_before_plan(environment, monkeypatch):
    env = environment
    env.cfg.hunt.max_judge_closes_per_day = 1
    first = await seed_holding(env, "AAA", OPEN)
    second = await seed_holding(env, "BBB", OPEN)
    sleeve = env.executor()

    async def fail_close(*args):
        raise RuntimeError("interrupted after reservation")

    monkeypatch.setattr(sleeve, "_close", fail_close)
    env.judge.script.append(decision(reviews=[review(first, "proven_wrong")]))
    failed = await sleeve.cycle(OPEN, call_judge=True)
    assert failed.aborted_reason == "interrupted after reservation"
    assert not env.broker.orders
    assert len(await events(env, first, "judge_close_reserved")) == 1
    assert [event.detail["verdict"] for event in await events(env, first, "review")] == ["proven_wrong"]
    no_judge = await env.executor().cycle(OPEN, call_judge=False)
    assert no_judge.aborted_reason is None and not no_judge.closed
    assert not env.broker.orders
    assert (await env.store.get(first)).status == "open"
    fresh_review = review(first, "proven_wrong")
    fresh_review.reason = "Fresh corroborating evidence"
    env.judge.script.append(decision(reviews=[fresh_review, review(second, "proven_wrong")]))
    recovered = await env.executor().cycle(OPEN, call_judge=True)
    assert recovered.aborted_reason is None
    assert [row["id"] for row in recovered.closed] == [first]
    assert [(r.item, r.reason) for r in recovered.rejected] == [(str(second), "cap:judge_closes_per_day")]
    assert (await env.store.get(second)).status == "open"
    assert len(await events(env, first, "judge_close_reserved")) == 1
    assert (await events(env, first, "review"))[-1].detail["reason"] == fresh_review.reason


async def test_prior_day_unplanned_reservation_requires_a_current_day_slot(environment, monkeypatch):
    env = environment
    env.cfg.hunt.max_judge_closes_per_day = 1
    first = await seed_holding(env, "AAA", OPEN)
    second = await seed_holding(env, "BBB", OPEN)
    sleeve = env.executor()

    async def fail_close(*args):
        raise RuntimeError("interrupted after reservation")

    monkeypatch.setattr(sleeve, "_close", fail_close)
    env.judge.script.append(decision(reviews=[review(first, "proven_wrong")]))
    assert (await sleeve.cycle(OPEN, call_judge=True)).aborted_reason
    env.clock.now = OPEN + timedelta(days=1)
    env.judge.script.append(decision(reviews=[review(second, "proven_wrong")]))
    current = await env.executor().cycle(env.clock.now, call_judge=True)
    assert current.aborted_reason is None
    assert [row["id"] for row in current.closed] == [second]
    assert (await env.store.get(first)).status == "open"
    env.judge.script.append(decision(reviews=[review(first, "proven_wrong")]))
    deferred = await env.executor().cycle(env.clock.now, call_judge=True)
    assert deferred.aborted_reason is None and not deferred.closed
    assert [(r.item, r.reason) for r in deferred.rejected] == [(str(first), "cap:judge_closes_per_day")]
    assert len(await events(env, first, "judge_close_reserved")) == 1


@pytest.mark.parametrize(("reserved_count", "lowered_limit"), [(1, 0), (2, 1)])
async def test_same_day_reservations_obey_lowered_daily_cap(environment, reserved_count, lowered_limit):
    env = environment
    ids = [await seed_holding(env, symbol, OPEN) for symbol in env.listed[:reserved_count]]
    for thesis_id in ids:
        assert await env.store.reserve_judge_close(
            thesis_id, review(thesis_id, "proven_wrong").model_dump(), reserved_count, OPEN,
        )
    env.cfg.hunt.max_judge_closes_per_day = lowered_limit
    env.judge.script.append(decision(reviews=[review(ids[0], "proven_wrong")]))
    result = await env.executor().cycle(OPEN, call_judge=True)
    assert result.aborted_reason is None and not result.closed
    assert [(r.item, r.reason) for r in result.rejected] == [(str(ids[0]), "cap:judge_closes_per_day")]
    assert not env.broker.orders
    assert all([(await env.store.get(thesis_id)).status == "open" for thesis_id in ids])
    assert len(await events(env, ids[0], "judge_close_reserved")) == 1
    assert len(await events(env, ids[0], "review")) == 1


@pytest.mark.parametrize("aaa,bbb,should_close", [
    (325, 83, True),   # $1,805 on $1,900 cost, exactly 5% down.
    (328, 84, False),  # $1,824, down 4% despite the large loss on BBB.
    (None, 70, False),
])
async def test_loss_limit_uses_combined_held_cost_and_requires_every_price(environment, aaa, bbb, should_close):
    env = environment
    env.cfg.hunt.max_judge_closes_per_run = env.cfg.hunt.max_judge_closes_per_day = 0
    env.bars.prices["AAA"] = env.broker.prices["AAA"] = 300
    env.judge.script.append(decision(proposal(("AAA", "BBB"))))
    sleeve = env.executor()
    opened = await sleeve.cycle(OPEN, call_judge=True)
    assert opened.opened[0]["picks"] == {"AAA": 3, "BBB": 10}
    thesis_id = opened.opened[0]["id"]

    env.clock.now += timedelta(minutes=15)
    env.bars.prices.update(AAA=aaa, BBB=bbb)
    env.bars.history = pd.DataFrame({"BBB": [bbb]})  # No daily fallback for a missing AAA.
    env.broker.prices.update(env.bars.prices)
    report = await sleeve.cycle(env.clock.now, call_judge=False)

    assert report.aborted_reason is None
    sells = [(order.symbol, order.quantity) for order in env.broker.orders if order.action == Action.SELL]
    record = await env.store.get(thesis_id)
    if not should_close:
        assert record.status == "open" and not report.closed and not sells
        return
    assert record.status == "closed" and report.closed[0]["reason"] == "loss_limit"
    assert sells == [("AAA", 3), ("BBB", 10)]
    assert not await events(env, thesis_id, "judge_close_reserved")
    plan, = await events(env, thesis_id, "close_plan")
    complete, = await events(env, thesis_id, "close_complete")
    assert plan.detail["reason"] == "loss_limit" and complete.detail["plan_id"] == plan.id


async def test_loss_limit_ignores_daily_close_for_missing_live_quote(environment):
    env = environment
    env.judge.script.append(decision(proposal(("AAA", "BBB"))))
    sleeve = env.executor()
    opened = await sleeve.cycle(OPEN, call_judge=True)
    thesis_id = opened.opened[0]["id"]

    env.clock.now += timedelta(minutes=15)
    env.bars.prices.update(AAA=None, BBB=100)
    env.bars.history = pd.DataFrame({"AAA": [80]})
    report = await sleeve.cycle(env.clock.now, call_judge=False)

    assert report.aborted_reason is None and not report.closed
    assert (await env.store.get(thesis_id)).status == "open"
    assert not any(order.action == Action.SELL for order in env.broker.orders)
    mark = (await events(env, thesis_id, "gain_mark"))[-1]
    assert mark.detail["gains"] == pytest.approx({"AAA": -20, "BBB": 0})


async def test_loss_limit_requires_a_fresh_trade_even_at_the_same_price(environment):
    env = environment
    thesis_id = await seed_holding(env, "AAA", OPEN)
    env.clock.now += timedelta(minutes=31)
    env.bars.prices["AAA"] = env.broker.prices["AAA"] = 92
    env.bars.timestamps["AAA"] = OPEN

    stale = await env.executor().cycle(env.clock.now, call_judge=False)
    assert stale.aborted_reason is None and not stale.closed and not env.broker.orders
    assert (await env.store.get(thesis_id)).status == "open"
    mark, = await events(env, thesis_id, "gain_mark")
    assert mark.detail["gains"] == pytest.approx({"AAA": -8})

    env.clock.now += timedelta(minutes=1)
    env.bars.timestamps["AAA"] = env.clock.now
    fresh = await env.executor().cycle(env.clock.now, call_judge=False)
    assert fresh.aborted_reason is None and fresh.closed[0]["reason"] == "loss_limit"
    assert (await env.store.get(thesis_id)).status == "closed"
    assert [(order.symbol, order.action) for order in env.broker.orders] == [("AAA", Action.SELL)]


@pytest.mark.parametrize("skew_seconds,should_close", [(30, True), (31, False)])
async def test_loss_limit_measures_clock_skew_at_trade_response(environment, skew_seconds, should_close):
    env = environment
    thesis_id = await seed_holding(env, "AAA", OPEN)
    env.clock.now += timedelta(minutes=15)
    env.bars.prices["AAA"] = env.broker.prices["AAA"] = 92

    async def delayed_trades(symbols):
        env.clock.now += timedelta(seconds=2)
        at = env.clock.now + timedelta(seconds=skew_seconds)
        return {symbol: (env.bars.prices[symbol], at) for symbol in symbols}

    with patch.object(env.bars, "latest_trades", side_effect=delayed_trades):
        report = await env.executor().cycle(env.clock.now, call_judge=False)

    assert report.aborted_reason is None
    record = await env.store.get(thesis_id)
    if should_close:
        assert record.status == "closed" and report.closed[0]["reason"] == "loss_limit"
        assert [(order.symbol, order.action) for order in env.broker.orders] == [("AAA", Action.SELL)]
    else:
        assert record.status == "open" and not report.closed and not env.broker.orders


@pytest.mark.parametrize("symbols", [("AAA",), ("AAA", "BBB")])
async def test_loss_limit_survives_missing_exit_price_and_rebound(environment, symbols):
    env = environment
    ids = [await seed_holding(env, symbol, OPEN) for symbol in symbols]
    env.clock.now += timedelta(minutes=15)
    env.bars.history = pd.DataFrame({"AAA": [float("nan")]})
    trades = {symbol: (90, env.clock.now) for symbol in symbols}
    with patch.object(env.bars, "latest_trades", side_effect=[trades, {}]):
        failed = await env.executor().cycle(env.clock.now, call_judge=False)

    assert failed.aborted_reason == "Missing exit prices: AAA" and not env.broker.orders
    for thesis_id in ids:
        assert (await env.store.get(thesis_id)).status == "closing"
        closing = (await events(env, thesis_id, "status"))[-1]
        assert closing.detail["to"] == "closing" and closing.detail["reason"] == "loss_limit"

    env.clock.now += timedelta(minutes=15)
    for symbol in symbols:
        env.bars.prices[symbol] = env.broker.prices[symbol] = 105
    recovered = await env.executor().cycle(env.clock.now, call_judge=False)

    assert recovered.aborted_reason is None
    assert [(row["id"], row["reason"]) for row in recovered.closed] == [(i, "loss_limit") for i in ids]
    for thesis_id in ids:
        assert (await env.store.get(thesis_id)).status == "closed"
    assert [(order.symbol, order.action, order.quantity) for order in env.broker.orders] == [
        (symbol, Action.SELL, 1) for symbol in symbols
    ]


async def test_loss_limit_ends_interrupted_entry_before_buying_remaining_leg(environment):
    env = environment
    thesis_id = await env.store.create(proposal(("AAA", "BBB")), None, OPEN)
    env.broker.fail_symbol = "BBB"
    interrupted = await env.executor().cycle(OPEN, call_judge=False)
    assert "interrupted" in interrupted.aborted_reason
    assert (await env.store.get(thesis_id)).status == "pending_entry"
    assert env.broker.positions == {"AAA": 10}

    env.clock.now += timedelta(minutes=15)
    env.bars.prices["AAA"] = env.broker.prices["AAA"] = 92
    report = await env.executor().cycle(env.clock.now, call_judge=False)
    assert report.aborted_reason is None and report.closed[0]["reason"] == "loss_limit"
    assert (await env.store.get(thesis_id)).status == "closed"
    assert [(e.detail["to"], e.detail["reason"]) for e in await events(env, thesis_id, "status")] == [
        ("open", "entry ended before exit"), ("closing", "loss_limit"), ("closed", "loss_limit"),
    ]

    env.clock.now += timedelta(minutes=15)
    assert (await env.executor().cycle(env.clock.now, call_judge=False)).aborted_reason is None
    assert [(order.symbol, order.action, order.quantity) for order in env.broker.orders] == [
        ("AAA", Action.BUY, 10), ("AAA", Action.SELL, 10),
    ]


async def test_pending_entry_rechecks_loss_limit_when_stale_trade_refreshes(environment):
    env = environment
    thesis_id = await env.store.create(proposal(("AAA", "BBB")), None, OPEN)
    env.broker.fail_symbol = "BBB"
    interrupted = await env.executor().cycle(OPEN, call_judge=False)
    assert "interrupted" in interrupted.aborted_reason
    assert (await env.store.get(thesis_id)).status == "pending_entry"
    assert env.broker.positions == {"AAA": 10}

    env.clock.now += timedelta(minutes=31)
    env.broker.prices["AAA"] = 92
    stale = {"AAA": (92, OPEN)}
    fresh = {"AAA": (92, env.clock.now)}
    # Keep the planned ten BBB shares affordable even after AAA's loss.
    entry = {**fresh, "BBB": (99, env.clock.now)}
    with patch.object(env.bars, "latest_trades", side_effect=[stale, entry, fresh]):
        report = await env.executor().cycle(env.clock.now, call_judge=False)

    assert report.aborted_reason is None
    assert [(row["id"], row["reason"]) for row in report.closed] == [(thesis_id, "loss_limit")]
    assert (await env.store.get(thesis_id)).status == "closed"
    assert [(order.symbol, order.action, order.quantity) for order in env.broker.orders] == [
        ("AAA", Action.BUY, 10), ("AAA", Action.SELL, 10),
    ]


async def test_pending_entry_defers_remaining_leg_until_held_trade_is_fresh(environment):
    env = environment
    thesis_id = await env.store.create(proposal(("AAA", "BBB")), None, OPEN)
    env.broker.fail_symbol = "BBB"
    interrupted = await env.executor().cycle(OPEN, call_judge=False)
    assert "interrupted" in interrupted.aborted_reason
    assert (await env.store.get(thesis_id)).status == "pending_entry"
    assert env.broker.positions == {"AAA": 10}

    env.clock.now += timedelta(minutes=31)
    env.bars.prices["AAA"] = 101
    env.bars.timestamps["AAA"] = OPEN
    stale = await env.executor().cycle(env.clock.now, call_judge=False)
    assert stale.aborted_reason is None and not stale.closed and not stale.fills
    assert (await env.store.get(thesis_id)).status == "pending_entry"
    assert [(order.symbol, order.action) for order in env.broker.orders] == [("AAA", Action.BUY)]

    env.clock.now += timedelta(minutes=1)
    env.bars.timestamps["AAA"] = env.clock.now
    fresh = await env.executor().cycle(env.clock.now, call_judge=False)
    assert fresh.aborted_reason is None and not fresh.closed
    assert (await env.store.get(thesis_id)).status == "open"
    assert [(order.symbol, order.action, order.quantity) for order in env.broker.orders] == [
        ("AAA", Action.BUY, 10), ("BBB", Action.BUY, 10),
    ]


async def test_old_proposal_without_loss_limit_stays_open_after_large_loss(environment):
    env = environment
    thesis_id = await seed_holding(env, "AAA", OPEN)
    async with env.db.session() as session:
        row = await session.get(Thesis, thesis_id)
        row.proposal = {key: value for key, value in row.proposal.items() if key != "max_loss_pct"}
        await session.commit()
    env.bars.prices["AAA"] = 70

    report = await env.executor().cycle(OPEN, call_judge=False)

    assert report.aborted_reason is None and not report.closed and not env.broker.orders
    assert (await env.store.get(thesis_id)).status == "open"


@pytest.mark.parametrize("verdict", ["keep", "trigger_not_yet"])
async def test_expected_gain_sells_only_reached_pick_without_minimum_or_close_caps(environment, verdict):
    from mrmrktkt.hunt.scoring import HuntReporting

    env = environment
    env.cfg.hunt.max_judge_closes_per_run = env.cfg.hunt.max_judge_closes_per_day = 0
    p = proposal(("AAA", "BBB")).model_copy(update={"expected_gain_pct": 10})
    env.judge.script.append(decision(p))
    sleeve = env.executor()
    await sleeve.cycle(OPEN, True)
    record, = await env.store.open_and_waiting()
    # Daily close observations preserve a peak even when the next run is lower.
    await sleeve.record_prices({"AAA": 125, "BBB": 105}, OPEN + timedelta(minutes=1))
    env.clock.now = OPEN + timedelta(minutes=2)
    env.bars.prices.update(AAA=112, BBB=105)
    env.broker.prices.update(AAA=113, BBB=105)
    env.judge.script.append(decision(reviews=[review(record.id, verdict)]))
    result = await sleeve.cycle(env.clock.now, True)
    assert result.aborted_reason is None
    assert (await env.store.get(record.id)).status == "open"
    assert {p.symbol for p in await env.ledger.positions("hunt")} == {"BBB"}
    assert not await events(env, record.id, "judge_close_reserved")
    plan, = await events(env, record.id, "close_plan")
    assert plan.detail["reason"] == "expected_gain_reached"
    reporting = HuntReporting(env.store, env.ledger, env.bars, list, env.cfg)
    row = await reporting.thesis(record.id)
    gains = {item["symbol"]: item for item in row["position_gains"]}
    assert gains["AAA"]["highest_gain_pct"] == pytest.approx(25)
    assert gains["AAA"]["close_gain_pct"] == pytest.approx(13)
    assert gains["BBB"]["close_gain_pct"] is None
    assert not row["target_reached"]


async def test_expected_gain_failed_run_and_missing_review_do_not_sell_and_renewal_resets_target(environment):
    from mrmrktkt.hunt.store import thesis_gain_state

    env = environment
    env.judge.script.append(decision(proposal().model_copy(update={"expected_gain_pct": 10})))
    sleeve = env.executor()
    await sleeve.cycle(OPEN, True)
    record, = await env.store.open_and_waiting()
    env.bars.prices["AAA"] = 125
    env.clock.now = OPEN + timedelta(minutes=1)
    for result in (JudgeResult(False, None, "", 0, {}, "api_error"), RuntimeError("offline"), decision()):
        env.judge.script.append(result)
        await sleeve.cycle(env.clock.now, True)
    assert len(env.broker.orders) == 1
    state = thesis_gain_state(record.proposal, await env.store.events(record.id))
    assert state["target_reached"] and state["position_gains"][0]["highest_gain_pct"] == pytest.approx(25)
    # A new target need only exceed current gains, not an earlier historical peak.
    env.bars.prices["AAA"] = 115
    env.clock.now += timedelta(minutes=1)
    bad = review(record.id, "renew").model_copy(update={"expected_gain_pct": 14})
    env.judge.script.append(decision(reviews=[bad]))
    result = await sleeve.cycle(env.clock.now, True)
    assert result.rejected and len(env.broker.orders) == 1
    renewed = review(record.id, "renew").model_copy(update={"expected_gain_pct": 20})
    env.judge.script.append(decision(reviews=[renewed]))
    await sleeve.cycle(env.clock.now, True)
    state = thesis_gain_state(record.proposal, await env.store.events(record.id))
    assert state["expected_gain_pct"] == 20 and not state["target_reached"]
    assert state["position_gains"][0]["highest_gain_pct"] == pytest.approx(25)
    assert (await env.store.get(record.id)).renewed_until_day is None
    env.judge.script.append(decision(reviews=[review(record.id, "keep")]))
    env.clock.now += timedelta(minutes=1)
    await sleeve.cycle(env.clock.now, True)
    assert len(env.broker.orders) == 1
    # Repeated gain renewals do not consume or extend the holding-duration renewal.
    env.bars.prices["AAA"] = 122
    env.judge.script.append(decision(reviews=[renewed.model_copy(update={"expected_gain_pct": 30})]))
    env.clock.now += timedelta(minutes=1)
    await sleeve.cycle(env.clock.now, True)
    state = thesis_gain_state(record.proposal, await env.store.events(record.id))
    assert state["expected_gain_pct"] == 30 and not state["target_reached"]
    assert (await env.store.get(record.id)).renewed_until_day is None
