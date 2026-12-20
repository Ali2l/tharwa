"""Safety rules and their notifications with isolated accounting and no network."""
import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from mrmrktkt.core.config import CryptoSwingConfig, HoldSleeveConfig, V2Config
from mrmrktkt.data.sec_fundamentals import RoeResult
from mrmrktkt.execution.base import BrokerOrder, OrderStatus
from mrmrktkt.sleeves.hold_sleeve import HoldSleeve
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.sleeves.monitor import SleeveMonitor, benchmark_step, switch_off_reason
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import EventRecord, Sleeve, SleeveDaily
from mrmrktkt.strategy.signals import Action, Instrument


def test_benchmark_equal_weight_return_and_missing_sides():
    previous = {"AAA": 100.0, "BBB": 50.0, "CCC": 200.0}
    current = {"AAA": 110.0, "BBB": 45.0, "CCC": 240.0}
    expected = 100 * (1 + (0.10 - 0.10 + 0.20) / 3)
    assert benchmark_step(100, previous, current) == pytest.approx(expected)
    assert benchmark_step(100, {**previous, "OLD": 10}, {**current, "NEW": 20}) == pytest.approx(expected)
    assert benchmark_step(100, {"OLD": 10}, {"NEW": 20}) == 100


async def test_hunt_daily_index_uses_benchmark_and_reuses_close_prices(tmp_path):
    observed = []

    class Bars:
        complete = False
        benchmark_complete = False

        async def closes(self, symbols, lookback_days):
            raise AssertionError("Hunting must request completed daily bars")

        async def daily_bars(self, symbols, lookback_days):
            assert symbols == ["AAA", "SPY"]
            frame = pd.DataFrame({"AAA": [100., 90.], "SPY": [400., 440.]},
                                 index=pd.to_datetime(["2026-01-02", "2026-01-05"]))
            if not self.benchmark_complete:
                frame.loc[pd.Timestamp("2026-01-05"), "SPY"] = float("nan")
            return (frame if self.complete else frame.iloc[:1]), pd.DataFrame()

    def unavailable_hold_list():
        raise AssertionError("Hunting must not fetch Hold's list")

    async def record_prices(prices, at):
        observed.append((prices, at))

    db = Database(tmp_path / "hunt-benchmark.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hunt": 1000})
        async with db.session() as session:
            account = await session.get(Sleeve, "hunt")
            account.started_at = datetime(2026, 1, 2, tzinfo=UTC)
            await session.commit()
        await ledger.record_fill("hunt", "AAA", "buy", 1, 100, 0, "seed",
                                 datetime(2026, 1, 2, 15, tzinfo=UTC))
        bars = Bars()
        monitor = SleeveMonitor(ledger, bars, unavailable_hold_list, V2Config())
        monitor.hunt_prices_fn = record_prices
        await monitor.record_day("hunt", date(2026, 1, 2))
        await monitor.record_day("hunt", date(2026, 1, 5))
        async with db.session() as session:
            assert await session.get(SleeveDaily, ("hunt", "2026-01-05")) is None
        assert len(observed) == 1  # A delayed daily bar cannot record a price gain yet.
        bars.complete = True
        await monitor.record_day("hunt", date(2026, 1, 5))
        async with db.session() as session:
            assert await session.get(SleeveDaily, ("hunt", "2026-01-05")) is None
        assert len(observed) == 1  # AAA is priced, but the sole benchmark member is missing.
        bars.benchmark_complete = True
        await monitor.record_day("hunt", date(2026, 1, 5))
        async with db.session() as session:
            first = await session.get(SleeveDaily, ("hunt", "2026-01-02"))
            latest = await session.get(SleeveDaily, ("hunt", "2026-01-05"))
            assert first.benchmark_index == 100
            assert latest.benchmark_index == pytest.approx(110)
            assert latest.value == pytest.approx(990)
        assert observed[-1] == ({"AAA": 90., "SPY": 440.},
                                datetime(2026, 1, 5, 21, tzinfo=UTC))
        assert len(observed) == 2
    finally:
        await db.close()


async def test_hold_records_with_ninety_percent_benchmark_coverage(tmp_path):
    from sqlalchemy import select

    members = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH", "III", "JJJ"]

    class Bars:
        async def closes(self, symbols, lookback_days):
            values = {symbol: [100., 120.] for symbol in members}
            values.update({"AAA": [100., 110.], "BBB": [float("nan"), 500.],
                           "CCC": [50., 45.], "JJJ": [100., float("nan")]})
            return pd.DataFrame(values, index=pd.to_datetime(["2026-01-02", "2026-01-05"]))

    db = Database(tmp_path / "partial-benchmark.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hold": 1000})
        async with db.session() as session:
            (await session.get(Sleeve, "hold")).started_at = datetime(2026, 1, 2, tzinfo=UTC)
            await session.commit()
        await ledger.record_fill("hold", "AAA", "buy", 2, 100, 0, "seed",
                                 datetime(2026, 1, 2, 15, tzinfo=UTC))
        monitor = SleeveMonitor(ledger, Bars(), lambda: [(symbol, 100) for symbol in members], V2Config())
        await monitor.record_day("hold", date(2026, 1, 2))
        await monitor.record_day("hold", date(2026, 1, 5))
        async with db.session() as session:
            first = await session.get(SleeveDaily, ("hold", "2026-01-02"))
            latest = await session.get(SleeveDaily, ("hold", "2026-01-05"))
            assert first.benchmark_index == 100
            assert latest.value == pytest.approx(1020)
            # Both days have 9/10 closes, with eight members in common.
            expected = 100 * (1 + (0.10 - 0.10 + 6 * 0.20) / 8)
            assert latest.benchmark_index == pytest.approx(expected)
            prices = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
                EventRecord.event_type == "daily_prices", EventRecord.headline == "hold:2026-01-05")))
            assert set(prices) == set(members) - {"JJJ"}
            assert prices["AAA"] == 110.
    finally:
        await db.close()


async def test_hold_skips_benchmark_coverage_below_ninety_percent(tmp_path):
    members = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG", "HHH", "III", "JJJ"]

    class Bars:
        missing_day = "2026-01-02"

        async def closes(self, symbols, lookback_days):
            frame = pd.DataFrame({symbol: [100., 110.] for symbol in members},
                                 index=pd.to_datetime(["2026-01-02", "2026-01-05"]))
            if self.missing_day:
                frame.loc[pd.Timestamp(self.missing_day), ["III", "JJJ"]] = float("nan")
            return frame

    db = Database(tmp_path / "insufficient-benchmark.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hold": 1000})
        async with db.session() as session:
            (await session.get(Sleeve, "hold")).started_at = datetime(2026, 1, 2, tzinfo=UTC)
            await session.commit()
        await ledger.record_fill("hold", "AAA", "buy", 2, 100, 0, "seed",
                                 datetime(2026, 1, 2, 15, tzinfo=UTC))
        bars = Bars()
        monitor = SleeveMonitor(ledger, bars, lambda: [(symbol, 100) for symbol in members], V2Config())
        await monitor.record_day("hold", date(2026, 1, 2))
        async with db.session() as session:
            assert await session.get(SleeveDaily, ("hold", "2026-01-02")) is None
        bars.missing_day = None
        await monitor.record_day("hold", date(2026, 1, 2))
        async with db.session() as session:
            assert await session.get(SleeveDaily, ("hold", "2026-01-02")) is not None
        for bars.missing_day in ("2026-01-02", "2026-01-05"):
            await monitor.record_day("hold", date(2026, 1, 5))
            async with db.session() as session:
                assert await session.get(SleeveDaily, ("hold", "2026-01-05")) is None
    finally:
        await db.close()


def test_drawdown_requires_more_than_fifteen_percent():
    started, today = date(2026, 1, 2), date(2026, 2, 2)
    cfg = HoldSleeveConfig()
    history = [(started, 100, 100), (today, 84, 100)]
    assert switch_off_reason(history, 100, started, today, cfg) == "drawdown"
    history[-1] = (today, 86, 100)
    assert switch_off_reason(history, 100, started, today, cfg) is None
    history[-1] = (today, 85, 100)
    assert switch_off_reason(history, 100, started, today, cfg) is None


def test_underperformance_age_and_percentage_point_threshold():
    started = date(2026, 1, 2)
    today = started + timedelta(days=182)
    cfg = HoldSleeveConfig()
    history = [(started, 100, 100), (today, 102, 108)]
    assert switch_off_reason(history, 102, started, today, cfg) == "underperformance"
    day100 = started + timedelta(days=100)
    assert switch_off_reason([(started, 100, 100), (day100, 102, 108)], 102,
                             started, day100, cfg) is None
    history[-1] = (today, 104, 108)
    assert switch_off_reason(history, 104, started, today, cfg) is None
    history[-1] = (today, 103, 108)
    assert switch_off_reason(history, 103, started, today, cfg) is None


@pytest.mark.parametrize("sleeve", ["hold", "crypto"])
async def test_underperformance_resume_restarts_persisted_window_without_changing_launch_returns(
    tmp_path, monkeypatch, sleeve,
):
    from sqlalchemy import select

    from mrmrktkt.dashboard import controls

    resumed_at = datetime(2026, 7, 6, 22, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return resumed_at.astimezone(tz) if tz else resumed_at.replace(tzinfo=None)

    monkeypatch.setattr(controls, "datetime", Clock)
    days = pd.date_range("2026-01-02", "2027-01-05")

    class Bars:
        async def last_prices(self, symbols):
            return dict.fromkeys(symbols, 100.)

        async def closes(self, symbols, lookback_days):
            return pd.DataFrame({s: [108. if s == "BBB" and d.date() >= date(2026, 12, 30)
                                     else 100. for d in days] for s in symbols}, index=days)

    path = tmp_path / "comparison-restart.db"
    db = Database(path)
    await db.initialize()
    ledger = SleeveLedger(db)
    await ledger.initialise({sleeve: 1200})
    if sleeve == "hold":
        await ledger.record_fill("hold", "AAA", "buy", 12, 100, 0, "seed",
                                 datetime(2026, 1, 2, tzinfo=UTC))
    cfg = V2Config(crypto_swing=CryptoSwingConfig(enabled=True))
    monitor = SleeveMonitor(ledger, Bars(), lambda: [("BBB", 100)], cfg)
    writer = controls.TradingControl(db=db, ledger=ledger, monitor=monitor)
    try:
        async with db.session() as session:
            account = await session.get(Sleeve, sleeve)
            account.started_at = datetime(2026, 1, 2, tzinfo=UTC)
            for day, index in (("2026-01-02", 100), ("2026-07-06", 108)):
                session.add(SleeveDaily(sleeve=sleeve, date=day, value=1200,
                                       cash=account.cash, benchmark_index=index, btc_index=index))
            if sleeve == "crypto":
                for day in ["2026-01-02", "2026-07-06", *[
                    d.date().isoformat() for d in days if d.day == 1
                ]]:
                    session.add(EventRecord(source="v2-monitor", event_type="crypto_benchmark",
                        headline=f"crypto:{day}", content_snippet=json.dumps({
                            "benchmark_complete": True, "btc_complete": True,
                            "universe": ["BTC/USDT"],
                        })))
            await session.commit()
        await writer.start()
        assert (await writer.wait(writer.request(sleeve, True, reason="underperformance"), 1))["status"] == "saved"
        assert (await writer.wait(writer.request(sleeve, False), 1))["status"] == "saved"
        async with db.session() as session:
            restart = await session.scalar(select(EventRecord).where(
                EventRecord.event_type == "comparison_restart"))
            detail = json.loads(restart.content_snippet)
            pause = await session.get(EventRecord, detail["pause_event_id"])
            assert pause.event_type == "sleeve_paused" and pause.headline == sleeve
            assert json.loads(pause.content_snippet)["reason"] == "underperformance"
            assert datetime.fromisoformat(detail["resumed_at"]) == resumed_at
        # Discard every process-owned writer/monitor/ledger and reopen SQLite.
        await writer.stop()
        await db.close()
        db = Database(path)
        await db.initialize()
        ledger = SleeveLedger(db)
        notices = []

        async def notify(message):
            notices.append(message)

        monitor = SleeveMonitor(ledger, Bars(), lambda: [("BBB", 100)], cfg, notify=notify)
        writer = controls.TradingControl(db=db, ledger=ledger, monitor=monitor)
        await writer.start()
        histories = {"BTC/USDT": [SimpleNamespace(
            timestamp=d.to_pydatetime().replace(tzinfo=UTC),
            close=108. if d.date() >= date(2026, 12, 29) else 100.,
        ) for d in days]}

        async def record(day):
            if sleeve == "crypto":
                await monitor.record_crypto_day(day, {}, ["BTC/USDT"], histories)
            else:
                await monitor.record_day(sleeve, day)
            await monitor.flush_notifications()

        await record(date(2026, 7, 7))
        assert await ledger.state(sleeve) == "active"  # Still 8 points behind since launch.
        summary, = await monitor.summaries()
        assert summary["relative_return_pts"] == pytest.approx(-8)
        for day in (date(2026, 12, 31), date(2027, 1, 4)):
            await record(day)
            assert await ledger.state(sleeve) == "active"  # 182 full days have not elapsed.
        warning, = [n for n in notices if n.key == f"warn:{sleeve}:underperformance"]
        assert "Since 7 Jul:" in warning.html and "8.0% behind" in warning.html
        assert f"{sleeve.title()} 0.0%" in warning.html and "+8.0%" in warning.html
        await record(date(2027, 1, 5))
        pause, = [n for n in notices if n.key == f"problem:{sleeve}:safety_pause"]
        assert "Since 7 Jul 2026:" in pause.html and "8.0% behind" in pause.html
        async with db.session() as session:
            account = await session.get(Sleeve, sleeve)
            assert account.state == "paused" and account.state_reason == "underperformance"
            assert len(list(await session.scalars(select(EventRecord).where(
                EventRecord.event_type == "comparison_restart")))) == 1
    finally:
        await writer.stop()
        await db.close()


async def test_crypto_comparison_uses_complete_repaired_closes_after_restart_and_launch(tmp_path):
    from sqlalchemy import select

    from mrmrktkt.sleeves.monitor import _comparison, _history

    cfg = V2Config(crypto_swing=CryptoSwingConfig(enabled=True))
    assert (cfg.crypto_swing.underperform_after_days,
            cfg.crypto_swing.underperform_pause_pts) == (182, 5)
    launch, baseline = date(2026, 1, 1), date(2026, 1, 3)
    resumed_at = datetime(2026, 1, 2, 12, tzinfo=UTC)
    members = ["BTC/USDT"]

    for baseline_index, final_index, expected_state in ((90., 100., "paused"), (110., 110., "active")):
        path = tmp_path / f"repaired-comparison-{baseline_index}.db"
        db = Database(path)
        await db.initialize()
        notices = []

        async def notify(message):
            notices.append(message)

        ledger = SleeveLedger(db)
        await ledger.initialise({"crypto": 1000})
        monitor = SleeveMonitor(ledger, None, None, cfg, notify=notify)
        try:
            async with db.session() as session:
                session.add(SleeveDaily(sleeve="crypto", date=launch.isoformat(), value=1000,
                                       cash=1000, benchmark_index=100, btc_index=100))
                session.add(EventRecord(source="v2-monitor", event_type="crypto_benchmark",
                    headline=f"crypto:{launch}", content_snippet=json.dumps({
                        "benchmark_complete": True, "btc_complete": True, "universe": members})))
                session.add(EventRecord(source="v2-monitor", event_type="comparison_restart",
                    headline="crypto", content_snippet=json.dumps({
                        "resumed_at": resumed_at.isoformat(), "pause_event_id": 1})))
                await session.commit()

            # The first post-resume close has a stale 100 index. Neither it nor
            # an unfinalized valuation starts the comparison clock.
            await monitor.record_crypto_day(baseline, {}, members, {})
            await monitor.record_crypto_day(baseline + timedelta(days=1), {}, members, {},
                                            finalize=False)
            await monitor.flush_notifications()
            assert await ledger.state("crypto") == "active"
            assert not [n for n in notices if n.key == "warn:crypto:underperformance"]
            async with db.session() as session:
                row = await session.get(SleeveDaily, ("crypto", baseline.isoformat()))
                assert row.benchmark_index == 100

            # Recovery occurs in a fresh process and must repair the original
            # saved baseline row, not replace the durable resume timestamp.
            await db.close()
            db = Database(path)
            await db.initialize()
            ledger = SleeveLedger(db)
            monitor = SleeveMonitor(ledger, None, None, cfg, notify=notify)
            histories = {"BTC/USDT": [SimpleNamespace(
                timestamp=datetime.combine(launch + timedelta(days=offset), datetime.min.time(), UTC),
                close=100. if offset < 1 else baseline_index if offset < 4 else final_index,
            ) for offset in range(-1, 371)]}
            await monitor.record_crypto_day(baseline + timedelta(days=1), {}, members, histories)
            async with db.session() as session:
                row = await session.get(SleeveDaily, ("crypto", baseline.isoformat()))
                assert row.benchmark_index == pytest.approx(baseline_index)
                meta = await session.scalar(select(EventRecord).where(
                    EventRecord.event_type == "crypto_benchmark",
                    EventRecord.headline == f"crypto:{baseline}",
                ).order_by(EventRecord.id.desc()))
                assert json.loads(meta.content_snippet)["benchmark_complete"] is True

            # Reproduce both review scenarios over 365 daily assessments. The
            # 100 -> 90 -> 100 movement is an 11.11-point lag after this resume;
            # 100 -> 110 -> 110 is zero lag and must never manufacture a pause.
            for offset in range(2, 367):
                day = baseline + timedelta(days=offset)
                await monitor.record_crypto_day(day, {}, members, histories)
                if offset < 182 or expected_state == "active":
                    assert await ledger.state("crypto") == "active"
            await monitor.flush_notifications()
            assert await ledger.state("crypto") == expected_state
            async with db.session() as session:
                restarts = list(await session.scalars(select(EventRecord).where(
                    EventRecord.event_type == "comparison_restart")))
                assert len(restarts) == 1
                assert json.loads(restarts[0].content_snippet) == {
                    "resumed_at": resumed_at.isoformat(), "pause_event_id": 1}
                if expected_state == "paused":
                    assert (await session.get(Sleeve, "crypto")).state_reason == "underperformance"
            pauses = [n for n in notices if n.key == "problem:crypto:safety_pause"]
            if expected_state == "paused":
                assert len(pauses) == 1 and "11.1% behind" in pauses[0].html
            else:
                assert pauses == []
        finally:
            await monitor.flush_notifications()
            await db.close()

    # Launch can also persist an incomplete first row. A later complete close
    # starts its clock; an unfinalized complete valuation is never the baseline.
    db = Database(tmp_path / "incomplete-launch.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"crypto": 1000})
        monitor = SleeveMonitor(ledger, None, None, cfg)
        await monitor.record_crypto_day(launch, {}, members, {})
        await monitor.record_crypto_day(launch + timedelta(days=1), {}, members, {}, finalize=False)
        assert await ledger.state("crypto") == "active"
        histories = {"BTC/USDT": [SimpleNamespace(
            timestamp=datetime.combine(day, datetime.min.time(), UTC), close=close,
        ) for day, close in ((launch - timedelta(days=1), 100), (launch, 110),
                            (launch + timedelta(days=1), 121))]}
        tomorrow = launch + timedelta(days=1)
        await monitor.record_crypto_day(tomorrow, {}, members, histories, finalize=False)
        async with db.session() as session:
            assert await session.get(SleeveDaily, ("crypto", tomorrow.isoformat())) is None
        # A final close using stale held-coin prices is also ineligible, even
        # though its benchmark is complete. Index recovery must retain this flag.
        await monitor.record_crypto_day(tomorrow, {}, members, histories, value_complete=False)
        next_complete = tomorrow + timedelta(days=1)
        await monitor.record_crypto_day(next_complete, {}, members, histories)
        async with db.session() as session:
            rows = list(await session.scalars(select(SleeveDaily).where(
                SleeveDaily.sleeve == "crypto").order_by(SleeveDaily.date)))
            metadata = {r.headline.split(":", 1)[1]: json.loads(r.content_snippet)
                        for r in await session.scalars(select(EventRecord).where(
                            EventRecord.event_type == "crypto_benchmark").order_by(EventRecord.id))}
            assert metadata[tomorrow.isoformat()]["benchmark_complete"] is True
            assert metadata[tomorrow.isoformat()]["value_complete"] is False
            eligible = {date.fromisoformat(day) for day, info in metadata.items()
                        if info["benchmark_complete"] and info["value_complete"]}
            comparison = await _comparison(session, "crypto", _history(rows), launch,
                                           complete_dates=eligible)
            assert comparison.started == datetime.combine(next_complete, datetime.min.time(), UTC)
            assert comparison.history == [(next_complete, 1000, pytest.approx(121))]
    finally:
        await db.close()


@pytest.mark.parametrize("fixed", [True, False])
async def test_crypto_missing_month_start_keeps_only_fixed_membership(tmp_path, fixed):
    from sqlalchemy import select

    path = tmp_path / "month-start.db"
    db = Database(path)
    await db.initialize()
    cfg = V2Config(crypto_swing=CryptoSwingConfig(
        enabled=True, coins=["BTC", "ETH"] if fixed else [], underperform_after_days=2))
    members = ["BTC/USDT", "ETH/USDT"]
    histories = {symbol: [SimpleNamespace(timestamp=day.to_pydatetime(), close=100.)
                          for day in pd.date_range("2026-01-29", "2026-02-04", tz="UTC")]
                 for symbol in members}
    ledger = SleeveLedger(db)
    await ledger.initialise({"crypto": 1000})
    monitor = SleeveMonitor(ledger, None, None, cfg)
    try:
        await monitor.record_crypto_day(date(2026, 1, 31), {}, members, histories)
        await db.close()
        db = Database(path)
        await db.initialize()
        ledger = SleeveLedger(db)
        monitor = SleeveMonitor(ledger, None, None, cfg)
        for day in (date(2026, 2, 2), date(2026, 2, 3)):
            await monitor.record_crypto_day(day, {}, members, histories)
            async with db.session() as session:
                info = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
                    EventRecord.event_type == "crypto_benchmark",
                    EventRecord.headline == f"crypto:{day}",
                ).order_by(EventRecord.id.desc()).limit(1)))
                assert info["benchmark_complete"] is fixed
                assert info["comparison_complete"] is fixed
                assert info["btc_complete"] is True
                row = await session.get(SleeveDaily, ("crypto", day.isoformat()))
                assert row.benchmark_index == 100
                assert await session.get(SleeveDaily, ("crypto", "2026-02-01")) is None
                account = await session.get(Sleeve, "crypto")
                assert account.state == ("active" if fixed else "paused")
                if not fixed:
                    assert account.state_reason == "benchmark unavailable at required assessment"
    finally:
        await db.close()


async def test_crypto_fixed_membership_change_is_prospective_and_restores_monthly_expiry(tmp_path):
    from sqlalchemy import select

    path = tmp_path / "membership-change.db"
    db = Database(path)
    await db.initialize()
    cfg = V2Config(crypto_swing=CryptoSwingConfig(enabled=True, coins=["BTC", "ETH"]))
    ledger = SleeveLedger(db)
    await ledger.initialise({"crypto": 1000})
    monitor = SleeveMonitor(ledger, None, None, cfg)
    histories = {}
    for symbol in ("BTC/USDT", "ETH/USDT", "SOL/USDT"):
        histories[symbol] = []
        for day in pd.date_range("2026-01-28", "2026-03-01", tz="UTC"):
            close = 100.
            if symbol == "ETH/USDT" and day.date() >= date(2026, 1, 30):
                close = 120.
            if symbol == "SOL/USDT" and day.date() >= date(2026, 1, 30):
                close = 1000. if day.date() == date(2026, 1, 30) else 1100.
            histories[symbol].append(SimpleNamespace(timestamp=day.to_pydatetime(), close=close))
    try:
        await monitor.record_crypto_day(date(2026, 1, 30), {}, ["BTC/USDT", "ETH/USDT"], histories)
        cfg.crypto_swing = CryptoSwingConfig(enabled=True, coins=["BTC", "SOL"])
        await monitor.record_crypto_day(date(2026, 2, 1), {}, ["BTC/USDT", "SOL/USDT"], histories)
        await db.close()
        db = Database(path)
        await db.initialize()
        ledger = SleeveLedger(db)
        monitor = SleeveMonitor(ledger, None, None, cfg)
        await monitor.record_crypto_day(date(2026, 2, 2), {}, ["BTC/USDT", "SOL/USDT"], histories)
        async with db.session() as session:
            for day in ("2026-02-01", "2026-02-02"):
                row = await session.get(SleeveDaily, ("crypto", day))
                # The skipped Jan 31 label uses BTC/ETH (+10%); only the
                # Feb 1 label uses BTC/SOL (+5%), compounding to 115.5.
                assert row.benchmark_index == pytest.approx(115.5)
            assert await session.get(SleeveDaily, ("crypto", "2026-01-31")) is None
            lists = [json.loads(payload) for payload in await session.scalars(
                select(EventRecord.content_snippet).where(EventRecord.event_type == "coin_list")
                .order_by(EventRecord.id))]
            assert lists == [
                {"mode": "fixed", "coins": ["BTC", "ETH"], "effective_date": "2026-01-30"},
                {"mode": "fixed", "coins": ["BTC", "SOL"], "effective_date": "2026-02-01"}]
        cfg.crypto_swing = CryptoSwingConfig(enabled=True)
        await monitor.record_crypto_day(date(2026, 2, 3), {}, ["BTC/USDT", "SOL/USDT"], histories)
        await monitor.record_crypto_day(date(2026, 3, 2), {}, ["BTC/USDT", "SOL/USDT"], histories)
        async with db.session() as session:
            info = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
                EventRecord.event_type == "crypto_benchmark",
                EventRecord.headline == "crypto:2026-03-02",
            ).order_by(EventRecord.id.desc()).limit(1)))
            assert info["benchmark_complete"] is False
            assert info["comparison_complete"] is False
            membership = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
                EventRecord.event_type == "coin_list",
            ).order_by(EventRecord.id.desc()).limit(1)))
            assert membership == {"mode": "top_coins", "coins": [], "effective_date": "2026-02-03"}
    finally:
        await db.close()


async def test_crypto_legacy_fixed_membership_repairs_false_pause_after_restart(tmp_path):
    from sqlalchemy import select

    path = tmp_path / "legacy-fixed-list.db"
    db = Database(path)
    await db.initialize()
    cfg = V2Config(crypto_swing=CryptoSwingConfig(
        enabled=True, coins=["BTC", "ETH"], underperform_after_days=2))
    members = ["BTC/USDT", "ETH/USDT"]
    ledger = SleeveLedger(db)
    await ledger.initialise({"crypto": 1000})
    async with db.session() as session:
        account = await session.get(Sleeve, "crypto")
        account.state, account.state_reason = "paused", "benchmark unavailable at required assessment"
        for day in ("2026-01-31", "2026-02-02"):
            session.add(SleeveDaily(sleeve="crypto", date=day, value=1000, cash=1000,
                                   benchmark_index=100, btc_index=100))
            session.add(EventRecord(source="v2-monitor", event_type="crypto_benchmark",
                                   headline=f"crypto:{day}", content_snippet=json.dumps({
                                       "universe": members, "btc_complete": True,
                                       "benchmark_complete": day == "2026-01-31",
                                       "comparison_complete": day == "2026-01-31"})))
            session.add(EventRecord(source="v2-crypto", event_type="state", headline=day,
                                   content_snippet=json.dumps({"universe": [{"pair": s} for s in members],
                                       "fixed_coin_list": {"coins": ["BTC", "ETH"], "change_id": "old"}})))
        # An aborted pre-selection snapshot is not proof of a switch to top coins.
        session.add(EventRecord(source="v2-crypto", event_type="state", headline="2026-02-03",
                               content_snippet=json.dumps({"universe": []})))
        await session.commit()
    await db.close()
    db = Database(path)
    await db.initialize()
    ledger = SleeveLedger(db)
    monitor = SleeveMonitor(ledger, None, None, cfg)
    histories = {symbol: [SimpleNamespace(timestamp=day.to_pydatetime(), close=100.)
                          for day in pd.date_range("2026-01-29", "2026-02-06", tz="UTC")]
                 for symbol in members}
    try:
        await monitor.record_crypto_day(date(2026, 2, 3), {}, members, histories)
        assert await ledger.state("crypto") == "paused"  # Data repair does not resume trading.
        async with db.session() as session:
            metadata = {r.headline.split(":", 1)[1]: json.loads(r.content_snippet)
                        for r in await session.scalars(select(EventRecord).where(
                            EventRecord.event_type == "crypto_benchmark").order_by(EventRecord.id))}
            assert all(info["benchmark_complete"] and info["comparison_complete"]
                       for info in metadata.values())
            membership = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
                EventRecord.event_type == "coin_list",
            ).order_by(EventRecord.id.desc()).limit(1)))
            assert membership["effective_date"] == "2026-01-31"
        await ledger.set_state("crypto", "active", "")
        for day in (date(2026, 2, 4), date(2026, 2, 6)):
            await monitor.record_crypto_day(day, {}, members, histories)
            assert await ledger.state("crypto") == "active"
    finally:
        await db.close()


async def test_comparison_restart_recovers_after_missing_month(tmp_path):
    from sqlalchemy import select

    from mrmrktkt.dashboard.notifications import NotificationCentre

    cfg = V2Config(crypto_swing=CryptoSwingConfig(enabled=True))
    start = date(2026, 3, 1)
    members = ["BTC/USDT"]

    def candles(day, close=100., previous=None):
        bars = [SimpleNamespace(timestamp=datetime.combine(day - timedelta(days=1),
                                datetime.min.time(), UTC), close=close)]
        if previous is not None:
            bars.insert(0, SimpleNamespace(timestamp=datetime.combine(day - timedelta(days=2),
                           datetime.min.time(), UTC), close=previous))
        return {members[0]: bars}

    async def seed_restart(db, sleeve="crypto"):
        async with db.session() as session:
            session.add(SleeveDaily(sleeve=sleeve, date="2026-01-31", value=1000,
                                   cash=1000, benchmark_index=125, btc_index=125))
            if sleeve == "crypto":
                session.add(EventRecord(source="v2-monitor", event_type="crypto_benchmark",
                    headline="crypto:2026-01-31", content_snippet=json.dumps({
                        "benchmark_complete": True, "btc_complete": True, "universe": members})))
            session.add(EventRecord(source="v2-monitor", event_type="comparison_restart",
                headline=sleeve, content_snippet=json.dumps({"resumed_at": "2026-03-01T00:00:00+00:00"})))
            await session.commit()

    db = Database(tmp_path / "missing-month.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"crypto": 1000})
        await seed_restart(db)
        monitor = SleeveMonitor(ledger, None, None, cfg)
        # No February runs or membership records. Each subsequent read contains
        # at most two candles, so the durable comparison must stand on its own.
        for offset in range(366):
            day = start + timedelta(days=offset)
            await monitor.record_crypto_day(day, {}, members, candles(day,
                100. if offset == 0 else 110., None if offset == 0 else 100. if offset == 1 else 110.))
            if offset < 182:
                assert await ledger.state("crypto") == "active"
        async with db.session() as session:
            account = await session.get(Sleeve, "crypto")
            assert (account.state, account.state_reason) == ("paused", "underperformance")
            metadata = {r.headline.split(":", 1)[1]: json.loads(r.content_snippet)
                        for r in await session.scalars(select(EventRecord).where(
                            EventRecord.event_type == "crypto_benchmark").order_by(EventRecord.id))}
            assert metadata[start.isoformat()]["comparison_index"] == 100
            assert metadata[day.isoformat()]["comparison_index"] == pytest.approx(110)
            assert metadata[day.isoformat()]["comparison_complete"] is True
            assert metadata[day.isoformat()]["benchmark_complete"] is False
        # A later gap is not filled with invented zero returns: it invalidates
        # this chain, retaining the pre-086f684 missing-data protection.
        missing_day = day + timedelta(days=3)
        async with db.session() as session:
            account = await session.get(Sleeve, "crypto")
            account.state, account.state_reason = "active", ""
            await session.commit()
        await monitor.record_crypto_day(missing_day, {}, members, candles(missing_day, 110, 110))
        async with db.session() as session:
            account = await session.get(Sleeve, "crypto")
            assert account.state_reason == "benchmark unavailable at required assessment"
    finally:
        await db.close()

    # One durable day-14 problem at launch and restart, including completely
    # failed runs which never reach valuation, followed by an explicit recovery.
    for restart in (False, True):
        db = Database(tmp_path / f"waiting-{restart}.db")
        await db.initialize()
        centre = None
        try:
            ledger = SleeveLedger(db)
            await ledger.initialise({"crypto": 1000, "hold": 1000})
            async with db.session() as session:
                for sleeve in ("crypto", "hold"):
                    account = await session.get(Sleeve, sleeve)
                    account.started_at = datetime.combine(start, datetime.min.time(), UTC)
                await session.commit()
            if restart:
                await seed_restart(db)
                await seed_restart(db, "hold")
            now = datetime.combine(start + timedelta(days=13), datetime.min.time(), UTC)
            sent = []

            async def sender(message, silent=False):
                sent.append(message)
                return True

            centre = NotificationCentre(db, sender, clock=lambda: now)
            await centre.start(run_clock=False)

            class Bars:
                frame = pd.DataFrame()

                async def closes(self, symbols, lookback_days):
                    return self.frame

            bars = Bars()
            monitor = SleeveMonitor(ledger, bars, lambda: [("AAA", 100)], cfg, notifications=centre)
            await monitor.record_crypto_day(start, {}, members, {})
            await monitor.flush_notifications()
            await monitor.check_comparison_waiting("crypto", now.date())
            await centre.flush()
            assert not centre.open_problems()
            now += timedelta(days=1)
            for _ in range(2):
                await monitor.check_comparison_waiting("crypto", now.date())
                # Monday after the 14-day deadline, with no usable stock close.
                await monitor.record_day("hold", date(2026, 3, 16))
                await monitor.flush_notifications()
                await centre.flush()
            problems = centre.open_problems()
            assert {p["key"] for p in problems} == {
                "problem:crypto:comparison_waiting", "problem:hold:comparison_waiting"}
            assert len([message for message in sent
                        if "market data has been incomplete for 14 days" in message]) == 2
            # Required assessment still pauses even though no baseline exists.
            await monitor.record_crypto_day(start + timedelta(days=182), {}, members, {}, finalize=False)
            async with db.session() as session:
                assert (await session.get(Sleeve, "crypto")).state_reason == (
                    "benchmark unavailable at required assessment")
            await monitor.flush_notifications()
            await centre.flush()
            now += timedelta(days=1)
            await monitor.record_crypto_day(now.date(), {}, members, candles(now.date()))
            bars.frame = pd.DataFrame({"AAA": [100.]}, index=pd.to_datetime(["2026-03-16"]))
            await monitor.record_day("hold", date(2026, 3, 16))
            await monitor.flush_notifications()
            await centre.flush()
            assert not [p for p in centre.open_problems() if p["cause"] == "comparison_waiting"]
            assert len([message for message in sent if "comparison with the market can start" in message]) == 2
            async with db.session() as session:
                assert await session.get(SleeveDaily, ("hold", "2026-03-16")) is not None
                account = await session.get(Sleeve, "crypto")
                account.state, account.state_reason = "active", ""
                await session.commit()
            # A late baseline does not postpone the original required market
            # availability check; only the lagging comparison's age restarts.
            await monitor.record_crypto_day(start + timedelta(days=182), {}, members, {}, finalize=False)
            async with db.session() as session:
                assert (await session.get(Sleeve, "crypto")).state_reason == (
                    "benchmark unavailable at required assessment")
            await monitor.flush_notifications()
        finally:
            if centre is not None:
                await centre.stop()
            await db.close()


@pytest.mark.parametrize(("sleeve", "resumed_at", "expected_days"), [
    ("hold", "2026-11-25T20:59:59+00:00", [25, 27, 30]),
    ("hold", "2026-11-25T21:00:00+00:00", [25, 27, 30]),
    ("hold", "2026-11-25T21:00:01+00:00", [27, 30]),
    ("hold", "2026-11-27T18:00:00+00:00", [27, 30]),
    ("hold", "2026-11-27T18:00:01+00:00", [30]),
    ("crypto", "2026-11-27T00:00:00+00:00", [27, 30]),
    ("crypto", "2026-11-27T00:00:01+00:00", [30]),
])
async def test_comparison_restart_uses_actual_stock_and_crypto_close_boundaries(
    tmp_path, sleeve, resumed_at, expected_days,
):
    from mrmrktkt.sleeves.monitor import _close_at, _comparison

    db = Database(tmp_path / "close-boundaries.db")
    await db.initialize()
    try:
        history = [(date(2026, 11, d), 100, 100) for d in (25, 27, 30)]
        async with db.session() as session:
            session.add(EventRecord(source="v2-monitor", event_type="comparison_restart",
                                    headline=sleeve, content_snippet=json.dumps({
                                        "resumed_at": resumed_at, "pause_event_id": 1})))
            await session.commit()
        async with db.session() as session:
            comparison = await _comparison(session, sleeve, history, date(2026, 1, 2))
        assert [d.day for d, _, _ in comparison.history] == expected_days
        # A restart with no new baseline still applies today's drawdown rule.
        assert switch_off_reason([(date(2026, 11, 25), 80, 100)], 100,
            comparison.started, _close_at(sleeve, date(2026, 11, 25)), HoldSleeveConfig(),
            comparison_history=[]) == "drawdown"
    finally:
        await db.close()


@pytest.mark.parametrize("sleeve", ["hold", "crypto"])
@pytest.mark.parametrize("saved_days", [1, 2])
async def test_summary_comparison_needs_two_closes_and_uses_first_saved_value(
    tmp_path, sleeve, saved_days,
):
    db = Database(tmp_path / "comparison.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({sleeve: 1000})
        async with db.session() as session:
            for day, value, benchmark, bitcoin in (
                ("2026-11-24", 1100, 100, 200),
                ("2026-11-25", 1111, 100.4, 201),
            )[:saved_days]:
                session.add(SleeveDaily(
                    sleeve=sleeve, date=day, value=value, cash=1000,
                    benchmark_index=benchmark, btc_index=bitcoin,
                ))
                if sleeve == "crypto":
                    session.add(EventRecord(
                        source="v2-monitor", event_type="crypto_benchmark",
                        headline=f"crypto:{day}",
                        content_snippet=json.dumps({
                            "benchmark_complete": True, "btc_complete": True,
                        }),
                    ))
            await session.commit()
        monitor = SleeveMonitor(
            ledger, None, None, V2Config(crypto_swing=CryptoSwingConfig(enabled=True)),
        )
        summary, = await monitor.summaries()
        assert summary["return_pct"] == pytest.approx(0 if saved_days == 1 else 1)
        if saved_days == 1:
            assert summary["benchmark_return_pct"] is None
            assert summary["btc_return_pct"] is None
            assert summary["relative_return_pts"] is None
        else:
            assert summary["benchmark_return_pct"] == pytest.approx(0.4)
            assert summary["relative_return_pts"] == pytest.approx(0.6)
            if sleeve == "crypto":
                assert summary["btc_return_pct"] == pytest.approx(0.5)
            else:
                assert summary["btc_return_pct"] is None
    finally:
        await db.close()


async def test_paused_rebalance_keeps_exits_and_trims_but_removes_all_buys(tmp_path):
    now = datetime(2026, 11, 2, 16, tzinfo=UTC)
    quantities = {"OFF": 10, "DROP": 10, "TRIM": 60, "TOP": 1}
    orders, notifications = [], []

    class Broker:
        async def get_positions(self):
            return [SimpleNamespace(symbol=s, quantity=q, instrument=Instrument.STOCK)
                    for s, q in quantities.items() if q]

        async def get_open_orders(self):
            return []

        async def place_order(self, order):
            orders.append(order)
            quantities[order.symbol] -= order.quantity
            return BrokerOrder(order_id=str(len(orders)), status=OrderStatus.FILLED,
                               filled_quantity=order.quantity, filled_price=100, timestamp=now,
                               client_order_id=order.client_order_id, symbol=order.symbol,
                               side=order.action.value, quantity=order.quantity)

    class Bars:
        async def closes(self, symbols, lookback_days):
            return pd.DataFrame({s: [50.0, 75.0, 100.0] for s in symbols})

        async def last_prices(self, symbols):
            return dict.fromkeys(symbols, 100.0)

    class Sec:
        async def roe(self, symbols, as_of):
            return {s: RoeResult(s, 0.25, as_of, as_of, "ok") for s in symbols}

    async def notify(message):
        notifications.append(message)

    class Centre:
        send = staticmethod(notify)

        def open_problems(self):
            return []

        async def clear(self, _key):
            pass

    db = Database(tmp_path / "monitor.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hold": 10_000})
        for symbol, quantity in quantities.items():
            await ledger.record_fill("hold", symbol, "buy", quantity, 100, 0, f"seed-{symbol}", now)
        cfg = V2Config(hold=HoldSleeveConfig(holdings=3, keep_rank=3,
                                            momentum_lookback_days=2, momentum_skip_days=0))
        executor = HoldSleeve(cfg, ledger, Broker(), Bars(), Sec(),
                              lambda: [("TRIM", 100), ("TOP", 90), ("NEW", 80), ("DROP", 70)],
                              notifications=Centre())
        executor._clock = lambda: now
        active = await executor.rebalance(dry_run=True, now=now)
        assert {o.reason for o in active.planned} == {
            "exit_off_list", "exit_dropped", "trim", "top_up", "new",
        }
        await ledger.set_state("hold", "paused", "manual")
        paused = await executor.rebalance(dry_run=True, now=now)
        assert paused.aborted_reason is None
        assert paused.planned == [o for o in active.planned if o.side == "sell"]
        report = await executor.rebalance(now=now)
        assert report.aborted_reason is None
        assert report.planned == paused.planned
        assert all(o.action == Action.SELL for o in orders)
        assert {o.symbol for o in orders} == {"OFF", "DROP", "TRIM"}
        assert quantities["TOP"] == 1
        assert "NEW" not in quantities
        await executor.flush_notifications()
        assert len(notifications) == 1
        assert notifications[0].key == "hold:rebalance:2026-11"
        assert "Hold is paused:" in notifications[0].html
    finally:
        await db.close()


@pytest.mark.parametrize("broken_builder", [False, True])
async def test_safety_receipt_warning_crossing_and_builder_failure(tmp_path, monkeypatch, broken_builder):
    from mrmrktkt.dashboard import messages

    db = Database(tmp_path / "safety.db")
    await db.initialize()
    sent, lines, rearmed = [], {}, []

    class Centre:
        async def send(self, message):
            sent.append(message)

        async def add_summary_line(self, key, message, priority=5):
            lines[key] = message

        async def rearm(self, key):
            rearmed.append(key)

    class Bars:
        async def closes(self, symbols, lookback_days):
            return pd.DataFrame({"AAA": [100., 89., 88., 96., 89., 84.]}, index=pd.to_datetime(
                ["2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"]))

    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hold": 1000})
        async with db.session() as session:
            account = await session.get(Sleeve, "hold")
            account.started_at = datetime(2026, 1, 2, tzinfo=UTC)
            await session.commit()
        await ledger.record_fill("hold", "AAA", "buy", 10, 100, 0, "seed", datetime(2026, 1, 2, tzinfo=UTC))
        monitor = SleeveMonitor(ledger, Bars(), lambda: [("AAA", 100)], V2Config(), notifications=Centre())
        for day in (2, 5, 6, 7, 8):
            await monitor.record_day("hold", date(2026, 1, day))
            await asyncio.gather(*monitor._notification_tasks)
        warnings = [message for message in sent if message.key == "warn:hold:drawdown"]
        assert len(warnings) == 2  # Only a recovery below one third rearms a crossing.
        assert warnings[0].silent
        assert "11.0% below its high" in warnings[0].html
        assert "$890" in warnings[0].html and "$1,000" in warnings[0].html
        assert rearmed == ["warn:hold:drawdown"]
        if broken_builder:
            def fail(_facts):
                raise RuntimeError("formatter failed")
            monkeypatch.setattr(messages, "sleeve_auto_paused", fail)
        await monitor.record_day("hold", date(2026, 1, 9))
        await asyncio.gather(*monitor._notification_tasks)
        assert await ledger.state("hold") == "paused"
        async with db.session() as session:
            assert (await session.get(SleeveDaily, ("hold", "2026-01-09"))).value == 840
        pauses = [message for message in sent if message.key == "problem:hold:safety_pause"]
        assert len(pauses) == (0 if broken_builder else 1)
        if pauses:
            assert not pauses[0].silent
            assert "Hold paused itself: down 16.0% from its high" in pauses[0].html
            assert "$840" in pauses[0].html and "$1,000" in pauses[0].html
            assert "limit: 15% down" in pauses[0].html
            assert "Your 1 stock stays" in pauses[0].html
    finally:
        await db.close()



@pytest.fixture
async def control_rig(tmp_path):
    """One real writer and ledger, with event-controlled prices and real SQLite."""
    from mrmrktkt.dashboard.controls import TradingControl

    entered, release = asyncio.Event(), asyncio.Event()

    class Bars:
        async def last_prices(self, symbols):
            entered.set()
            await release.wait()
            return dict.fromkeys(symbols, 120.0)

        async def closes(self, symbols, lookback_days):
            return pd.DataFrame({symbol: [84.] for symbol in symbols},
                                index=pd.to_datetime(["2026-01-09"]))

    db = Database(tmp_path / "control.db")
    await db.initialize()
    ledger = SleeveLedger(db)
    await ledger.initialise({"hold": 1000, "hunt": 300, "crypto": 500})
    await ledger.record_fill("hold", "AAA", "buy", 10, 100, 0, "seed",
                             datetime(2026, 1, 2, tzinfo=UTC))
    async with db.session() as session:
        account = await session.get(Sleeve, "hold")
        account.started_at = datetime(2026, 1, 2, tzinfo=UTC)
        await session.commit()
    monitor = SleeveMonitor(ledger, Bars(), lambda: [("AAA", 100)], V2Config())
    writer = TradingControl(db=db)
    writer.attach(ledger=ledger, monitor=monitor)
    await writer.start()
    yield SimpleNamespace(db=db, ledger=ledger, monitor=monitor, writer=writer,
                          entered=entered, release=release)
    release.set()
    await writer.stop()
    await db.close()


async def test_pause_is_immediate_before_worker_runs(control_rig):
    rig = control_rig
    bot = rig.writer.request("bot", True)
    sleeve = rig.writer.request("hold", True)
    assert rig.writer.paused
    assert not bot.done() and not sleeve.done()
    # The memory overlay returns without yielding to the worker or reading SQLite.
    assert await rig.ledger.state("hold") == "paused"
    assert not sleeve.done()
    await rig.writer.join()
    assert bot.result()["status"] == sleeve.result()["status"] == "saved"
    assert not bot.result()["superseded_by_pause"]
    assert not sleeve.result()["superseded_by_pause"]


async def test_resume_active_strategy_does_not_read_prices_or_reset_high(control_rig):
    rig = control_rig
    async with rig.db.session() as session:
        account = await session.get(Sleeve, "hold")
        account.peak_value = 1200
        await session.commit()
    result = await rig.writer.wait(rig.writer.request("hold", False), timeout=1)
    assert result["status"] == "not_paused"
    assert not rig.entered.is_set()
    async with rig.db.session() as session:
        account = await session.get(Sleeve, "hold")
        assert account.peak_value == 1200 and account.state == "active"


@pytest.mark.parametrize("reason", ["underperformance", "manual", "drawdown",
                                    "valuation unavailable at required assessment"])
async def test_resume_comparison_restart_only_follows_underperformance_and_uses_save_time(
    control_rig, monkeypatch, reason,
):
    from sqlalchemy import select

    from mrmrktkt.dashboard import controls

    rig = control_rig
    clock = [datetime(2026, 11, 25, 20, tzinfo=UTC)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz) if tz else clock[0].replace(tzinfo=None)

    monkeypatch.setattr(controls, "datetime", Clock)
    await rig.writer.wait(rig.writer.request("hold", True, reason=reason), 1)
    resume = rig.writer.request("hold", False)
    await asyncio.wait_for(rig.entered.wait(), 1)
    clock[0] = datetime(2026, 11, 25, 22, tzinfo=UTC)
    rig.release.set()
    assert (await rig.writer.wait(resume, 1))["status"] == "saved"
    async with rig.db.session() as session:
        restart = await session.scalar(select(EventRecord).where(
            EventRecord.event_type == "comparison_restart"))
        resumed = await session.scalar(select(EventRecord).where(
            EventRecord.event_type == "sleeve_resumed"))
        if reason == "underperformance":
            assert restart is not None and restart.headline == "hold"
            assert datetime.fromisoformat(json.loads(restart.content_snippet)["resumed_at"]) == clock[0]
            assert restart.created_at == resumed.created_at
        else:
            assert restart is None


async def test_failed_resume_rolls_back_comparison_restart_with_control_state(control_rig, monkeypatch):
    from sqlalchemy import select

    rig = control_rig
    await rig.writer.wait(rig.writer.request("hold", True, reason="underperformance"), 1)
    rig.release.set()
    fail_next_control_commit(rig.db, monkeypatch)
    result = await rig.writer.wait(rig.writer.request("hold", False), 1)
    assert result["status"] == "failed"
    async with rig.db.session() as session:
        assert await session.scalar(select(EventRecord.id).where(
            EventRecord.event_type.in_(("comparison_restart", "sleeve_resumed")))) is None
        account = await session.get(Sleeve, "hold")
        assert account.state == "paused" and account.state_reason == "underperformance"


async def test_restart_clears_old_warning_and_rearms_new_comparison(control_rig):
    from sqlalchemy import select

    from mrmrktkt.sleeves.monitor import _comparison

    rig = control_rig
    sent, summaries, rearmed = [], {}, []
    key = "warn:hold:underperformance"

    class Centre:
        async def send(self, message):
            sent.append(message)

        async def add_summary_line(self, key, message, priority=5):
            summaries[key] = message

        async def rearm(self, key):
            rearmed.append(key)

        async def clear(self, key):
            pass

    rig.monitor.notifications = Centre()
    async with rig.db.session() as session:
        session.add(EventRecord(source="v2-monitor", event_type="safety_warning", headline=key,
                                content_snippet=json.dumps({"warned": True})))
        await session.commit()
    await rig.writer.wait(rig.writer.request("hold", True, reason="underperformance"), 1)
    rig.release.set()
    await rig.writer.wait(rig.writer.request("hold", False), 1)
    await rig.monitor.flush_notifications()
    assert rearmed == [key] and summaries[key].html == ""
    async with rig.db.session() as session:
        comparison = await _comparison(session, "hold", [], date(2026, 1, 2))
    started = comparison.start_date("hold")
    # A notice queued before resume is discarded, including a stale pause.
    await rig.monitor._safety_notice("hold", started, "underperformance", 1000, 1000,
                                    [(date(2026, 1, 2), 1000, 100), (started, 1000, 108)],
                                    date(2026, 1, 2), rig.monitor.cfg.hold, False)
    assert sent == []
    # A brand-new period with no close must clear/rearm without indexing an empty history.
    await rig.monitor._safety_notice("hold", started, None, 1000, 1000, [], started,
                                    rig.monitor.cfg.hold, True,
                                    comparison_restart_id=comparison.restart_id)
    assert sent == [] and rearmed == [key]
    warning_day = started + timedelta(days=160)
    history = [(started + timedelta(days=1), 1000, 108), (warning_day, 1000, 112.32)]
    await rig.monitor._safety_notice("hold", warning_day, None, 1000, 1000, history, started,
                                    rig.monitor.cfg.hold, True,
                                    comparison_restart_id=comparison.restart_id)
    assert len(sent) == 1 and sent[0].key == key
    assert "4.0% behind" in sent[0].html
    async with rig.db.session() as session:
        warning = await session.scalar(select(EventRecord).where(
            EventRecord.event_type == "safety_warning", EventRecord.headline == key,
        ).order_by(EventRecord.id.desc()))
        assert json.loads(warning.content_snippet) == {
            "warned": True, "comparison_restart_id": comparison.restart_id,
        }


async def test_later_pause_supersedes_resume_waiting_for_prices(control_rig):
    rig = control_rig
    await rig.writer.wait(rig.writer.request("hold", True), timeout=1)
    resume = rig.writer.request("hold", False)
    await asyncio.wait_for(rig.entered.wait(), 1)
    pause = rig.writer.request("hold", True)
    assert await rig.ledger.state("hold") == "paused"
    rig.release.set()
    await rig.writer.join()
    assert resume.result()["status"] == "superseded"
    assert pause.result()["status"] == "saved"
    async with rig.db.session() as session:
        account = await session.get(Sleeve, "hold")
        assert account.state == "paused" and account.peak_value == 1000


async def test_resume_price_timeout_leaves_worker_free(control_rig, monkeypatch):
    rig = control_rig
    monkeypatch.setattr(rig.writer, "resume_timeout", 0.02)
    await rig.writer.wait(rig.writer.request("hold", True), timeout=1)
    resume = rig.writer.request("hold", False)
    await asyncio.wait_for(rig.entered.wait(), 1)
    result = await rig.writer.wait(resume, timeout=1)
    assert result["status"] == "failed"
    assert not rig.release.is_set()
    following = await rig.writer.wait(rig.writer.request("bot", True), timeout=1)
    assert following["status"] == "saved"
    async with rig.db.session() as session:
        account = await session.get(Sleeve, "hold")
        assert account.state == "paused" and account.peak_value == 1000



@pytest.mark.parametrize("saved_pause", [False, True])
async def test_two_resumes_and_cancelled_caller_end_consistently(control_rig, monkeypatch, saved_pause):
    from contextlib import asynccontextmanager

    rig = control_rig
    if not saved_pause:
        fail_next_control_commit(rig.db, monkeypatch)
    pause = await rig.writer.wait(rig.writer.request("hold", True), timeout=1)
    assert pause["status"] == ("saved" if saved_pause else "not_saved")
    entered_commit, release_commit = asyncio.Event(), asyncio.Event()
    original_session = rig.db.session
    block_once = True

    @asynccontextmanager
    async def blocked_resume_commit():
        nonlocal block_once
        async with original_session() as session:
            commit = session.commit

            async def delayed_commit():
                nonlocal block_once
                if block_once:
                    block_once = False
                    entered_commit.set()
                    await release_commit.wait()
                await commit()

            session.commit = delayed_commit
            yield session

    monkeypatch.setattr(rig.db, "session", blocked_resume_commit)
    rig.release.set()
    first = rig.writer.request("hold", False)
    caller = asyncio.create_task(rig.writer.wait(first, timeout=12))
    try:
        await asyncio.wait_for(entered_commit.wait(), 1)
        second = rig.writer.request("hold", False)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert not first.cancelled()
        release_commit.set()
        await rig.writer.join()
        assert first.result()["status"] == "superseded"
        assert second.result()["status"] == "not_paused"
        assert await rig.ledger.state("hold") == "active"
        async with rig.db.session() as session:
            account = await session.get(Sleeve, "hold")
            assert account.state == "active" and account.peak_value == 1200
    finally:
        release_commit.set()
        await asyncio.gather(caller, return_exceptions=True)


def fail_next_control_commit(db, monkeypatch):
    """Fail a real transaction once; all reads and subsequent writes stay real."""
    from contextlib import asynccontextmanager

    original = db.session
    failed = False

    @asynccontextmanager
    async def session_with_failure():
        nonlocal failed
        async with original() as session:
            commit = session.commit

            async def fail_once():
                nonlocal failed
                if not failed:
                    failed = True
                    raise OSError("one failed control commit")
                await commit()

            session.commit = fail_once
            yield session

    monkeypatch.setattr(db, "session", session_with_failure)


@pytest.mark.parametrize("failed_automatic_save", [False, True])
async def test_failed_strategy_pause_is_retried_and_survives_restart(
    control_rig, monkeypatch, failed_automatic_save,
):
    from mrmrktkt.dashboard.controls import TradingControl

    rig = control_rig
    fail_next_control_commit(rig.db, monkeypatch)
    result = await rig.writer.wait(rig.writer.request("hold", True), timeout=1)
    assert result["status"] == "not_saved"
    assert await rig.ledger.state("hold") == "paused"
    async with rig.db.session() as session:
        assert (await session.get(Sleeve, "hold")).state == "active"
    if failed_automatic_save:
        fail_next_control_commit(rig.db, monkeypatch)
        await rig.monitor.record_day("hold", date(2026, 1, 9))
        async with rig.db.session() as session:
            assert (await session.get(Sleeve, "hold")).state == "active"
        assert await rig.ledger.state("hold") == "paused"
    # Any later request wakes pending saves without waiting for the retry timer.
    await rig.writer.wait(rig.writer.request("bot", True), timeout=1)
    await rig.writer.join()
    await rig.writer.stop()
    ledger = SleeveLedger(rig.db)
    restarted = TradingControl(db=rig.db)
    restarted.attach(ledger=ledger, monitor=rig.monitor)
    try:
        await restarted.start()
        assert await ledger.state("hold") == "paused"
        async with rig.db.session() as session:
            assert (await session.get(Sleeve, "hold")).state == "paused"
    finally:
        await restarted.stop()



@pytest.mark.parametrize("waiting_at", ["prices", "commit_cleanup"])
async def test_daily_safety_assessment_waits_for_resume(control_rig, monkeypatch, waiting_at):
    from contextlib import asynccontextmanager

    rig = control_rig
    entered_cleanup, release_cleanup = asyncio.Event(), asyncio.Event()
    if waiting_at == "prices":
        fail_next_control_commit(rig.db, monkeypatch)
        expected_pause = "not_saved"
    else:
        expected_pause = "saved"
    assert (await rig.writer.wait(rig.writer.request("hold", True), timeout=1))["status"] == expected_pause

    if waiting_at == "commit_cleanup":
        original_session = rig.db.session
        block_once = True

        @asynccontextmanager
        async def delayed_resume_cleanup():
            nonlocal block_once
            async with original_session() as session:
                commit = session.commit
                committed = False

                async def observed_commit():
                    nonlocal committed
                    await commit()
                    committed = True

                session.commit = observed_commit
                yield session
                if committed and block_once:
                    block_once = False
                    entered_cleanup.set()
                    await release_cleanup.wait()

        monkeypatch.setattr(rig.db, "session", delayed_resume_cleanup)
        rig.release.set()

    resume = rig.writer.request("hold", False)
    try:
        await asyncio.wait_for(
            (rig.entered if waiting_at == "prices" else entered_cleanup).wait(), 1)
        assessment = asyncio.create_task(rig.monitor.record_day("hold", date(2026, 1, 9)))
        await asyncio.sleep(0)
        assert not assessment.done()
        rig.release.set()
        release_cleanup.set()
        await rig.writer.join()
        assert resume.result()["status"] == "saved"
        await assessment
        assert await rig.ledger.state("hold") == "paused"
        async with rig.db.session() as session:
            account = await session.get(Sleeve, "hold")
            assert account.state_reason == "drawdown"
            assert account.peak_value == 1200
        # A later owner request must observe the automatic event's newer ID.
        later = await rig.writer.wait(rig.writer.request("hold", False), timeout=1)
        assert later["status"] == "saved"
        assert await rig.ledger.state("hold") == "active"
    finally:
        rig.release.set()
        release_cleanup.set()


@pytest.mark.parametrize("outcome", ["failed", "timeout", "superseded"])
async def test_unsaved_pause_survives_unsuccessful_resume_and_restart(
    control_rig, monkeypatch, outcome,
):
    from mrmrktkt.dashboard.controls import TradingControl

    rig = control_rig
    fail_next_control_commit(rig.db, monkeypatch)
    assert (await rig.writer.wait(rig.writer.request("hold", True), timeout=1))["status"] == "not_saved"
    if outcome == "failed":
        async def unavailable_prices(_symbols):
            raise ValueError("prices unavailable")
        monkeypatch.setattr(rig.monitor.bars, "last_prices", unavailable_prices)
    elif outcome == "timeout":
        monkeypatch.setattr(rig.writer, "resume_timeout", 0.02)
    resume = rig.writer.request("hold", False)
    if outcome == "superseded":
        await asyncio.wait_for(rig.entered.wait(), 1)
        # A safety intent whose save has not succeeded cannot retire this retry.
        rig.writer.automatic_pause("hold")
        rig.release.set()
    result = await rig.writer.wait(resume, timeout=1)
    assert result["status"] == ("superseded" if outcome == "superseded" else "failed")
    assert "hold" in rig.writer._pending
    assert await rig.ledger.state("hold") == "paused"
    async with rig.db.session() as session:
        assert (await session.get(Sleeve, "hold")).state == "active"
    await rig.writer.retry()
    await rig.writer.stop()
    restarted_ledger = SleeveLedger(rig.db)
    restarted = TradingControl(ledger=restarted_ledger)
    try:
        await restarted.start()
        assert await restarted_ledger.state("hold") == "paused"
    finally:
        await restarted.stop()


@pytest.mark.parametrize("stalled_at", ["entry", "read", "commit", "cleanup", "body_and_cleanup"])
async def test_database_deadline_releases_worker_for_following_pause(
    control_rig, monkeypatch, stalled_at,
):
    from contextlib import asynccontextmanager

    from mrmrktkt.dashboard import controls

    rig = control_rig
    assert (await rig.writer.wait(rig.writer.request("bot", True), timeout=1))["status"] == "saved"
    monkeypatch.setattr(controls, "DATABASE_TIMEOUT_SECONDS", 0.03)
    monkeypatch.setattr(rig.writer, "resume_timeout", 1)
    original_session = rig.db.session
    stalled = False
    stalled_cleanup = False
    entered = asyncio.Event()

    async def stall_once():
        nonlocal stalled
        if not stalled:
            stalled = True
            entered.set()
            await asyncio.Event().wait()

    @asynccontextmanager
    async def stalled_session():
        nonlocal stalled_cleanup
        if stalled_at == "entry":
            await stall_once()
        async with original_session() as session:
            scalar, commit = session.scalar, session.commit
            committed = False
            saving = False

            async def read(*args, **kwargs):
                if stalled_at == "read":
                    await stall_once()
                return await scalar(*args, **kwargs)

            async def save():
                nonlocal committed, saving
                saving = True
                if stalled_at in {"commit", "body_and_cleanup"}:
                    await stall_once()
                await commit()
                committed = True

            session.scalar, session.commit = read, save
            try:
                yield session
            finally:
                if stalled_at == "body_and_cleanup" and saving and not stalled_cleanup:
                    stalled_cleanup = True
                    await asyncio.Event().wait()
            if stalled_at == "cleanup" and committed:
                await stall_once()

    monkeypatch.setattr(rig.db, "session", stalled_session)
    resume = rig.writer.request("bot", False)
    await asyncio.wait_for(entered.wait(), 1)
    pause = rig.writer.request("bot", True)
    result = await rig.writer.wait(resume, timeout=1)
    assert result["status"] == "failed" and result["timed_out"]
    assert not rig.writer._worker.done()
    following = await rig.writer.wait(pause, timeout=1)
    assert following["status"] == "saved" and following["persistent"]
    await asyncio.wait_for(rig.writer.stop(), 1)
    assert rig.writer._worker.done()


@pytest.mark.parametrize(("following", "saved_pause"), [
    ("immediate", True), ("retry", True), ("idle", True), ("unrelated", True),
    ("retry", False), ("resume", False), ("pause", False),
])
async def test_timed_out_committed_resume_is_reconciled_before_next_write(
    control_rig, monkeypatch, following, saved_pause,
):
    from contextlib import asynccontextmanager

    from sqlalchemy import select

    from mrmrktkt.dashboard import controls
    from mrmrktkt.dashboard.v2_data import load_rows

    rig = control_rig
    if not saved_pause:
        fail_next_control_commit(rig.db, monkeypatch)
    assert (await rig.writer.wait(rig.writer.request("hold", True), timeout=1))["status"] == (
        "saved" if saved_pause else "not_saved")
    rig.release.set()
    monkeypatch.setattr(controls, "DATABASE_TIMEOUT_SECONDS", 0.03)
    if following == "idle":
        monkeypatch.setattr(rig.writer, "retry_interval", 0.01)
    original_session = rig.db.session
    original_latest = rig.writer._latest
    original_committed = rig.writer._resume_committed
    stalled = False
    readable, reconciled = asyncio.Event(), asyncio.Event()
    if following == "immediate":
        readable.set()

    async def latest(session, target):
        if target == "hold" and stalled and not readable.is_set():
            raise OSError("Control read temporarily unavailable")
        return await original_latest(session, target)

    def committed(request, event_id, reason):
        original_committed(request, event_id, reason)
        reconciled.set()

    monkeypatch.setattr(rig.writer, "_latest", latest)
    monkeypatch.setattr(rig.writer, "_resume_committed", committed)

    @asynccontextmanager
    async def committed_without_answer():
        nonlocal stalled
        async with original_session() as session:
            commit = session.commit
            saved = False

            async def save():
                nonlocal saved
                await commit()
                saved = True

            session.commit = save
            yield session
            if saved and not stalled:
                stalled = True
                await asyncio.Event().wait()

    monkeypatch.setattr(rig.db, "session", committed_without_answer)
    result = await rig.writer.wait(rig.writer.request("hold", False), timeout=1)
    assert result["status"] == "failed" and result["timed_out"]
    if following != "immediate":
        assert result["state"] == "paused" and not result["persistent"]
        assert "could not be confirmed" in result["detail"]
        assert await rig.ledger.state("hold") == "paused"
        assert ("hold" in rig.writer._pending) is (not saved_pause)
        assert "hold" in rig.writer._uncertain
    async with rig.db.session() as session:
        assert (await session.get(Sleeve, "hold")).state == "active"
    readable.set()
    if following == "retry":
        await rig.writer.retry()
    elif following == "unrelated":
        await rig.writer.wait(rig.writer.request("bot", True), timeout=1)
    elif following in {"resume", "pause"}:
        future = rig.writer.request("hold", following == "pause")
        if following == "pause":
            assert await rig.ledger.state("hold") == "paused"
        result = await rig.writer.wait(future, timeout=1)
        assert result["status"] == ("saved" if following == "pause" else "not_paused")
    await asyncio.wait_for(reconciled.wait(), 1)
    assert "hold" not in rig.writer._pending
    assert "hold" not in rig.writer._uncertain
    assert await rig.ledger.state("hold") == ("paused" if following == "pause" else "active")
    rows = await load_rows(SimpleNamespace(
        config=SimpleNamespace(v2=V2Config(enabled=True)), sleeve_ledger=rig.ledger,
    ))
    account = next(account for account in rows["accounts"] if account["name"] == "hold")
    assert account["state"] == ("paused" if following == "pause" else "active")
    async with rig.db.session() as session:
        events = list(await session.scalars(select(EventRecord).where(
            EventRecord.source == "v2-controls", EventRecord.headline == "hold",
        ).order_by(EventRecord.id)))
        assert [event.event_type for event in events] == (
            (["sleeve_paused"] if saved_pause else []) + ["sleeve_resumed"]
            + (["sleeve_paused"] if following == "pause" else []))


@pytest.mark.parametrize("paused_at_start", [True, False])
async def test_assessment_started_before_resume_uses_its_original_high(
    control_rig, monkeypatch, paused_at_start,
):
    rig = control_rig
    if paused_at_start:
        await rig.writer.wait(rig.writer.request("hold", True), timeout=1)
    fetching, release_close = asyncio.Event(), asyncio.Event()

    async def older_closes(symbols, _lookback):
        fetching.set()
        await release_close.wait()
        return pd.DataFrame({symbol: [90. if paused_at_start else 84.] for symbol in symbols},
                            index=pd.to_datetime(["2026-01-09"]))

    monkeypatch.setattr(rig.monitor.bars, "closes", older_closes)
    assessment = asyncio.create_task(rig.monitor.record_day("hold", date(2026, 1, 9)))
    try:
        await asyncio.wait_for(fetching.wait(), 1)
        resume = rig.writer.request("hold", False)
        await asyncio.sleep(0)
        assert not rig.entered.is_set()
        release_close.set()
        rig.release.set()
        await assessment
        result = await rig.writer.wait(resume, timeout=1)
        assert result["status"] == ("saved" if paused_at_start else "superseded")
        async with rig.db.session() as session:
            account = await session.get(Sleeve, "hold")
            assert account.peak_value == (1200 if paused_at_start else 1000)
            assert account.state == ("active" if paused_at_start else "paused")
            assert account.state_reason == ("" if paused_at_start else "drawdown")
            assert (await session.get(SleeveDaily, ("hold", "2026-01-09"))).value == (
                900 if paused_at_start else 840)
    finally:
        release_close.set()
        rig.release.set()
        await assessment


async def test_resume_lock_timeout_does_not_delay_pause(control_rig, monkeypatch):
    rig = control_rig
    monkeypatch.setattr(rig.writer, "resume_timeout", 0.02)
    await rig.writer.wait(rig.writer.request("hold", True), timeout=1)
    async with rig.monitor._lock:
        result = await rig.writer.wait(rig.writer.request("hold", False), timeout=1)
        assert result["status"] == "failed" and result["timed_out"]
        pause = rig.writer.request("hold", True)
        assert await rig.ledger.state("hold") == "paused"
        assert (await rig.writer.wait(pause, timeout=1))["status"] == "saved"


@pytest.mark.parametrize("read", ["positions", "value"])
async def test_valuation_database_read_and_cleanup_cannot_hold_worker(control_rig, monkeypatch, read):
    from contextlib import asynccontextmanager

    rig = control_rig
    await rig.writer.wait(rig.writer.request("hold", True), timeout=1)
    rig.release.set()
    monkeypatch.setattr(rig.writer, "resume_timeout", 0.03)
    original_session = rig.db.session
    entered = asyncio.Event()

    @asynccontextmanager
    async def stalled_valuation_session():
        async with original_session() as session:
            stalled = False
            method = "scalars" if read == "positions" else "execute"
            original = getattr(session, method)

            async def stalled_read(*args, **kwargs):
                nonlocal stalled
                if asyncio.current_task() in rig.writer._valuations:
                    stalled = True
                    entered.set()
                    await asyncio.Event().wait()
                return await original(*args, **kwargs)

            setattr(session, method, stalled_read)
            try:
                yield session
            finally:
                if stalled:
                    await asyncio.Event().wait()

    monkeypatch.setattr(rig.db, "session", stalled_valuation_session)
    resume = rig.writer.request("hold", False)
    await asyncio.wait_for(entered.wait(), 1)
    result = await rig.writer.wait(resume, timeout=1)
    assert result["status"] == "failed" and result["timed_out"]
    assert (await rig.writer.wait(rig.writer.request("hold", True), timeout=1))["status"] == "saved"
    await asyncio.wait_for(rig.writer.stop(), 1)
    assert not rig.writer._valuations
    await asyncio.wait_for(rig.db.close(), 1)


@pytest.mark.parametrize("failure_at", ["handling", "result"])
async def test_worker_continues_after_unexpected_request_exception(control_rig, monkeypatch, failure_at):
    rig = control_rig
    original = rig.writer._handle if failure_at == "handling" else rig.writer._result
    failed = False

    if failure_at == "handling":
        async def broken(request):
            nonlocal failed
            if not failed:
                failed = True
                raise RuntimeError("unexpected request failure")
            return await original(request)
    else:
        def broken(request, status, **extra):
            nonlocal failed
            if not failed:
                failed = True
                raise RuntimeError("unexpected result failure")
            return original(request, status, **extra)
    monkeypatch.setattr(rig.writer, "_handle" if failure_at == "handling" else "_result", broken)
    result = await rig.writer.wait(rig.writer.request("bot", True), timeout=1)
    assert result["status"] == "failed"
    assert rig.writer.paused
    following = await rig.writer.wait(rig.writer.request("hold", True), timeout=1)
    assert following["status"] == "saved"
    async with rig.db.session() as session:
        latest = await rig.writer._latest(session, "bot")
        assert latest.event_type == "global_paused"


async def test_finished_worker_is_restarted_once(control_rig):
    rig = control_rig
    previous = rig.writer._worker
    previous.cancel()
    with pytest.raises(asyncio.CancelledError):
        await previous
    first = rig.writer.request("bot", True)
    replacement = rig.writer._worker
    second = rig.writer.request("hold", True)
    assert replacement is rig.writer._worker and replacement is not previous
    await rig.writer.join()
    assert first.result()["status"] == second.result()["status"] == "saved"


async def test_stop_cancels_stalled_worker_and_settles_queued_requests(control_rig, monkeypatch):
    from contextlib import asynccontextmanager

    from mrmrktkt.dashboard import controls

    rig = control_rig
    await rig.writer.wait(rig.writer.request("bot", True), timeout=1)
    monkeypatch.setattr(controls, "STOP_TIMEOUT_SECONDS", 0.02)
    entered = asyncio.Event()

    @asynccontextmanager
    async def stalled_session():
        entered.set()
        await asyncio.Event().wait()
        yield

    monkeypatch.setattr(rig.db, "session", stalled_session)
    resume = rig.writer.request("bot", False)
    await asyncio.wait_for(entered.wait(), 1)
    pause = rig.writer.request("bot", True)
    await asyncio.wait_for(rig.writer.stop(), 1)
    assert rig.writer._worker.cancelled()
    assert resume.result()["status"] == pause.result()["status"] == "failed"
    assert rig.writer.paused
    await asyncio.wait_for(rig.writer.join(), 1)
    await asyncio.wait_for(rig.db.close(), 1)


@pytest.mark.parametrize("target", ["bot", "hold"])
async def test_shutdown_drops_failed_pause_replaced_by_committed_resume(monkeypatch, target):
    from contextlib import asynccontextmanager

    from mrmrktkt.dashboard import controls

    db = Database(Path(":memory:"))
    await db.initialize()
    ledger = SleeveLedger(db)
    await ledger.initialise({"hold": 1000})
    monitor = SleeveMonitor(ledger, None, None, V2Config())
    writer = controls.TradingControl(ledger=ledger, monitor=monitor)
    committed, release = asyncio.Event(), asyncio.Event()
    try:
        assert await writer.start()
        fail_next_control_commit(db, monkeypatch)
        pause = await writer.wait(writer.request(target, True), timeout=1)
        assert pause["status"] == "not_saved"
        monkeypatch.setattr(controls, "STOP_TIMEOUT_SECONDS", 0.05)
        original_session = db.session

        @asynccontextmanager
        async def stalled_cleanup():
            async with original_session() as session:
                commit = session.commit
                saved = False

                async def save():
                    nonlocal saved
                    await commit()
                    saved = True

                session.commit = save
                yield session
                if saved and not committed.is_set():
                    committed.set()
                    await release.wait()

        monkeypatch.setattr(db, "session", stalled_cleanup)
        resume = writer.request(target, False)
        await asyncio.wait_for(committed.wait(), 1)
        assert target in writer._uncertain and writer._last_resume[target] == 0
        await asyncio.wait_for(writer.stop(), 1)
        assert writer._worker.cancelled() and resume.done()
        assert target not in writer._pending and target not in writer._uncertain
        await asyncio.wait_for(writer.join(), 1)
        async with db.session() as session:
            events = list(await session.scalars(writer._events(target).order_by(EventRecord.id)))
        assert [event.event_type for event in events] == [
            "global_resumed" if target == "bot" else "sleeve_resumed",
        ]
        restarted_ledger = SleeveLedger(db)
        restarted = controls.TradingControl(ledger=restarted_ledger)
        try:
            assert await restarted.start()
            assert not restarted.paused
            assert await restarted_ledger.state("hold") == "active"
        finally:
            await restarted.stop()
    finally:
        release.set()
        await db.close()


@pytest.mark.parametrize("finish_current", [True, False])
async def test_shutdown_saves_latest_pause_after_committed_resume(
    control_rig, monkeypatch, finish_current,
):
    from contextlib import asynccontextmanager

    from sqlalchemy import select

    from mrmrktkt.dashboard import controls

    rig = control_rig
    await rig.writer.wait(rig.writer.request("bot", True), timeout=1)
    monkeypatch.setattr(controls, "STOP_TIMEOUT_SECONDS", 0.05)
    original_session = rig.db.session
    committed, release = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def stalled_cleanup():
        async with original_session() as session:
            commit = session.commit
            saved = False

            async def save():
                nonlocal saved
                await commit()
                saved = True

            session.commit = save
            yield session
            if saved and not committed.is_set():
                committed.set()
                await release.wait()

    monkeypatch.setattr(rig.db, "session", stalled_cleanup)
    resume = rig.writer.request("bot", False)
    await asyncio.wait_for(committed.wait(), 1)
    abandoned_resume = rig.writer.request("bot", False)
    pause = rig.writer.request("bot", True)
    sleeve_pause = rig.writer.request("hold", True)
    assert rig.writer.paused and await rig.ledger.state("hold") == "paused"
    stopping = asyncio.create_task(rig.writer.stop())
    if finish_current:
        release.set()
    await asyncio.wait_for(stopping, 1)
    assert resume.done() and abandoned_resume.result()["status"] == "failed"
    assert pause.result()["status"] == sleeve_pause.result()["status"] == "saved"
    assert rig.writer.paused and rig.writer._worker.done()
    await asyncio.wait_for(rig.writer.join(), 1)
    async with rig.db.session() as session:
        events = list(await session.scalars(select(EventRecord).where(
            EventRecord.source == "v2-controls",
            EventRecord.event_type.in_(("global_paused", "global_resumed")),
        ).order_by(EventRecord.id)))
    assert [event.event_type for event in events] == [
        "global_paused", "global_resumed", "global_paused",
    ]
    restarted_ledger = SleeveLedger(rig.db)
    restarted = controls.TradingControl(ledger=restarted_ledger)
    try:
        assert await restarted.start()
        assert restarted.paused
        assert await restarted_ledger.state("hold") == "paused"
    finally:
        await restarted.stop()


@pytest.mark.parametrize("sleeve", ["hold", "hunt"])
async def test_unpriced_stock_pauses_after_five_skipped_trading_days(tmp_path, sleeve):
    from sqlalchemy import select

    from mrmrktkt.dashboard.controls import TradingControl
    from mrmrktkt.dashboard.notification_snapshots import MorningSnapshots
    from mrmrktkt.dashboard.notifications import NotificationCentre
    from mrmrktkt.dashboard.telegram_commands import V2Commands

    class Bars:
        async def closes(self, symbols, lookback_days):
            days = pd.date_range("2026-01-07", "2026-01-14")
            return pd.DataFrame({symbol: [float("nan") if symbol == "AAA" and d.day > 7
                                          else 100. for d in days] for symbol in symbols}, index=days)

        async def daily_bars(self, symbols, lookback_days):
            return await self.closes(symbols, lookback_days), pd.DataFrame()

    db = Database(tmp_path / f"skipped-{sleeve}.db")
    await db.initialize()
    now = datetime(2026, 1, 7, 22, tzinfo=UTC)
    sent = []

    async def sender(message, silent=False):
        sent.append(message)
        return True

    centre = NotificationCentre(db, sender, clock=lambda: now)
    ledger = SleeveLedger(db)
    await ledger.initialise({sleeve: 1000})
    cfg = V2Config(enabled=True)
    cfg.hunt.enabled = sleeve == "hunt"
    try:
        async with db.session() as session:
            (await session.get(Sleeve, sleeve)).started_at = datetime(2025, 1, 1, tzinfo=UTC)
            await session.commit()
        await ledger.record_fill(sleeve, "AAA", "buy", 2, 100, 0, "seed", now)
        monitor = SleeveMonitor(ledger, Bars(), lambda: [("BBB", 100)], cfg, notifications=centre)
        writer = TradingControl(ledger=ledger, monitor=monitor)
        await writer.start()
        await centre.start(run_clock=False)
        await monitor.record_day(sleeve, now.date())
        await monitor.flush_notifications()
        for count, day in enumerate((8, 9, 12, 13, 14), 1):
            now = now.replace(day=day)
            # A new monitor, and duplicate same-day runs, must retain one daily count.
            monitor = SleeveMonitor(ledger, Bars(), lambda: [("BBB", 100)], cfg, notifications=centre)
            for _ in range(2):
                await monitor.record_day(sleeve, now.date())
                await monitor.flush_notifications()
            await centre.flush()
            if count == 2:
                await monitor.record_day(sleeve, date(2026, 1, 10))  # Saturday is not an assessment.
                await monitor.record_day(sleeve, date(2026, 1, 11))
                snapshots = MorningSnapshots(db, cfg, lambda: now)
                await snapshots.refresh(centre)
                await centre.flush()
                issues = [p for p in centre.open_problems() if p["cause"] == "valuation_unavailable"]
                assert len(issues) == 1 and issues[0]["facts"]["symbols"] == ["AAA"]
                assert not any(p["key"] == f"close:{sleeve}" for p in centre.open_problems())
                summaries = await snapshots.build_messages(centre)
                assert any("AAA" in msg.html and "2 trading days" in msg.html for msg in summaries)
                health = await V2Commands(SimpleNamespace(
                    db=db, config=SimpleNamespace(v2=cfg), notifications=centre, system_state={}), None).health()
                assert "AAA" in health.html and "2 trading days" in health.html
            if count < 5:
                assert await ledger.state(sleeve) == "active"
                assert not writer.is_paused(sleeve)
        async with db.session() as session:
            account = await session.get(Sleeve, sleeve)
            assert (account.state, account.state_reason) == (
                "paused", "valuation unavailable at required assessment")
            assert len(list(await session.scalars(select(SleeveDaily)))) == 1
            pauses = list(await session.scalars(select(EventRecord).where(
                EventRecord.event_type == "sleeve_paused")))
            assert len(pauses) == 1
        assert writer.is_paused(sleeve)
        name = "Hunting" if sleeve == "hunt" else "Hold"
        assert any(f"{name} paused for buying: a holding could not be valued for 5 trading days" in msg
                   and "AAA" in msg for msg in sent)
    finally:
        await monitor.flush_notifications()
        await writer.stop()
        await centre.stop()
        await db.close()


async def test_unpriced_stock_drawdown_uses_last_usable_partial_close(tmp_path):
    class Bars:
        async def closes(self, symbols, lookback_days):
            return pd.DataFrame({"AAA": [100., float("nan"), float("nan")],
                                 "BBB": [100., 120., float("nan")],
                                 "CCC": [100., 100., 1.], "SPY": [100.] * 3},
                                index=pd.to_datetime(["2026-01-07", "2026-01-08", "2026-01-09"]))

    db = Database(tmp_path / "partial-drawdown.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hold": 1000})
        async with db.session() as session:
            (await session.get(Sleeve, "hold")).started_at = datetime(2026, 1, 7, tzinfo=UTC)
            await session.commit()
        for symbol, quantity in (("AAA", 2), ("BBB", 2), ("CCC", 6)):
            await ledger.record_fill("hold", symbol, "buy", quantity, 100, 0, symbol,
                                     datetime(2026, 1, 7, tzinfo=UTC))
        monitor = SleeveMonitor(ledger, Bars(), lambda: [("SPY", 100)], V2Config())
        for day in (7, 8, 9):
            await monitor.record_day("hold", date(2026, 1, day))
        async with db.session() as session:
            account = await session.get(Sleeve, "hold")
            assert (account.state, account.state_reason) == ("paused", "drawdown")
            from sqlalchemy import select
            pause = await session.scalar(select(EventRecord).where(EventRecord.event_type == "sleeve_paused"))
            assert json.loads(pause.content_snippet)["value"] == pytest.approx(446.)
            assert await session.get(SleeveDaily, ("hold", "2026-01-09")) is None
    finally:
        await db.close()
