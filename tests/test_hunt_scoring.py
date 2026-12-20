"""The three Task 5 cases, with local frames and temporary accounting only."""
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import select

from mrmrktkt.core.config import HuntSleeveConfig, V2Config
from mrmrktkt.core.scheduler import ET, is_trading_day
from mrmrktkt.hunt.scoring import (
    HuntReporting,
    judge_track_record,
    marked_holdings_return,
    missed_opportunities,
)
from mrmrktkt.hunt.store import ThesisRecord
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.sleeves.monitor import SleeveMonitor, switch_off_reason
from mrmrktkt.sleeves.price_cache import get_price_cache
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import Sleeve, SleeveDaily, SleeveTransaction


def test_missed_opportunities_labels_order_and_exact_sessions():
    end = date(2026, 11, 20)
    dates = pd.bdate_range("2026-11-13", "2026-11-23")
    changes = {"HELD": .70, "WAIT": .60, "REJ": -.50, "SEEN": .40, "NOPE": -.30,
               "A": .20, "BRK-B": .10, "FUTURE": .05, "HOLD": .025, "OTHER": .01}
    frame = pd.DataFrame({symbol: [100] * 5 + [100 * (1 + change), 9999]
                          for symbol, change in changes.items()}, index=dates)
    created = datetime(2026, 11, 16, 15, tzinfo=UTC)

    def thesis(thesis_id, symbol, status, kind="enter_now", **updates):
        proposal = {"kind": kind, "scenarios": [{"name": "active", "picks": [{"symbol": symbol}]},
                                                {"name": "unused", "picks": [{"symbol": "OTHER"}]}]}
        record = ThesisRecord(thesis_id, proposal, status, "active", None, None, None,
                              None, created, created, None)
        return replace(record, **updates)

    records = [thesis(1, "HELD", "open", opened_at=created),
               thesis(2, "WAIT", "waiting", "wait_for_trigger"), thesis(3, "REJ", "rejected"),
               thesis(4, "FUTURE", "waiting", created_at=datetime(2026, 11, 21, 12, tzinfo=UTC))]
    events = {
        1: [{"id": 1, "kind": "fill", "at": created.isoformat(),
             "detail": {"symbol": "HELD", "side": "buy", "shares": 2}},
            {"id": 2, "kind": "status", "at": created.isoformat(),
             "detail": {"to": "open", "reason": "entry complete"}}],
        3: [{"id": 3, "kind": "status", "at": created.isoformat(),
             "detail": {"to": "rejected", "reason": "could not be sized"}}],
    }
    briefs = [{"at": created.isoformat(), "brief": "SEEN and $BRK-B. A XNOPE NOPE1."},
              {"at": "2026-11-16T04:59:00+00:00", "brief": "(A) NOPE"},  # Sunday ET
              {"at": "2026-11-21T05:00:00+00:00", "brief": "(A) NOPE"}]  # Saturday ET
    rows = missed_opportunities(frame, list(changes), records, {"HOLD"}, end,
                                briefs=briefs, events=events)
    assert [row["symbol"] for row in rows] == list(changes)
    by_symbol = {row["symbol"]: row for row in rows}
    assert by_symbol["HELD"] == {"symbol": "HELD", "ret_5d": pytest.approx(.7),
                                  "had_thesis": True, "held_hunt": True,
                                  "held_hold": False, "why_not": "held"}
    assert by_symbol["WAIT"]["why_not"] == "thesis_waiting"
    assert by_symbol["REJ"]["why_not"] == "rejected:could not be sized"
    assert by_symbol["REJ"]["ret_5d"] == pytest.approx(-.5)
    assert by_symbol["SEEN"]["why_not"] == by_symbol["BRK-B"]["why_not"] == "seen_not_chosen"
    assert by_symbol["NOPE"]["why_not"] == by_symbol["A"]["why_not"] == "not_seen"
    assert not by_symbol["FUTURE"]["had_thesis"]
    assert by_symbol["HOLD"]["held_hold"] and by_symbol["HOLD"]["why_not"] == "held"
    assert not by_symbol["OTHER"]["held_hunt"]  # An unused scenario never implies a holding.
    assert by_symbol["OTHER"]["had_thesis"]
    missing = frame.copy()
    missing.loc[dates[2], "REJ"] = float("nan")
    assert "REJ" not in {row["symbol"] for row in missed_opportunities(
        missing, list(changes), records, set(), end)}
    assert missed_opportunities(frame.drop(pd.Timestamp(end)), list(changes), records, set(), end) == []
    assert [row["symbol"] for row in missed_opportunities(
        frame, list(changes), records, set(), end, top_n=2)] == ["HELD", "WAIT"]


def test_judge_track_record_matches_hand_arithmetic():
    scores = [{"conviction": "high", "excess": .10}, {"conviction": "high", "excess": -.02},
              {"conviction": "low", "excess": 0}, {"conviction": "medium", "excess": .03},
              {"conviction": "low", "excess": float("nan")}, {"excess": None}]
    result = judge_track_record(scores)
    assert result["count"] == 4
    assert result["hit_rate"] == .5
    assert result["mean_excess"] == pytest.approx(.0275)
    assert result["by_conviction"]["high"] == {
        "count": 2, "hit_rate": .5, "mean_excess": pytest.approx(.04)}
    assert result["by_conviction"]["low"] == {"count": 1, "hit_rate": 0, "mean_excess": 0}
    assert result["by_conviction"]["medium"] == {"count": 1, "hit_rate": 1, "mean_excess": .03}
    assert judge_track_record([]) == {
        "count": 0, "hit_rate": None, "mean_excess": None,
        "by_conviction": {key: {"count": 0, "hit_rate": None, "mean_excess": None}
                          for key in ("low", "medium", "high")}}


async def test_open_thesis_marks_remaining_average_cost_and_shared_benchmark(monkeypatch, dashboard_client_options):
    from fastapi.testclient import TestClient

    from mrmrktkt.core.config import AppConfig
    from mrmrktkt.core.event_bus import EventBus
    from mrmrktkt.dashboard.app import create_app

    opened = datetime(2026, 1, 2, 15, tzinfo=UTC)
    record = ThesisRecord(1, {"title": "Test thesis"}, "open", "base", opened, None,
                          None, None, opened, opened, None)
    events = [{"id": 1, "kind": "entry_plan", "at": opened.isoformat(),
               "detail": {"benchmark_symbols": ["AAA", "BBB"]}}]
    fills = [("AAA", "buy", 10, 100), ("AAA", "buy", 10, 200),
             ("AAA", "sell", 5, 300), ("BBB", "buy", 10, 50),
             ("EXITED", "buy", 3, 70), ("EXITED", "sell", 3, 10)]
    for identity, (symbol, side, shares, price) in enumerate(fills, 2):
        events.append({"id": identity, "kind": "fill",
                       "at": (opened + timedelta(minutes=identity)).isoformat(),
                       "detail": {"symbol": symbol, "side": side, "shares": shares,
                                  "average_price": price, "fees": 9}})
    events.reverse()  # Store events are newest first; cost basis must replay chronologically.
    prices = {"AAA": 180.0, "BBB": 45.0}
    expected = (15 * 180 + 10 * 45) / (15 * 150 + 10 * 50) - 1
    assert marked_holdings_return(events, prices) == pytest.approx(expected)
    assert marked_holdings_return(events, {"AAA": 180}) is None
    assert marked_holdings_return(events, {**prices, "BBB": float("nan")}) is None
    assert HuntReporting._marked_return(events, prices, date(2026, 1, 1)) is None

    class Store:
        async def get(self, thesis_id):
            return record

        async def all(self):
            return [record, replace(record, id=2, status="waiting", opened_at=None),
                    replace(record, id=3, status="closed", closed_at=opened + timedelta(days=1))]

        async def events(self, thesis_id):
            if thesis_id == 3:
                return [event for event in events if event["detail"].get("symbol") == "EXITED"]
            return events

    class Bars:
        fail = False
        calls = 0

        async def last_prices(self, symbols):
            self.calls += 1
            if self.fail:
                raise RuntimeError("quotes offline")
            return {symbol: prices[symbol] for symbol in symbols if symbol in prices}

        async def closes(self, symbols, lookback_days):
            return pd.DataFrame({"AAA": [150.0], "BBB": [50.0]},
                                index=pd.to_datetime(["2026-01-02"]))

    cached = ({}, None)

    async def cached_prices():
        return cached

    cfg = AppConfig()
    cfg.v2.enabled = cfg.v2.hunt.enabled = True
    bars = Bars()
    reporting = HuntReporting(Store(), None, bars, list, cfg.v2)
    monkeypatch.setattr(reporting, "_cached_prices", cached_prices)
    app = create_app(EventBus(), None, config=cfg)
    app.state.hunt_reporting = reporting
    with TestClient(app, **dashboard_client_options) as client:
        rows = client.get("/api/theses").json()
        detail = client.get("/api/theses/1").json()
        for row in (rows[0], detail):
            assert row["marked_return_pct"] == pytest.approx(expected * 100)
            assert row["benchmark_return_pct"] == pytest.approx(5)
            assert row["relative_pts"] == pytest.approx(expected * 100 - 5)
            positions = {position["symbol"]: position for position in row["position_gains"]}
            assert positions["AAA"]["avg_cost"] == 150
            assert positions["AAA"]["value"] == 2700
            assert positions["BBB"]["avg_cost"] == 50
            assert positions["BBB"]["value"] == 450
            assert positions["EXITED"]["avg_cost"] == 70
            assert positions["EXITED"]["value"] == 0
            # Read prices enrich values without rewriting durable gain observations.
            assert positions["AAA"]["highest_gain_pct"] == 100
            assert positions["AAA"]["current_gain_pct"] == 100
            assert positions["BBB"]["current_gain_pct"] == 0
        assert "marked_return_pct" not in rows[1]
        assert all(position["value"] is None for position in rows[1]["position_gains"]
                   if position["quantity"] > 0)
        assert rows[2]["position_gains"][0]["avg_cost"] == 70
        assert rows[2]["position_gains"][0]["value"] == 0
        assert bars.calls == 1
        bars.fail = True
        get_price_cache(bars).clear()
        unavailable = client.get("/api/theses/1")
        assert unavailable.status_code == 200
        assert all(unavailable.json()[field] is None for field in
                   ("marked_return_pct", "benchmark_return_pct", "relative_pts"))
        assert all(position["value"] is None for position in unavailable.json()["position_gains"]
                   if position["quantity"] > 0)
        cached = (prices, date(2026, 1, 5))
        fallback = client.get("/api/theses/1").json()
        assert fallback["marked_return_pct"] == pytest.approx(expected * 100)
        assert fallback["benchmark_return_pct"] == pytest.approx(5)
        assert {position["symbol"]: position["value"] for position in fallback["position_gains"]} == {
            "AAA": 2700, "BBB": 450, "EXITED": 0,
        }
        assert bars.calls == 2


async def test_hunt_monitor_uses_own_thresholds_and_transaction_history(tmp_path):
    started = date(2026, 1, 5)
    day181, day182 = started + timedelta(days=181), started + timedelta(days=182)
    cfg = V2Config(enabled=True, hunt=HuntSleeveConfig(enabled=True))
    history = [(started, 100, 100), (day181, 100, 106)]
    assert switch_off_reason(history, 100, started, day181, cfg.hunt) is None
    history[-1] = (day182, 100, 105)
    assert switch_off_reason(history, 100, started, day182, cfg.hunt) is None
    history[-1] = (day182, 100, 106)
    assert switch_off_reason(history, 100, started, day182, cfg.hunt) == "underperformance"
    for value, expected in ((90, None), (89, "drawdown")):
        assert switch_off_reason([(started, value, 100)], 100, started, started, cfg.hunt) == expected

    today, tomorrow = date(2026, 11, 23), date(2026, 11, 24)
    frames = {today: 90, tomorrow: 89}

    class Bars:
        async def closes(self, symbols, lookback_days):
            return pd.DataFrame({symbol: list(frames.values()) for symbol in symbols},
                                index=pd.to_datetime(list(frames)))

        async def daily_bars(self, symbols, lookback_days):
            return await self.closes(symbols, lookback_days), pd.DataFrame()

        async def last_prices(self, symbols):
            return dict.fromkeys(symbols, 89)

    messages = []

    class Notifications:
        async def send(self, message):
            messages.append(message)

        async def clear(self, _key):
            pass

        async def rearm(self, _key):
            pass

        async def add_summary_line(self, _key, _message, priority=5):
            pass

    db = Database(tmp_path / "hunt-monitor.db")
    await db.initialize()
    monitor = None
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hold": 1000, "hunt": 1000, "crypto": 1000})
        async with db.session() as session:
            for account in await session.scalars(select(Sleeve)):
                account.started_at = datetime(2026, 11, 20, 15, tzinfo=UTC)
            await session.commit()
        monitor = SleeveMonitor(ledger, Bars(), lambda: [("AAA", 100)], cfg,
                                notifications=Notifications())
        await monitor.record_day("hunt", today)
        async with db.session() as session:
            assert await session.get(SleeveDaily, ("hunt", today.isoformat())) is None
        for sleeve in ("hold", "hunt"):
            await ledger.record_fill(sleeve, "AAA", "buy", 10, 100, 0, f"seed-{sleeve}",
                                     datetime(2026, 11, 20, 15, tzinfo=UTC))
            await monitor.record_day(sleeve, today)
            assert await ledger.state(sleeve) == "active"  # Exactly 10% is allowed for hunt.
            await monitor.record_day(sleeve, tomorrow)
        assert await ledger.state("hunt") == "paused"
        assert await ledger.state("hold") == "active"
        await monitor.flush_notifications()
        pauses = [message for message in messages if message.key == "problem:hunting:safety_pause"]
        assert len(pauses) == 1
        assert "Hunting paused itself: down 11.0% from its high" in pauses[0].html
        assert "Hunting is worth $890 · its high was $1,000 (limit: 10% down)" in pauses[0].html
        assert sorted(message.key for message in messages if message.key.startswith("warn:")) == [
            "warn:hold:drawdown", "warn:hunting:drawdown",
        ]
        await ledger.record_fill("hunt", "AAA", "sell", 10, 89, 0, "exit-hunt",
                                 datetime(2026, 11, 24, 20, tzinfo=UTC))
        next_day = date(2026, 11, 25)
        frames[next_day] = 89
        await monitor.record_day("hunt", next_day)
        async with db.session() as session:
            daily = await session.get(SleeveDaily, ("hunt", next_day.isoformat()))
            assert daily.value == daily.cash == 890  # Daily reporting continues paused and all cash.
        await monitor.resume("hunt")
        assert await ledger.state("hunt") == "active"

        # An adjustment alone is also a transaction; use cash-only history to isolate underperformance.
        async with db.session() as session:
            account = await session.get(Sleeve, "hunt")
            account.started_at = datetime.combine(started, datetime.min.time(), ET).astimezone(UTC)
            account.cash = account.peak_value = 1000
            for row in await session.scalars(select(SleeveTransaction).where(
                SleeveTransaction.sleeve == "hunt")):
                await session.delete(row)
            for row in await session.scalars(select(SleeveDaily).where(SleeveDaily.sleeve == "hunt")):
                await session.delete(row)
            session.add(SleeveTransaction(sleeve="hunt", symbol="AAA", side="adjustment", quantity=0,
                                         price=0, fees=0, filled_qty_total=0,
                                         at=datetime(2026, 1, 5, 15, tzinfo=UTC), note="reconciled"))
            session.add(SleeveDaily(sleeve="hunt", date=started.isoformat(), value=1000,
                                    cash=1000, benchmark_index=100))
            await session.commit()
        frames.clear()
        for day in pd.date_range(started, day182):
            if is_trading_day(day.to_pydatetime().replace(tzinfo=ET)):
                frames[day.date()] = 100 if day.date() < day182 else 106
        await monitor.record_day("hunt", day182)
        assert await ledger.state("hunt") == "paused"
        await monitor.flush_notifications()
        assert messages[-1].key == "problem:hunting:safety_pause"
        assert "Hunting paused itself: 6.0% behind the S&amp;P 500" in messages[-1].html
    finally:
        if monitor is not None:
            await monitor.flush_notifications()
        await db.close()


async def test_hunting_weekly_is_built_at_close_and_sent_once_saturday_after_summary(tmp_path):
    from mrmrktkt.core.config import AppConfig
    from mrmrktkt.dashboard.controls import TradingControl
    from mrmrktkt.dashboard.notifications import NotificationCentre
    from mrmrktkt.hunt.store import ThesisStore

    db = Database(tmp_path / "weekly.db")
    await db.initialize()
    centre = None
    try:
        ledger, store = SleeveLedger(db), ThesisStore(db)
        await ledger.initialise({"hold": 60_000, "hunt": 25_000, "crypto": 15_000})
        cfg = AppConfig()
        cfg.v2.enabled = cfg.v2.hunt.enabled = True
        cfg.v2.crypto_swing.enabled = False
        friday = datetime(2026, 11, 20, 21, 10, tzinfo=UTC)
        clock = SimpleNamespace(now=friday)
        sent = []

        class Bars:
            async def closes(self, symbols, _days):
                raise AssertionError("Weekly reporting must reuse the stock-list price snapshot")

        snapshots = []

        async def stock_closes(now):
            snapshots.append(now)
            return pd.DataFrame({"AAA": [100, 102, 101, 103, 104, 110]},
                                index=pd.bdate_range("2026-11-13", "2026-11-20"))

        async def sender(text, silent=True):
            sent.append((text, silent))
            return True

        reporting = HuntReporting(store, ledger, Bars(), lambda: ["AAA"], cfg.v2, sender,
                                   stock_closes_fn=stock_closes)
        await store.record_run(friday - timedelta(hours=1), True, 1.25, {}, None)
        report = await reporting.maybe_weekly(friday)
        assert report["week_end"] == "2026-11-20" and not sent
        assert snapshots == [friday]
        assert await reporting.weekly_notification(friday) is None
        bootstrap = SimpleNamespace(config=cfg, sleeve_ledger=ledger, hunt_reporting=reporting,
                                    trading_control=TradingControl(db=db), system_state={}, health=None,
                                    telegram=None)
        centre = NotificationCentre(db, sender, config=cfg, clock=lambda: clock.now, bootstrap=bootstrap)
        await centre.start(run_clock=False)
        clock.now = datetime(2026, 11, 21, 4, 59, tzinfo=UTC)
        await centre.tick()
        assert not any("Hunting this week" in text for text, _ in sent)
        clock.now = datetime(2026, 11, 21, 5, tzinfo=UTC)
        await centre.tick()
        await centre.flush()
        weekly = [text for text, _ in sent if text == centre._deliveries["week:2026-11-20"]["message"]["html"]]
        assert len(weekly) == 1
        assert "<b>This week:" in weekly[0]
        assert "Hunting ideas: 0 opened · 0 closed" in weekly[0]
        assert "Analyst: 1 run · $1.25" in weekly[0]
        assert "Biggest rises it did not own:" not in weekly[0]
        weekly_index = next(i for i, (text, _) in enumerate(sent) if text == weekly[0])
        daily = centre._deliveries["daily:2026-11-21"]
        assert daily["state"] == "sent"
        assert any(text == daily["message"]["html"] for text, _ in sent[:weekly_index])
        await centre.tick()
        await centre.flush()
        assert sum(text == weekly[0] for text, _ in sent) == 1
        assert not any("Hunting this week" in text for text, _ in sent)
    finally:
        if centre:
            await centre.stop()
        await db.close()
