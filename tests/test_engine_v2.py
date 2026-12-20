"""First-launch notifications preserve account setup and durable launch state."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from mrmrktkt.core.config import V2Config
from mrmrktkt.core.scheduler import ET
from mrmrktkt.dashboard import messages
from mrmrktkt.execution.base import OrderStatus
from mrmrktkt.sleeves.engine_v2 import V2Engine
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.storage.database import Database
from mrmrktkt.strategy.signals import Action, Instrument


@pytest.mark.parametrize("initialised,broken_builder", [(False, False), (True, False), (False, True)])
async def test_launch_announces_once_only_for_real_initialisation(tmp_path, monkeypatch,
                                                                initialised, broken_builder):
    now = datetime(2026, 11, 25, 16, tzinfo=UTC)
    sent, cleared, reports, placed = [], [], [], []

    class Centre:
        def open_problems(self):
            return []

        async def send(self, message):
            sent.append(message)

        async def clear(self, key):
            cleared.append(key)

        async def report(self, key, cause, facts):
            reports.append((key, cause, facts))

    class Broker:
        def __init__(self):
            self.positions = [] if initialised else [SimpleNamespace(
                symbol="OLD", quantity=2, instrument=Instrument.STOCK, market_value=200)]

        async def get_positions(self):
            return list(self.positions)

        async def get_open_orders(self):
            return []

        async def cancel_all_orders(self):
            pass

        async def place_order(self, order):
            placed.append(order)
            self.positions = []
            return SimpleNamespace(status=OrderStatus.FILLED)

        async def get_account(self):
            return SimpleNamespace(net_liquidation=8500)

    db = Database(tmp_path / "launch.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        if initialised:
            await ledger.initialise({"hold": 6000, "hunt": 2500, "crypto": 1500})
        cfg = V2Config()
        cfg.hunt.enabled = False
        bootstrap = SimpleNamespace(config=SimpleNamespace(v2=cfg), sleeve_ledger=ledger,
                                    hold_sleeve=None, broker=Broker(), db=db, notifications=Centre())
        engine = V2Engine(bootstrap)
        engine._clock = lambda: now
        if broken_builder:
            def fail(_facts):
                raise RuntimeError("launch formatter failed")
            monkeypatch.setattr(messages, "launch_announcement", fail)
        assert await engine._launch(now)
        await asyncio.gather(*engine._notification_tasks)
        assert await ledger.is_initialised()
        assert await ledger.cash("hold") == 6000
        assert await ledger.cash("hunt") == 2500
        assert await ledger.cash("crypto") == 1500
        assert await engine._launch(now)
        restarted = V2Engine(bootstrap)
        restarted._clock = lambda: now
        assert await restarted._launch(now)
        await asyncio.gather(*restarted._notification_tasks)
        assert len(placed) == (0 if initialised else 1)
        if placed:
            assert placed[0].symbol == "OLD"
            assert placed[0].action == Action.SELL
            assert placed[0].quantity == 2
        assert len(sent) == (0 if initialised or broken_builder else 1)
        if sent:
            assert sent[0].key == "launch" and not sent[0].silent
            assert sent[0].html.startswith("✅ <b>The bot is live with $10,000</b>")
            assert "Hold $6,000 · Crypto $1,500 · Hunting $2,500 (off, stays in cash)" in sent[0].html
            assert "First I sold the old bot's 1 leftover stock." in sent[0].html
        if not initialised:
            assert cleared == ["problem:launch"]
            assert reports[0][:2] == ("problem:launch", "old_stocks")
    finally:
        await db.close()


@pytest.mark.parametrize("day,hour,minute,expected", [
    (25, 9, 0, False), (25, 9, 30, False), (25, 10, 5, False),
    (25, 16, 15, False), (25, 17, 0, True), (28, 9, 30, True),
    (27, 13, 15, False), (27, 13, 16, True),
])
async def test_ranking_starts_only_outside_stock_trading_window(day, hour, minute, expected):
    now = datetime(2026, 11, day, hour, minute, tzinfo=ET)
    engine = V2Engine(SimpleNamespace(hold_sleeve=None))
    engine._clock = lambda: now

    async def trading_cycle(_now):
        engine._ranking_eligible = True

    async def ranking_snapshot(_now):
        pass

    engine._trading_cycle = trading_cycle
    engine._ranking_snapshot = ranking_snapshot
    await engine._cycle(now)
    assert (engine._ranking_task is not None) is expected
    if engine._ranking_task is not None:
        await engine._ranking_task


async def test_engine_exit_cancels_and_awaits_ranking_cleanup():
    engine = V2Engine(SimpleNamespace(hold_sleeve=None))
    started, cleaned = asyncio.Event(), asyncio.Event()

    async def ranking():
        started.set()
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    async def cycles():
        engine._ranking_task = asyncio.create_task(ranking())
        await started.wait()

    engine._run_cycles = cycles
    await engine.run()
    assert cleaned.is_set()
    assert engine._ranking_task is None


@pytest.mark.parametrize("stopped,enabled", [(False, True), (True, True), (False, False)])
async def test_paused_halal_check_keeps_daily_schedule(tmp_path, stopped, enabled):
    db = Database(tmp_path / "paused-hold.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hold": 1000})
        calls = []

        async def sell_off_list(*, now):
            calls.append(now)
            return SimpleNamespace(aborted_reason=None, unfilled=[])

        async def rebalance(**_kwargs):
            pytest.fail("Monthly rebalance ran during a global pause")

        cfg = V2Config()
        cfg.hold.enabled, cfg.hunt.enabled = enabled, False
        engine = V2Engine(SimpleNamespace(
            config=SimpleNamespace(v2=cfg), db=db, sleeve_ledger=ledger,
            hold_sleeve=SimpleNamespace(sell_off_list=sell_off_list, rebalance=rebalance),
            telegram=SimpleNamespace(paused=True),
        ))
        if stopped:
            engine.request_shutdown()
        for hour, minute in ((9, 45), (10, 0), (10, 15)):
            now = datetime(2026, 11, 2, hour, minute, tzinfo=ET)
            await engine._trading_cycle(now)
        assert calls == ([] if stopped or not enabled else [datetime(2026, 11, 2, 10, tzinfo=ET)])
        assert not await engine._completed("rebalance_complete", "202611")
    finally:
        await db.close()
