"""The seven Task 4 execution scenarios, using isolated SQLite and no network."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import select

from mrmrktkt.core.config import HoldSleeveConfig, V2Config
from mrmrktkt.dashboard import messages
from mrmrktkt.dashboard.notifications import NotificationCentre
from mrmrktkt.data.sec_fundamentals import RoeResult
from mrmrktkt.execution.base import BrokerOrder, BrokerUnavailableError, OrderStatus
from mrmrktkt.sleeves import hold_sleeve
from mrmrktkt.sleeves.engine_v2 import V2Engine
from mrmrktkt.sleeves.execution import execute_orders, recover_orders
from mrmrktkt.sleeves.hold_sleeve import HoldSleeve, RebalanceReport
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.sleeves.rebalance import PlannedOrder
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import (
    EventRecord,
    Sleeve,
    SleevePosition,
    SleeveTransaction,
)
from mrmrktkt.strategy.signals import Action, Instrument

OPEN = datetime(2026, 11, 2, 16, tzinfo=UTC)
CLOSED = datetime(2026, 11, 1, 16, tzinfo=UTC)


class FakeBroker:
    def __init__(self):
        self.positions = {}
        self.orders = []
        self.snapshots = {}
        self.cancelled = []
        self.prices = {}
        self.partial = None
        self.fail_buy = False
        self.fail_positions = False

    async def get_positions(self):
        if self.fail_positions:
            raise BrokerUnavailableError("positions unavailable")
        return [SimpleNamespace(symbol=symbol, quantity=quantity, instrument=Instrument.STOCK)
                for symbol, quantity in self.positions.items() if quantity]

    async def get_account(self):
        return SimpleNamespace(net_liquidation=100_000)

    async def get_open_orders(self):
        return [order for order in self.snapshots.values()
                if order.status not in hold_sleeve.TERMINAL]

    async def get_order_by_client_order_id(self, client_order_id):
        return self.snapshots.get(client_order_id)

    async def place_order(self, order):
        if self.fail_buy and order.action == Action.BUY:
            self.fail_buy = False
            raise BrokerUnavailableError("interrupted first buy")
        # Model the broker's persistent client ID uniqueness across executor restarts.
        if order.client_order_id in self.snapshots:
            raise BrokerUnavailableError("422 duplicate client_order_id")
        self.orders.append(order)
        qty, price = order.quantity, self.prices.get(order.symbol, 100)
        status = OrderStatus.FILLED
        if self.partial is not None and order.action == Action.BUY:
            qty, price = self.partial
            status = OrderStatus.PARTIALLY_FILLED
            self.partial = None
        self.positions[order.symbol] = self.positions.get(order.symbol, 0) + (
            qty if order.action == Action.BUY else -qty
        )
        result = BrokerOrder(
            order_id=f"broker-{len(self.orders)}", status=status, filled_quantity=qty,
            filled_price=price, timestamp=OPEN, client_order_id=order.client_order_id,
            symbol=order.symbol, side=order.action.value, quantity=order.quantity,
        )
        self.snapshots[order.client_order_id] = result
        return result

    async def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        for order in self.snapshots.values():
            if order.order_id == order_id:
                order.status = OrderStatus.CANCELLED


class FakeBars:
    async def closes(self, symbols, lookback_days):
        return pd.DataFrame({symbol: [50.0, 75.0, 100.0] for symbol in symbols})

    async def last_prices(self, symbols):
        return dict.fromkeys(symbols, 100.0)


class FakeSec:
    async def roe(self, symbols, as_of):
        return {symbol: RoeResult(symbol, 0.25, as_of, as_of, "ok") for symbol in symbols}


@pytest.fixture
async def environment(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return OPEN if tz is not None else OPEN.replace(tzinfo=None)

    monkeypatch.setattr(hold_sleeve, "datetime", Clock)
    db = Database(tmp_path / "hold.db")
    await db.initialize()
    ledger = SleeveLedger(db)
    broker = FakeBroker()
    notes = []
    problems, cleared, fragments = [], [], []
    executors = []

    class Notifications:
        async def send(self, message):
            if not any(note.key == message.key for note in notes):
                notes.append(message)

        async def report(self, key, cause, facts):
            problems.append((key, cause, facts))

        async def clear(self, key):
            cleared.append(key)

        async def add_summary_line(self, key, message, priority=5):
            fragments.append((key, message, priority))

        def open_problems(self):
            return []

    notifications = Notifications()

    def sleeve(symbols, holdings=25):
        cfg = V2Config(hold=HoldSleeveConfig(
            holdings=holdings, momentum_lookback_days=2, momentum_skip_days=0,
        ))
        executor = HoldSleeve(cfg, ledger, broker, FakeBars(), FakeSec(),
                              lambda: [(s, 100 - i) for i, s in enumerate(symbols)],
                              notifications=notifications)
        executor.poll_timeout = 0
        executor.cancel_timeout = 0
        executors.append(executor)
        return executor

    try:
        yield SimpleNamespace(db=db, ledger=ledger, broker=broker, sleeve=sleeve, notes=notes,
                              problems=problems, cleared=cleared, fragments=fragments)
    finally:
        for executor in executors:
            await executor.flush_notifications()
        await db.close()


async def seed(env, symbol, quantity, price=100):
    await env.ledger.record_fill("hold", symbol, "buy", quantity, price, 0,
                                 f"seed-{symbol}", OPEN)
    env.broker.positions[symbol] = quantity


async def database_rows(db):
    async with db.session() as session:
        return {model.__tablename__: [tuple(row) for row in (await session.execute(
            select(model.__table__)
        )).all()] for model in (Sleeve, SleevePosition, SleeveTransaction, EventRecord)}


async def test_happy_path_buys_25_positions_with_owned_cash_and_tags(environment):
    env = environment
    await env.ledger.initialise({"hold": 60_000, "hunt": 25_000, "crypto": 15_000})
    symbols = [f"S{i:02}" for i in range(25)]
    executor = env.sleeve(symbols)
    report = await executor.rebalance(now=OPEN)
    assert report.aborted_reason is None
    assert len(await env.ledger.positions("hold")) == 25
    assert await env.ledger.cash("hold") >= 0
    assert all(order.client_order_id.startswith("v2-hold-20261102-")
               and order.quantity == int(order.quantity)
               and order.stop_loss is None and order.take_profit is None
               for order in env.broker.orders)
    assert sum(order.quantity * 100 for order in env.broker.orders) <= 60_000 * 0.99
    await executor.flush_notifications()
    receipt, = env.notes
    assert receipt.html.startswith("✅ <b>Bought 25 halal stocks for $57,500</b>")
    assert "Hold is now worth $60,000 · $2,500 left in cash" in receipt.html
    assert "All 25: /trades" in receipt.html
    assert receipt.silent and receipt.key == "hold:rebalance:2026-11"
    # Replace one holding: the old stock must be sold before its replacement is bought.
    env.broker.orders.clear()
    replacement = env.sleeve(symbols[1:] + ["NEW"])
    report = await replacement.rebalance(now=OPEN)
    assert report.aborted_reason is None
    assert [order.action for order in env.broker.orders] == [Action.SELL, Action.BUY]


@pytest.mark.parametrize("dry_run", [False, True])
async def test_fractionable_lookup_failure_uses_whole_shares_with_note(environment, dry_run):
    env = environment
    await env.ledger.initialise({"hold": 1_020})
    looked_up = []

    async def unavailable(symbols):
        looked_up.append(symbols)
        raise BrokerUnavailableError("asset metadata unavailable")

    env.broker.fractionable = unavailable
    executor = env.sleeve(["AAA"], holdings=1)
    report = await executor.rebalance(dry_run=dry_run, now=OPEN)

    assert report.aborted_reason is None
    assert looked_up == [["AAA"]]
    assert [(order.symbol, order.quantity) for order in report.planned] == [("AAA", 10.0)]
    assert any("whole-share" in note for note in report.selection.notes)
    if dry_run:
        assert env.broker.orders == []
    else:
        assert [order.quantity for order in env.broker.orders] == [10.0]
        await executor.flush_notifications()
        assert env.notes[0].html.startswith("✅ <b>Bought 1 halal stock for $1,000</b>")
        assert "only whole shares" not in env.notes[0].html  # Less than 2% remains in cash.


async def test_partial_fill_books_six_at_real_price_and_cancels_four(environment):
    env = environment
    await env.ledger.initialise({"hold": 1_020})
    env.broker.partial = (6, 101)
    report = await env.sleeve(["AAA"], holdings=1).rebalance(now=OPEN)
    assert env.broker.orders[0].quantity == 10
    position, = await env.ledger.positions("hold")
    assert (position.quantity, position.avg_cost) == (6, 101)
    assert await env.ledger.cash("hold") == 414
    assert env.broker.cancelled == ["broker-1"]
    assert report.unfilled[0]["quantity"] == 4
    assert report.fills[0]["quantity"] == 6


async def test_interrupted_run_recovers_without_duplicate_sells(environment):
    env = environment
    await env.ledger.initialise({"hold": 2_000})
    await seed(env, "OLD", 10)
    env.broker.fail_buy = True
    first = await env.sleeve(["NEW"], holdings=1).rebalance(now=OPEN)
    assert "interrupted" in first.aborted_reason
    assert [order.action for order in env.broker.orders] == [Action.SELL]
    second = await env.sleeve(["NEW"], holdings=1).rebalance(now=OPEN)
    assert second.aborted_reason is None
    assert [order.action for order in env.broker.orders] == [Action.SELL, Action.BUY]
    assert len({order.client_order_id for order in env.broker.orders}) == 2


async def test_clean_split_reconciles_but_other_quantity_difference_aborts(environment):
    env = environment
    await env.ledger.initialise({"hold": 10_000})
    await seed(env, "AAA", 10)
    env.broker.positions["AAA"] = 40
    executor = env.sleeve(["AAA"], holdings=1)
    assert await executor.reconcile() == []
    position, = await env.ledger.positions("hold")
    assert (position.quantity, position.avg_cost) == (40, 25)
    assert (await executor.rebalance(now=OPEN)).aborted_reason is None
    await env.ledger.set_quantity("hold", "AAA", 10, "scenario reset")
    env.broker.positions["AAA"] = 13
    env.broker.orders.clear()
    report = await executor.rebalance(now=OPEN)
    assert "AAA: ledger 10, broker 13" in report.aborted_reason
    assert env.broker.orders == []


async def test_closed_paused_or_unavailable_broker_never_places_orders(environment):
    env = environment
    await env.ledger.initialise({"hold": 1_000})
    executor = env.sleeve(["AAA"], holdings=1)
    assert "closed" in (await executor.rebalance(now=CLOSED)).aborted_reason
    await env.ledger.set_state("hold", "paused", "test")
    assert "paused" in (await executor.rebalance(now=OPEN)).aborted_reason
    await env.ledger.set_state("hold", "active", "test")
    env.broker.fail_positions = True
    assert "positions unavailable" in (await executor.rebalance(now=OPEN)).aborted_reason
    assert env.broker.orders == []


async def test_off_list_sells_only_the_departed_holding(environment):
    env = environment
    await env.ledger.initialise({"hold": 5_000})
    await seed(env, "KEEP", 10)
    await seed(env, "LEAVE", 10)
    report = await env.sleeve(["KEEP", "NEW"]).sell_off_list(now=OPEN)
    assert report.aborted_reason is None
    assert [(o.symbol, o.action, o.quantity) for o in env.broker.orders] == [
        ("LEAVE", Action.SELL, 10),
    ]
    assert [p.symbol for p in await env.ledger.positions("hold")] == ["KEEP"]


async def test_global_pause_sells_departed_hold_stock_without_rebalancing(environment):
    env = environment
    await env.ledger.initialise({"hold": 5_000})
    await seed(env, "KEEP", 10)
    await seed(env, "LEAVE", 10)
    executor = env.sleeve(["KEEP", "NEW"], holdings=1)
    executor.cfg.hunt.enabled = False
    pause = SimpleNamespace(paused=True)
    engine = V2Engine(SimpleNamespace(
        config=SimpleNamespace(v2=executor.cfg), sleeve_ledger=env.ledger,
        hold_sleeve=executor, db=env.db, telegram=pause,
        notifications=executor.notifications,
    ))
    engine._clock = lambda: OPEN

    async def forbidden_rebalance(**_kwargs):
        pytest.fail("A global pause must skip the monthly rebalance")

    executor.rebalance = forbidden_rebalance
    await engine._trading_cycle(OPEN)
    await asyncio.gather(*engine._notification_tasks)
    # A queued receipt describes the pause at submission, even if buying resumes.
    pause.paused = False
    await executor.flush_notifications()
    assert [(o.symbol, o.action, o.quantity) for o in env.broker.orders] == [
        ("LEAVE", Action.SELL, 10),
    ]
    assert [p.symbol for p in await env.ledger.positions("hold")] == ["KEEP"]
    assert await engine._completed("off_list_complete", "20261102")
    assert not await engine._completed("rebalance_complete", "202611")
    notice = next(n for n in env.notes if n.key.startswith("hold:rebalance_waiting:"))
    assert "A stock that leaves the halal list is still sold." in notice.html
    receipt = next(n for n in env.notes if n.key.startswith("hold:halal_sale:"))
    assert "The bot is paused. This halal sale is the exception." in receipt.html


@pytest.mark.parametrize("blocker", ["shutdown", "disabled"])
@pytest.mark.parametrize("during_lookup", [False, True])
async def test_halal_exception_rechecks_shutdown_and_enabled(environment, blocker, during_lookup):
    env = environment
    await env.ledger.initialise({"hold": 2_000})
    await seed(env, "LEAVE", 10)
    executor = env.sleeve(["NEW"], holdings=1)
    engine = V2Engine(SimpleNamespace(
        config=SimpleNamespace(v2=executor.cfg), hold_sleeve=executor,
        telegram=SimpleNamespace(paused=True),
    ))

    def block():
        if blocker == "shutdown":
            engine.request_shutdown()
        else:
            executor.cfg.hold.enabled = False

    if during_lookup:
        lookup = env.broker.get_order_by_client_order_id

        async def interrupted_lookup(client_order_id):
            block()
            return await lookup(client_order_id)

        env.broker.get_order_by_client_order_id = interrupted_lookup
    else:
        block()
    report = await executor.sell_off_list(now=OPEN)
    assert report.cause_code == "off"
    assert env.broker.orders == []
    assert [(p.symbol, p.quantity) for p in await env.ledger.positions("hold")] == [("LEAVE", 10)]


@pytest.mark.parametrize("side,reason,daily", [
    ("buy", "exit_off_list", True), ("sell", "trim", True),
    ("sell", "exit_rank", True), ("sell", "exit_off_list", False),
])
async def test_global_pause_exception_is_only_a_daily_halal_sale(environment, side, reason, daily):
    env = environment
    await env.ledger.initialise({"hold": 2_000})
    await seed(env, "OLD", 10)
    executor = env.sleeve(["NEW"], holdings=1)
    executor.orders_allowed = lambda: False
    executor.globally_paused = lambda: True
    with pytest.raises(BrokerUnavailableError, match="Order placement paused"):
        await executor._submit(PlannedOrder("OLD", side, 10, 100, reason),
                               RebalanceReport("20261102", False), daily)
    assert env.broker.orders == []


@pytest.mark.parametrize("daily", [False, True])
async def test_hold_only_pause_still_allows_sales_but_no_buys(environment, daily):
    env = environment
    await env.ledger.initialise({"hold": 2_000})
    await seed(env, "OLD", 10)
    await env.ledger.set_state("hold", "paused", "manual")
    executor = env.sleeve(["NEW"], holdings=1)
    report = await (executor.sell_off_list(now=OPEN) if daily else executor.rebalance(now=OPEN))
    assert report.aborted_reason is None
    assert [(o.symbol, o.action, o.quantity) for o in env.broker.orders] == [("OLD", Action.SELL, 10)]
    assert await env.ledger.positions("hold") == []


async def test_paused_partial_halal_sale_receipt_survives_notification_restart(environment):
    env = environment
    await env.ledger.initialise({"hold": 2_000})
    await seed(env, "OLD", 10)
    executor = env.sleeve(["NEW"], holdings=1)
    executor.orders_allowed = lambda: False
    executor.globally_paused = lambda: True
    clock, sent = [OPEN], []

    async def sender(text, silent=False):
        sent.append(text)
        return True

    centre = NotificationCentre(env.db, sender, clock=lambda: clock[0])
    await centre.start(run_clock=False)
    executor.notifications = centre
    place_order = env.broker.place_order

    async def partial_sale(order):
        result = await place_order(order)
        env.broker.positions[order.symbol] += 7
        result.filled_quantity, result.status = 3, OrderStatus.PARTIALLY_FILLED
        return result

    env.broker.place_order = partial_sale
    try:
        report = await executor.sell_off_list(now=OPEN)
        await executor.flush_notifications()
        await centre.flush()
        assert report.unfilled[0]["quantity"] == 7
        problem = next(p for p in centre.open_problems() if p["key"] == "problem:hold:partial")
        assert problem["facts"]["job"] == "halal_check"
        assert problem["facts"]["globally_paused"] is True
        for _ in range(6):
            clock[0] += timedelta(minutes=5)
            await centre.report(problem["key"], "partial", problem["facts"])
            await centre.flush()
        receipt = next(text for text in sent if "Sold 3 of 10 OLD shares" in text)
        assert "The bot is paused. This halal sale is the exception." in receipt
        await centre.stop()

        # The next trading day sells the remainder using the saved pause context.
        clock[0] = OPEN + timedelta(days=1)
        centre = NotificationCentre(env.db, sender, clock=lambda: clock[0])
        await centre.start(run_clock=False)
        executor.notifications = centre
        executor._clock = lambda: clock[0]
        executor.orders_allowed = lambda: True
        executor.globally_paused = lambda: False
        env.broker.place_order = place_order
        report = await executor.sell_off_list(now=clock[0])
        await executor.flush_notifications()
        await centre.flush()
        assert report.aborted_reason is None
        receipt = next(text for text in sent if "Fixed: last 7 shares of OLD sold" in text)
        assert "The earlier halal sale was the exception while the bot was paused." in receipt
        assert "The bot is paused." not in receipt
        assert await env.ledger.positions("hold") == []
    finally:
        await executor.flush_notifications()
        await centre.stop()


async def test_dry_run_places_no_orders_and_writes_nothing(environment):
    env = environment
    executor = env.sleeve(["AAA"], holdings=1)
    before = await database_rows(env.db)
    report = await executor.rebalance(dry_run=True, now=CLOSED)
    assert report.aborted_reason is None
    assert report.value_before == 60_000
    assert any("hypothetical" in note for note in report.selection.notes)
    assert before == await database_rows(env.db)
    await env.ledger.initialise({"hold": 10_000})
    await seed(env, "AAA", 10)
    env.broker.positions["AAA"] = 40
    before = await database_rows(env.db)
    report = await executor.rebalance(dry_run=True, now=CLOSED)
    assert report.aborted_reason is None
    assert report.planned
    assert before == await database_rows(env.db)
    assert env.broker.orders == []
    assert env.broker.cancelled == []
    assert env.notes == []


@pytest.fixture
def quote_clock(monkeypatch):
    from mrmrktkt.sleeves import execution

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return OPEN

    monkeypatch.setattr(execution, "datetime", Clock)
    return {"bid": 99.5, "ask": 100.5, "quote_at": OPEN.isoformat(), "feed": "iex"}


async def cost_intents(env):
    async with env.db.session() as session:
        return [json.loads(row.content_snippet) for row in await session.scalars(select(EventRecord).where(
            EventRecord.source == "v2-hold", EventRecord.event_type == "order_intent",
        ).order_by(EventRecord.id))]


@pytest.mark.parametrize("partial", [False, True])
async def test_quote_ref_is_durable_before_submission_and_final_cost_uses_actual_fill(
        environment, quote_clock, partial):
    env = environment
    await env.ledger.initialise({"hold": 2_000, "hunt": 0, "crypto": 0})
    checks, requests = [], []
    original = env.broker.place_order
    ref = {"bid": 99.5, "ask": 100.5, "mid": 100.0, "last": None,
           "quote_at": OPEN.isoformat(), "taken_at": OPEN.isoformat(), "age_seconds": 0,
           "feed": "iex", "usable": True, "reason": None}

    async def quotes(symbols, timeout):
        requests.append((symbols, timeout))
        return {"AAA": quote_clock}

    async def submit(order):
        payload, = await cost_intents(env)
        assert payload["ref"] == ref
        assert "order_id" not in payload and "cost" not in payload
        checks.append("durable")
        return await original(order)

    env.broker.place_order = submit
    env.broker.prices["AAA"] = 101
    if partial:
        env.broker.partial = (6, 101)
    await execute_orders(env.broker, env.ledger, "hold", [PlannedOrder("AAA", "buy", 10, 100, "test")],
                         "cost", poll_seconds=0, wait_seconds=0, order_guard=lambda: None,
                         quote_source=quotes)
    payload, = await cost_intents(env)
    assert payload == {
        "symbol": "AAA", "side": "buy", "quantity": 10, "reason": "test", "ref": ref,
        "order_id": "broker-1", "filled_quantity": 6 if partial else 10, "filled_price": 101,
        "status": str(OrderStatus.CANCELLED if partial else OrderStatus.FILLED),
        "cost": {"spread_bps": 100.0, "cost_vs_mid_bps": 100.0,
                 "cost_vs_mid_usd": 6.0 if partial else 10.0, "beyond_quote_bps": 50.0,
                 "expected_real_cost_bps": 50.0},
    }
    assert requests == [(["AAA"], 3)] and checks == ["durable"]
    assert await env.ledger.cash("hold") == 2_000 - (6 if partial else 10) * 101


@pytest.mark.parametrize("response", ["raises", "timeout", "timeout_cleanup", "empty", "partial", "malformed"])
async def test_optional_quote_failure_preserves_broker_call_order_and_booking(
        environment, quote_clock, response):
    env = environment
    await env.ledger.initialise({"hold": 2_000, "hunt": 0, "crypto": 0})
    trace, requests = [], []
    release_cleanup, cleaned_up = asyncio.Event(), asyncio.Event()
    original_place, original_lookup = env.broker.place_order, env.broker.get_order_by_client_order_id

    async def place(order):
        trace.append(("place", order.symbol, order.action, order.quantity))
        return await original_place(order)

    async def lookup(coid):
        trace.append(("lookup", coid.split("-")[-1]))
        return await original_lookup(coid)

    async def quotes(symbols, timeout):
        requests.append(symbols)
        if response == "raises":
            raise RuntimeError("offline fake")
        if response in ("timeout", "timeout_cleanup"):
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                if response == "timeout_cleanup":
                    await release_cleanup.wait()
                    cleaned_up.set()
                raise
        return ({"AAA": quote_clock} if response == "partial" else
                {"AAA": {"bid": object()}, "BBB": object()} if response == "malformed" else {})

    env.broker.place_order, env.broker.get_order_by_client_order_id = place, lookup
    orders = [PlannedOrder("AAA", "buy", 1, 100, "test"), PlannedOrder("BBB", "buy", 2, 100, "test")]
    await execute_orders(env.broker, env.ledger, "hold", orders, "before", poll_seconds=0,
                         wait_seconds=0, order_guard=lambda: None)
    expected, trace[:] = trace[:], []
    cash_before = await env.ledger.cash("hold")
    await asyncio.wait_for(execute_orders(
        env.broker, env.ledger, "hold", orders, "after", poll_seconds=0,
        wait_seconds=0, order_guard=lambda: None, quote_source=quotes, quote_timeout=0.01,
    ), timeout=1)
    if response == "timeout_cleanup":
        assert not cleaned_up.is_set()  # Cleanup did not hold up either submission.
        release_cleanup.set()
        await asyncio.wait_for(cleaned_up.wait(), timeout=1)
    assert trace == expected
    assert requests == [["AAA", "BBB"]]
    assert cash_before - await env.ledger.cash("hold") == 300
    assert [(p.symbol, p.quantity) for p in await env.ledger.positions("hold")] == [("AAA", 2), ("BBB", 4)]
    payloads = (await cost_intents(env))[2:]
    assert payloads[1]["ref"]["reason"] == "no_quote"
    if response == "partial":
        assert payloads[0]["ref"]["usable"] is True
    else:
        assert all(value is None for value in payloads[0]["cost"].values())


async def test_quote_failure_logs_only_category_and_still_sends_orders(environment, caplog):
    env = environment
    await env.ledger.initialise({"hold": 2_000, "hunt": 0, "crypto": 0})
    secret = "SENTINEL_QUOTE_HEADER_SECRET"
    trace = []
    original_place, original_lookup = env.broker.place_order, env.broker.get_order_by_client_order_id

    async def place(order):
        trace.append(("place", order.symbol, order.action, order.quantity))
        return await original_place(order)

    async def lookup(coid):
        trace.append(("lookup", coid.split("-")[-1]))
        return await original_lookup(coid)

    async def quotes(symbols, timeout):
        error = RuntimeError(f"quote header: {secret}")
        error.response = SimpleNamespace(status_code=401)
        raise error from ValueError(f"transport cause: {secret}")

    env.broker.place_order, env.broker.get_order_by_client_order_id = place, lookup
    orders = [PlannedOrder("AAA", "buy", 1, 100, "test"), PlannedOrder("BBB", "buy", 2, 100, "test")]
    await execute_orders(env.broker, env.ledger, "hold", orders, "before", poll_seconds=0,
                         wait_seconds=0, order_guard=lambda: None)
    expected, trace[:] = trace[:], []
    cash_before = await env.ledger.cash("hold")
    await execute_orders(env.broker, env.ledger, "hold", orders, "after", poll_seconds=0,
                         wait_seconds=0, order_guard=lambda: None, quote_source=quotes)

    assert trace == expected
    assert cash_before - await env.ledger.cash("hold") == 300
    assert [(p.symbol, p.quantity) for p in await env.ledger.positions("hold")] == [("AAA", 2), ("BBB", 4)]
    failures = [record for record in caplog.records if record.name == "mrmrktkt.sleeves.execution"]
    assert [record.getMessage() for record in failures] == [
        "Stock quote observation unavailable (RuntimeError, HTTP 401)",
    ]
    formatter = logging.Formatter()
    for record in caplog.records:
        assert secret not in str(record.msg)
        assert secret not in str(record.args)
        assert secret not in record.getMessage()
        assert secret not in (record.exc_text or "")
        assert secret not in formatter.format(record)
        if record.exc_info:
            assert secret not in formatter.formatException(record.exc_info)
    assert all(record.exc_info is None for record in failures)


@pytest.mark.parametrize(("bid", "ask", "age", "reason"), [
    (99.5, 100.5, 60, None), (99.5, 100.5, 61, "stale_quote"),
    (101, 99, 0, "invalid_quote"), (0, 101, 0, "invalid_quote"),
    (99, 0, 0, "invalid_quote"), (144.92, 162.75, 0, "wide_quote"),
])
async def test_bad_quotes_are_kept_for_audit_without_cost(environment, quote_clock, bid, ask, age, reason):
    env = environment
    await env.ledger.initialise({"hold": 1_000, "hunt": 0, "crypto": 0})

    async def quotes(symbols, timeout):
        return {"AAA": {**quote_clock, "bid": bid, "ask": ask,
                        "quote_at": (OPEN - timedelta(seconds=age)).isoformat()}}

    await execute_orders(env.broker, env.ledger, "hold", [PlannedOrder("AAA", "buy", 1, 100, "test")],
                         "badquote", poll_seconds=0, wait_seconds=0, order_guard=lambda: None,
                         quote_source=quotes)
    payload, = await cost_intents(env)
    assert payload["ref"]["bid"] == bid and payload["ref"]["ask"] == ask
    usable = reason is None
    assert payload["ref"]["usable"] is usable
    assert payload["ref"]["reason"] == reason
    assert payload["ref"]["age_seconds"] == age
    assert (payload["cost"]["spread_bps"] is not None) is usable
    if not usable:
        assert all(value is None for value in payload["cost"].values())
    order, = env.broker.orders
    assert (order.symbol, order.action, order.quantity) == ("AAA", Action.BUY, 1)
    assert (payload["filled_quantity"], payload["filled_price"], payload["status"]) == (
        1, 100, str(OrderStatus.FILLED))
    assert await env.ledger.cash("hold") == 900
    assert [(p.symbol, p.quantity, p.avg_cost) for p in await env.ledger.positions("hold")] == [
        ("AAA", 1, 100)]


async def test_recovered_and_retried_intent_retains_original_quote(environment, quote_clock):
    env = environment
    await env.ledger.initialise({"hold": 1_000, "hunt": 0, "crypto": 0})
    calls = []

    async def quotes(symbols, timeout):
        calls.append(symbols)
        return {"AAA": quote_clock}

    orders = [PlannedOrder("AAA", "buy", 1, 100, "test")]
    env.broker.fail_buy = True
    with pytest.raises(BrokerUnavailableError):
        await execute_orders(env.broker, env.ledger, "hold", orders, "retry", poll_seconds=0,
                             wait_seconds=0, order_guard=lambda: None, quote_source=quotes)
    ref = (await cost_intents(env))[0]["ref"]
    await recover_orders(env.broker, env.ledger, "hold", poll_seconds=0, wait_seconds=0)
    await execute_orders(env.broker, env.ledger, "hold", orders, "retry", poll_seconds=0,
                         wait_seconds=0, order_guard=lambda: None, quote_source=quotes)
    # Recover a completed broker fill from the same retained intent after a simulated crash.
    async with env.db.session() as session:
        row = await session.scalar(select(EventRecord).where(EventRecord.event_type == "order_intent"))
        row.acted_on = False
        await session.commit()
    await recover_orders(env.broker, env.ledger, "hold", poll_seconds=0, wait_seconds=0)
    assert calls == [["AAA"]]
    assert (await cost_intents(env))[0]["ref"] == ref
    assert len(env.broker.orders) == 1 and await env.ledger.cash("hold") == 900


async def test_mixed_retry_and_new_plan_fetches_before_first_submission(environment, quote_clock):
    env = environment
    await env.ledger.initialise({"hold": 1_000, "hunt": 0, "crypto": 0})
    trace = []

    async def quotes(symbols, timeout):
        trace.append(("quotes", symbols))
        return dict.fromkeys(symbols, quote_clock)

    orders = [PlannedOrder("AAA", "buy", 1, 100, "test"), PlannedOrder("BBB", "buy", 1, 100, "test")]
    env.broker.fail_buy = True
    with pytest.raises(BrokerUnavailableError):
        await execute_orders(env.broker, env.ledger, "hold", orders[:1], "mixed", poll_seconds=0,
                             wait_seconds=0, order_guard=lambda: None, quote_source=quotes)
    original_ref = (await cost_intents(env))[0]["ref"]
    trace.clear()
    place = env.broker.place_order

    async def submit(order):
        trace.append(("submit", order.symbol))
        return await place(order)

    env.broker.place_order = submit
    await execute_orders(env.broker, env.ledger, "hold", orders, "mixed", poll_seconds=0,
                         wait_seconds=0, order_guard=lambda: None, quote_source=quotes)
    assert trace == [("quotes", ["AAA", "BBB"]), ("submit", "AAA"), ("submit", "BBB")]
    assert (await cost_intents(env))[0]["ref"] == original_ref


@pytest.mark.parametrize("blocker", ["pause", "shutdown", "cancel"])
async def test_guard_and_cancellation_still_stop_orders_after_quote_wait(environment, quote_clock, blocker):
    env = environment
    await env.ledger.initialise({"hold": 1_000, "hunt": 0, "crypto": 0})
    executor = env.sleeve(["AAA"], holdings=1)

    async def quotes(symbols, timeout):
        if blocker == "pause":
            executor.orders_allowed = lambda: False
        elif blocker == "shutdown":
            executor.running = lambda: False
        else:
            asyncio.current_task().get_loop().call_soon(owner.cancel)
            await asyncio.sleep(60)
        return {"AAA": quote_clock}

    executor.quote_source = quotes
    owner = asyncio.create_task(executor.rebalance(now=OPEN))
    if blocker == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await owner
    else:
        assert (await owner).aborted_reason == "Order placement paused"
    assert env.broker.orders == [] and await env.ledger.cash("hold") == 1_000


async def test_hold_batches_sell_and_resized_buys_once_but_dry_run_is_offline(environment, quote_clock):
    env = environment
    await env.ledger.initialise({"hold": 2_000, "hunt": 0, "crypto": 0})
    await seed(env, "OLD", 5)
    executor = env.sleeve(["AAA", "BBB"], holdings=2)
    requests = []

    async def quotes(symbols, timeout):
        assert env.broker.orders == []
        requests.append(symbols)
        return dict.fromkeys(symbols, quote_clock)

    executor.quote_source = quotes
    assert (await executor.rebalance(dry_run=True, now=CLOSED)).aborted_reason is None
    assert requests == []
    assert (await executor.rebalance(now=OPEN)).aborted_reason is None
    assert len(requests) == 1 and set(requests[0]) == {"OLD", "AAA", "BBB"}
    assert [(o.symbol, o.action) for o in env.broker.orders] == [
        ("OLD", Action.SELL), ("AAA", Action.BUY), ("BBB", Action.BUY),
    ]
    assert all(row["ref"]["usable"] for row in await cost_intents(env))


async def test_shared_stock_reconciles_sum_and_hold_sells_only_owned_shares(environment):
    env = environment
    await env.ledger.initialise({"hold": 5_000, "hunt": 5_000})
    await seed(env, "SHARED", 10)
    await env.ledger.record_fill("hunt", "SHARED", "buy", 7, 100, 0, "hunt-seed", OPEN)
    env.broker.positions["SHARED"] = 17
    executor = env.sleeve(["NEW"], holdings=1)
    assert await executor.reconcile() == []
    report = await executor.rebalance(now=OPEN)
    assert report.aborted_reason is None
    assert [(o.symbol, o.quantity) for o in env.broker.orders if o.action == Action.SELL] == [
        ("SHARED", 10),
    ]
    assert env.broker.positions["SHARED"] == 7
    assert [(p.symbol, p.quantity) for p in await env.ledger.positions("hunt")] == [("SHARED", 7)]
    assert await executor.reconcile() == []


@pytest.mark.parametrize("off_list", [False, True])
async def test_sale_receipt_uses_cost_before_holding_is_deleted(environment, off_list):
    env = environment
    await env.ledger.initialise({"hold": 2_000})
    await seed(env, "OLD", 10, price=80)
    executor = env.sleeve(["NEW"], holdings=1)
    report = await (executor.sell_off_list(now=OPEN) if off_list else executor.rebalance(now=OPEN))
    await executor.flush_notifications()

    assert report.aborted_reason is None
    assert not any(p.symbol == "OLD" for p in await env.ledger.positions("hold"))
    receipt, = env.notes
    assert "+$200 (+25.0%) vs what they cost" in receipt.html
    if off_list:
        assert receipt.html.startswith("✅ <b>Sold OLD: it left the halal list</b>")
        assert receipt.key == "hold:halal_sale:OLD:2026-11-02"
        assert not receipt.silent
    else:
        assert receipt.html.startswith("✅ <b>Monthly rebalance: 1 stock sold, 1 bought</b>")
        assert receipt.silent


@pytest.mark.parametrize("cause", ["halal_list", "price", "mismatch", "other_orders", "partial"])
async def test_failure_reports_structured_cause_and_success_clears(environment, cause):
    env = environment
    await env.ledger.initialise({"hold": 2_000})
    executor = env.sleeve(["AAA"], holdings=1)
    if cause == "halal_list":
        executor.halal_list_fn = list
    elif cause == "price":
        class MissingBars(FakeBars):
            async def closes(self, symbols, lookback_days):
                return pd.DataFrame({"AAA": [float("nan")]})

            async def last_prices(self, symbols):
                return {}
        await seed(env, "AAA", 10)
        executor.bars = MissingBars()
    elif cause == "mismatch":
        await seed(env, "AAA", 10)
        env.broker.positions["AAA"] = 13
    elif cause == "other_orders":
        env.broker.snapshots["manual"] = BrokerOrder(
            order_id="owner-order", client_order_id="manual", symbol="MSFT", side="buy",
            quantity=1, status=OrderStatus.SUBMITTED,
        )
    else:
        env.broker.partial = (6, 101)
    report = await executor.rebalance(now=OPEN)
    await executor.flush_notifications()
    assert report.cause_code == cause
    key = "problem:stocks:mismatch" if cause == "mismatch" else f"problem:hold:{cause}"
    observed_key, observed_cause, facts = env.problems[-1]
    assert (observed_key, observed_cause) == (key, cause)
    assert facts["domain"] == "hold" and facts["job"] == "rebalance"
    assert env.notes == []
    if cause == "mismatch":
        assert facts["mismatches"] == [{"symbol": "AAA", "recorded": 10, "alpaca": 13}]
        env.broker.positions["AAA"] = 10
    elif cause == "other_orders":
        assert facts["other_symbols"] == ["MSFT"]
        env.broker.snapshots.clear()
    elif cause == "price":
        assert facts["symbol"] == "AAA"
        executor.bars = FakeBars()
    elif cause == "halal_list":
        executor.halal_list_fn = lambda: [("AAA", 100)]
    else:
        # A terminal partial is not retried with a different order identity today.
        return
    before = len(env.cleared)
    await executor.rebalance(now=OPEN)
    await executor.flush_notifications()
    assert key in env.cleared[before:]


async def test_message_builder_failure_does_not_change_rebalance(environment, monkeypatch):
    env = environment
    await env.ledger.initialise({"hold": 1_020})
    executor = env.sleeve(["AAA"], holdings=1)

    def broken(_):
        raise RuntimeError("formatting broke")

    monkeypatch.setattr(messages, "hold_rebalance_report", broken)
    report = await executor.rebalance(now=OPEN)
    await executor.flush_notifications()
    assert report.aborted_reason is None
    assert [(o.symbol, o.quantity) for o in env.broker.orders] == [("AAA", 10)]
    assert await env.ledger.cash("hold") == 20
    assert env.notes == []
