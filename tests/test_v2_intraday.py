"""Dashboard intraday values and read-only daily Hold rankings; all data is fake."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import select

from mrmrktkt.core.config import HoldSleeveConfig, V2Config
from mrmrktkt.data.sec_fundamentals import RoeResult
from mrmrktkt.sleeves.engine_v2 import V2Engine
from mrmrktkt.sleeves.hold_sleeve import HoldSleeve
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import (
    EventRecord,
    Sleeve,
    SleeveDaily,
    SleevePosition,
    SleeveTransaction,
)


class RankingBroker:
    def __init__(self):
        self.reads = 0
        self.unavailable = False
        self.placed = []
        self.cancelled = []

    async def get_open_orders(self):
        return []

    async def get_positions(self):
        self.reads += 1
        if self.unavailable:
            raise RuntimeError("positions unavailable")
        return []

    async def place_order(self, order):
        self.placed.append(order)
        raise AssertionError("Ranking must never place orders")

    async def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        raise AssertionError("Ranking must never cancel orders")


class RankingBars:
    async def closes(self, symbols, lookback_days):
        return pd.DataFrame({symbol: [50.0, 75.0, 100.0] for symbol in symbols})

    async def last_prices(self, symbols):
        return dict.fromkeys(symbols, 100.0)


class RankingSec:
    async def roe(self, symbols, as_of):
        return {symbol: RoeResult(symbol, 0.25, as_of, as_of, "ok") for symbol in symbols}


@pytest.fixture
async def ranking_env(tmp_path):
    db = Database(tmp_path / "rankings.db")
    await db.initialize()
    ledger = SleeveLedger(db)
    await ledger.initialise({"hold": 1_000, "hunt": 200, "crypto": 200})
    cfg = V2Config(hold=HoldSleeveConfig(
        holdings=1, momentum_lookback_days=2, momentum_skip_days=0,
    ))
    cfg.hunt.enabled = False
    broker = RankingBroker()
    hold = HoldSleeve(cfg, ledger, broker, RankingBars(), RankingSec(), lambda: [("AAA", 100)])
    engine = V2Engine(SimpleNamespace(
        config=SimpleNamespace(v2=cfg), sleeve_ledger=ledger,
        hold_sleeve=hold, broker=broker, db=db,
    ))
    try:
        yield SimpleNamespace(db=db, ledger=ledger, broker=broker, engine=engine)
    finally:
        engine.request_shutdown()
        if engine._ranking_task is not None:
            import asyncio
            from contextlib import suppress

            with suppress(asyncio.CancelledError):
                await engine._ranking_task
        await db.close()


async def _rankings(db):
    async with db.session() as session:
        return list(await session.scalars(select(EventRecord).where(
            EventRecord.source == "v2-hold", EventRecord.event_type == "ranking_snapshot",
        ).order_by(EventRecord.id)))


async def _ledger_rows(db):
    async with db.session() as session:
        return {
            model.__tablename__: [tuple(row) for row in (await session.execute(
                select(model.__table__)
            )).all()]
            for model in (Sleeve, SleevePosition, SleeveTransaction)
        }


async def _ranking_cycle(engine, now):
    await engine._cycle(now)
    if engine._ranking_task is not None:
        await engine._ranking_task


async def test_ranking_saved_once_per_new_york_date_outside_market_without_trading(ranking_env):
    env = ranking_env
    before = await _ledger_rows(env.db)
    # Both UTC dates straddle the NY midnight; the new NY date is a Saturday.
    first = datetime(2026, 11, 28, 1, tzinfo=UTC)
    for now in (first, first + timedelta(hours=3), first + timedelta(hours=4)):
        env.engine._clock = lambda now=now: now
        await _ranking_cycle(env.engine, now)

    rows = await _rankings(env.db)
    assert [row.headline for row in rows] == ["2026-11-27", "2026-11-28"]
    assert all(row.acted_on for row in rows)
    payload = json.loads(rows[-1].content_snippet)
    assert payload["date"] == "2026-11-28"
    assert payload["selection"]["candidates"][0]["symbol"] == "AAA"
    assert env.broker.reads == 2
    assert env.broker.placed == env.broker.cancelled == []
    assert await _ledger_rows(env.db) == before


async def test_aborted_ranking_retries_thirty_minutes_after_attempt_finishes(ranking_env):
    env = ranking_env
    start = datetime(2026, 11, 28, 14, tzinfo=UTC)
    # The failed read finishes two minutes after the cycle started.
    finished = start + timedelta(minutes=2)
    env.engine._clock = lambda: finished
    env.broker.unavailable = True
    await _ranking_cycle(env.engine, start)
    assert await _rankings(env.db) == []

    env.broker.unavailable = False
    await _ranking_cycle(env.engine, finished + timedelta(minutes=29, seconds=59))
    assert env.broker.reads == 1
    assert await _rankings(env.db) == []
    await _ranking_cycle(env.engine, finished + timedelta(minutes=30))
    assert env.broker.reads == 2
    assert len(await _rankings(env.db)) == 1
    assert env.broker.placed == env.broker.cancelled == []


def _timeline_records():
    launch = datetime(2026, 11, 25, 14, tzinfo=UTC)
    accounts = [{"name": name, "budget": budget, "cash": cash, "started_at": launch}
                for name, budget, cash in (("hold", 1000, 864), ("hunt", 200, 200),
                                          ("crypto", 200, 200))]
    transactions = [
        {"id": identity, "sleeve": "hold", "symbol": symbol, "side": side,
         "quantity": quantity, "price": price, "fees": fees,
         "at": launch + timedelta(minutes=minute)}
        for identity, symbol, side, quantity, price, fees, minute in (
            (1, "AAA", "buy", 2, 100, 2, 1),
            (2, "BBB", "buy", 1, 50, 1, 3),
            (3, "AAA", "sell", 1, 120, 3, 12),
        )
    ]
    positions = [{"sleeve": "hold", "symbol": symbol, "quantity": 1}
                 for symbol in ("AAA", "BBB")]
    bars = {"AAA": [{"at": launch + timedelta(minutes=minute), "close": price}
                    for minute, price in ((10, 110), (15, 125))],
            "BBB": [{"at": launch + timedelta(minutes=5), "close": 55}]}
    return launch, accounts, positions, transactions, bars


def test_intraday_replays_fees_purchase_prices_bar_closes_and_sale():
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    launch, accounts, positions, transactions, bars = _timeline_records()
    result = build_intraday(accounts, positions, transactions, bars,
                            now=launch + timedelta(minutes=20))
    assert result["reason"] is None and result["resolution"] == "5Min"
    assert result["from"] == launch.isoformat()
    assert [point["at"] for point in result["points"]] == [
        (launch + timedelta(minutes=minute)).isoformat() for minute in (0, 3, 5, 10, 12, 15)
    ]
    # Starting money; $3 buy fees, AAA's actual purchase until its first bar;
    # later bar appreciation; a partial sale earns $120 less its $3 fee.
    assert [point["sleeves"]["hold"] for point in result["points"]] == [
        1000, 997, 1002, 1022, 1029, 1044,
    ]
    assert [point["total"] for point in result["points"]] == [
        1400, 1397, 1402, 1422, 1429, 1444,
    ]
    assert all(point["sleeves"]["hunt"] == point["sleeves"]["crypto"] == 200
               for point in result["points"])


@pytest.mark.parametrize("resolution,minutes,days", [("5Min", 5, 1), ("15Min", 15, 6),
                                                    ("1Hour", 60, 16)])
def test_intraday_trade_burst_keeps_last_fill_with_all_interval_transactions(resolution, minutes, days):
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    launch = datetime(2026, 11, 9, 14, tzinfo=UTC)
    accounts = [{"name": name, "budget": 10_000 if name == "hold" else 0,
                 "cash": 5455 if name == "hold" else 0, "started_at": launch}
                for name in ("hold", "hunt", "crypto")]
    transactions = [
        {"id": index, "sleeve": "hold", "symbol": "AAA", "side": "buy",
         "quantity": 1, "price": 100, "fees": 1,
         "at": launch + timedelta(seconds=10 + index * 1.5)}
        for index in range(45)
    ]
    positions = [{"sleeve": "hold", "symbol": "AAA", "quantity": 45}]
    bar_at = launch + timedelta(minutes=minutes)
    result = build_intraday(accounts, positions, transactions,
                            {"AAA": [{"at": bar_at, "close": 100}]},
                            now=launch + timedelta(days=days))

    assert result["reason"] is None and result["resolution"] == resolution
    assert [point["at"] for point in result["points"]] == [
        at.isoformat() for at in (launch, transactions[-1]["at"], bar_at)
    ]
    assert [point["total"] for point in result["points"]] == [10_000, 9955, 9955]


@pytest.mark.parametrize("bar_minute,symbol,kept_minutes", [
    (2, "AAA", (0, 2, 3, 5)),
    (3, "AAA", (0, 3, 5)),
    (4, "AAA", (0, 4, 5)),
    (4, "BBB", (0, 3, 5)),
])
def test_intraday_only_same_or_later_emitted_bar_replaces_interval_fill(
    bar_minute, symbol, kept_minutes,
):
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    launch = datetime(2026, 11, 25, 14, tzinfo=UTC)
    accounts = [{"name": name, "budget": 1000 if name == "hold" else 0,
                 "cash": 798 if name == "hold" else 0, "started_at": launch}
                for name in ("hold", "hunt", "crypto")]
    transactions = [
        {"id": minute, "sleeve": "hold", "symbol": "AAA", "side": "buy",
         "quantity": 1, "price": 100, "fees": 1, "at": launch + timedelta(minutes=minute)}
        for minute in (1, 3)
    ]
    positions = [{"sleeve": "hold", "symbol": "AAA", "quantity": 2}]
    bars = {"AAA": [{"at": launch + timedelta(minutes=5), "close": 130}]}
    bars.setdefault(symbol, []).append({"at": launch + timedelta(minutes=bar_minute), "close": 120})
    result = build_intraday(accounts, positions, transactions, bars,
                            now=launch + timedelta(minutes=10))

    assert result["reason"] is None
    assert [point["at"] for point in result["points"]] == [
        (launch + timedelta(minutes=minute)).isoformat() for minute in kept_minutes
    ]
    assert result["points"][-1]["total"] == 1058


@pytest.mark.parametrize("mismatch", ["cash", "quantity", "extra_holding"])
def test_intraday_refuses_a_curve_when_replayed_state_does_not_match(mismatch):
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    launch, accounts, positions, transactions, bars = _timeline_records()
    if mismatch == "cash":
        accounts[0]["cash"] += 1.01
    elif mismatch == "quantity":
        positions[0]["quantity"] += 0.000002
    else:
        positions.append({"sleeve": "hold", "symbol": "CCC", "quantity": 1})
    result = build_intraday(accounts, positions, transactions, bars,
                            now=launch + timedelta(minutes=20))
    assert result["points"] == []
    assert "do not match" in result["reason"]


def test_intraday_missing_history_for_a_held_instrument_gives_null_values():
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    launch, accounts, positions, transactions, bars = _timeline_records()
    bars.pop("AAA")
    result = build_intraday(accounts, positions, transactions, bars,
                            now=launch + timedelta(minutes=20))
    assert result["reason"] is None
    assert result["points"][0]["total"] == 1400
    assert result["points"][-1]["sleeves"] == {"hold": None, "hunt": 200, "crypto": 200}
    assert result["points"][-1]["total"] is None
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("day,close_hour", [(25, 21), (27, 18)])
def test_intraday_stock_bars_use_regular_sessions_and_preserve_the_closing_value(day, close_hour):
    from mrmrktkt.dashboard.v2_intraday import build_intraday
    from mrmrktkt.dashboard.v2_intraday_data import _regular_stock_bars

    session_open = datetime(2026, 11, day, 14, 30, tzinfo=UTC)
    session_close = datetime(2026, 11, day, close_hour, tzinfo=UTC)
    now = datetime(2026, 11, day + 1, 22, tzinfo=UTC)
    for resolution, minutes, earlier_days in (("5Min", 5, 0), ("15Min", 15, 6),
                                               ("1Hour", 60, 16)):
        duration = timedelta(minutes=minutes)
        launch = session_open - timedelta(days=earlier_days, minutes=30)
        accounts = [{"name": name, "budget": budget, "cash": cash, "started_at": launch}
                    for name, budget, cash in (("hold", 1000, 800), ("hunt", 0, 0),
                                              ("crypto", 0, 0))]
        positions = [{"sleeve": "hold", "symbol": "AAA", "quantity": 2}]
        transactions = [{"id": 1, "sleeve": "hold", "symbol": "AAA", "side": "buy",
                         "quantity": 2, "price": 100, "fees": 0,
                         "at": launch + timedelta(minutes=1)}]
        regular_times = [session_open + duration, session_close - duration, session_close]
        excluded_times = [
            session_open - duration,
            session_open,
            session_open + duration - timedelta(minutes=1),
            session_close + duration,
            datetime(2026, 11, day + 1, 1, tzinfo=UTC),
            session_open + timedelta(days=1) + duration,
            session_close + timedelta(days=1),
        ]
        bars = {"AAA": [{"at": at, "close": 999} for at in excluded_times]
                + [{"at": at, "close": price}
                   for at, price in zip(regular_times, (105, 110, 120), strict=True)]}

        result = build_intraday(accounts, positions, transactions,
                                _regular_stock_bars(bars, resolution), now=now)

        assert result["reason"] is None and result["resolution"] == resolution
        assert [point["at"] for point in result["points"]] == [
            at.isoformat() for at in (launch, transactions[0]["at"], *regular_times)
        ]
        assert result["points"][-1]["sleeves"]["hold"] == 2 * 120 + 800
        assert result["points"][-1]["total"] == 2 * 120 + 800


def _saved_close_records(sleeve="hold", *, early_close=False):
    day, hour = (27, 18) if early_close else (25, 21)
    launch = datetime(2026, 11, day, 14, 30, tzinfo=UTC)
    close = datetime(2026, 11, day, hour, tzinfo=UTC)
    accounts = [{"name": name, "budget": 1000 if name == sleeve else 200,
                 "cash": 900 if name == sleeve else 200, "started_at": launch}
                for name in ("hold", "hunt", "crypto")]
    positions = [{"sleeve": sleeve, "symbol": "AAA", "quantity": 1}]
    transactions = [{"id": 1, "sleeve": sleeve, "symbol": "AAA", "side": "buy",
                     "quantity": 1, "price": 100, "fees": 0,
                     "at": launch + timedelta(minutes=1)}]
    bars = {"AAA": [{"at": at, "close": price} for at, price in (
        (close - timedelta(minutes=15), 102), (close, 104.33),
        (close + timedelta(days=5), 106),
    )]}
    return close, accounts, positions, transactions, bars


@pytest.mark.parametrize("sleeve", ["hold", "hunt"])
@pytest.mark.parametrize("early_close", [False, True])
def test_intraday_saved_stock_close_changes_only_that_days_closing_point(sleeve, early_close):
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    close, accounts, positions, transactions, bars = _saved_close_records(sleeve, early_close=early_close)
    now = close + timedelta(days=5, hours=1)
    before = build_intraday(accounts, positions, transactions, bars, now=now)
    result = build_intraday(accounts, positions, transactions, bars, now=now, daily_values=[
        {"sleeve": sleeve, "date": close.date().isoformat(), "value": 1009.37},
        {"sleeve": "crypto", "date": close.date().isoformat(), "value": 9999},
    ])

    for original, point in zip(before["points"], result["points"], strict=True):
        if point["at"] == close.isoformat():
            assert original["sleeves"][sleeve] == pytest.approx(1004.33)
            assert point["sleeves"][sleeve] == 1009.37
            assert point["total"] == pytest.approx(original["total"] + 5.04)
            assert point["sleeves"]["crypto"] == original["sleeves"]["crypto"]
        else:
            assert point == original
    assert result["points"][-1]["sleeves"][sleeve] == 1006


@pytest.mark.parametrize("saved", [None, float("nan"), float("inf"), "1009.37", True])
def test_intraday_invalid_saved_close_preserves_known_values(saved):
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    close, accounts, positions, transactions, bars = _saved_close_records()
    now = close + timedelta(hours=1)
    assert build_intraday(accounts, positions, transactions, bars, now=now, daily_values=[
        {"sleeve": "hold", "date": "2026-11-25", "value": saved},
    ]) == build_intraday(accounts, positions, transactions, bars, now=now)


@pytest.mark.parametrize("case", ["no_close", "crypto_only", "transaction_only", "unknown"])
def test_intraday_saved_close_requires_known_value_and_stock_closing_bar(case):
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    close, accounts, positions, transactions, bars = _saved_close_records()
    if case != "unknown":
        bars["AAA"] = [bar for bar in bars["AAA"] if bar["at"] != close]
    if case != "no_close":
        sleeve = "crypto" if case == "crypto_only" else "hold"
        symbol = "BTC/USDT" if case == "crypto_only" else ("BBB" if case == "unknown" else "AAA")
        accounts[2 if sleeve == "crypto" else 0]["cash"] -= 100
        if case == "transaction_only":
            positions[0]["quantity"] += 1
        else:
            positions.append({"sleeve": sleeve, "symbol": symbol, "quantity": 1})
        transactions.append({**transactions[0], "id": 2, "sleeve": sleeve, "symbol": symbol,
                             "at": close if case == "transaction_only" else transactions[0]["at"]})
        if case == "crypto_only":
            bars[symbol] = [{"at": close, "close": 105}]
    now = close + timedelta(hours=1)
    result = build_intraday(accounts, positions, transactions, bars, now=now, daily_values=[
        {"sleeve": "hold", "date": "2026-11-25", "value": 1009.37},
        {"sleeve": "crypto", "date": "2026-11-25", "value": 9999},
    ])
    assert result == build_intraday(accounts, positions, transactions, bars, now=now)
    assert result["reason"] is None
    if case == "unknown":
        assert result["points"][-1]["sleeves"]["hold"] is None
        assert result["points"][-1]["total"] is None


def test_intraday_sampling_preserves_saved_closing_point():
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    close, accounts, positions, transactions, bars = _saved_close_records()
    launch = accounts[0]["started_at"]
    # Dense crypto bars force sampling; the stock close is neither an endpoint nor a fill.
    accounts[2]["cash"] -= 100
    positions.append({"sleeve": "crypto", "symbol": "BTC/USDT", "quantity": 1})
    transactions.append({**transactions[0], "id": 2, "sleeve": "crypto", "symbol": "BTC/USDT"})
    bars["BTC/USDT"] = [{"at": launch + timedelta(minutes=minute), "close": 100}
                         for minute in range(1, 3001)]
    now = launch + timedelta(minutes=3001)
    unanchored = build_intraday(accounts, positions, transactions, bars, now=now)
    assert close.isoformat() not in {point["at"] for point in unanchored["points"]}
    result = build_intraday(accounts, positions, transactions, bars,
                            now=now, daily_values=[
                                {"sleeve": "hold", "date": "2026-11-25", "value": 1009.37},
                            ])
    assert len(result["points"]) <= 2000
    point = next(point for point in result["points"] if point["at"] == close.isoformat())
    assert point["sleeves"]["hold"] == 1009.37
    assert point["total"] == pytest.approx(1409.37)


async def test_intraday_compute_reads_saved_daily_values(tmp_path, monkeypatch):
    from mrmrktkt.dashboard import v2_intraday_data

    close, accounts, positions, transactions, bars = _saved_close_records()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return close + timedelta(hours=1)

    class Bars:
        async def intraday_closes(self, symbols, start, end, resolution):
            return bars

    monkeypatch.setattr(v2_intraday_data, "datetime", Clock)
    db = Database(tmp_path / "intraday.db")
    await db.initialize()
    try:
        async with db.session() as session:
            session.add_all(Sleeve(**row, peak_value=row["budget"]) for row in accounts)
            session.add_all(SleevePosition(**row, avg_cost=100) for row in positions)
            session.add_all(SleeveTransaction(**row, filled_qty_total=1) for row in transactions)
            session.add(SleeveDaily(sleeve="hold", date="2026-11-25", value=1009.37,
                                    cash=900, benchmark_index=1))
            await session.commit()
        result = await v2_intraday_data._compute(
            SimpleNamespace(sleeve_monitor=SimpleNamespace(bars=Bars())), SleeveLedger(db),
        )
        assert result["points"][-1]["at"] == close.isoformat()
        assert result["points"][-1]["sleeves"]["hold"] == 1009.37
        assert result["points"][-1]["total"] == pytest.approx(1409.37)
    finally:
        await db.close()


@pytest.mark.parametrize("sleeve,symbol", [("hold", "AAA"), ("crypto", "BTC/USDT")])
@pytest.mark.parametrize("missing_history", [False, True])
def test_intraday_full_sale_keeps_transaction_and_cash_endpoint(sleeve, symbol, missing_history):
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    launch = datetime(2026, 11, 25, 14, 30, tzinfo=UTC)
    now = launch + timedelta(hours=1)
    accounts = [{"name": name, "budget": 1000 if name == sleeve else 0,
                 "cash": 1100 if name == sleeve else 0, "started_at": launch}
                for name in ("hold", "hunt", "crypto")]
    transactions = [
        {"id": index, "sleeve": sleeve, "symbol": symbol, "side": side,
         "quantity": 1, "price": price, "fees": 0, "at": launch + timedelta(minutes=minute)}
        for index, side, price, minute in ((1, "buy", 100, 1), (2, "sell", 200, 12))
    ]
    bars = {symbol: [{"at": launch + timedelta(minutes=minute), "close": price}
                     for minute, price in ((5, 150), (10, 175), (15, 250))]}
    if missing_history:
        bars = {}

    result = build_intraday(accounts, [], transactions, bars, now=now)

    assert result["reason"] is None
    minutes = (0, 1, 12, 60) if missing_history else (0, 1, 5, 10, 12, 60)
    assert [point["at"] for point in result["points"]] == [
        (launch + timedelta(minutes=minute)).isoformat() for minute in minutes
    ]
    expected = [1000, None, 1100, 1100] if missing_history else [1000, 1000, 1050, 1075, 1100, 1100]
    assert [point["total"] for point in result["points"]] == expected
    assert result["points"][-1]["at"] == result["as_of"]
    assert result["points"][-1]["sleeves"][sleeve] == 1100


@pytest.mark.parametrize("transaction_count", [2, 2002])
def test_intraday_sampling_keeps_final_sale_and_cash_endpoint(transaction_count):
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    launch = datetime(2026, 11, 25, 14, 30, tzinfo=UTC)
    now = launch + timedelta(minutes=3002)
    quantity = transaction_count - 1
    accounts = [{"name": name, "budget": 1_000_000 if name == "crypto" else 0,
                 "cash": 1_000_000 + quantity * 100 if name == "crypto" else 0,
                 "started_at": launch} for name in ("hold", "hunt", "crypto")]
    transactions = [
        {"id": index, "sleeve": "crypto", "symbol": "BTC/USDT", "side": "buy",
         "quantity": 1, "price": 100, "fees": 0, "at": launch + timedelta(seconds=index)}
        for index in range(1, transaction_count)
    ]
    transactions.append({"id": transaction_count, "sleeve": "crypto", "symbol": "BTC/USDT",
                         "side": "sell", "quantity": quantity, "price": 200, "fees": 0,
                         "at": launch + timedelta(minutes=3001)})
    bars = {"BTC/USDT": [{"at": launch + timedelta(minutes=minute), "close": 100}
                         for minute in range(1, 3001)]}

    result = build_intraday(accounts, [], transactions, bars, now=now)

    assert result["reason"] is None
    times = {point["at"] for point in result["points"]}
    assert transactions[-1]["at"].isoformat() in times
    # Only the last fill before a five-minute boundary survives the earlier
    # minute bars; all other buys are replaced by later bars in their interval.
    retained_buys = {row["at"].isoformat() for row in transactions[:-1]
                     if row["at"].second} & times
    expected_buys = {row["at"].isoformat() for row in transactions[:-1]
                     if row["at"].minute % 5 == 4 and row["at"].second == 59}
    assert retained_buys == expected_buys
    assert result["points"][0]["at"] == launch.isoformat()
    assert result["points"][-1]["at"] == result["as_of"]
    assert result["points"][-1]["total"] == accounts[2]["cash"]
    assert len(result["points"]) <= 2000


@pytest.mark.parametrize("remainder", [0, 1e-8])
def test_intraday_fractional_sale_distinguishes_roundoff_from_tiny_holdings(remainder):
    from mrmrktkt.dashboard.v2_intraday import build_intraday

    launch = datetime(2026, 11, 25, 14, 30, tzinfo=UTC)
    now = launch + timedelta(hours=1)
    sold = 0.3 - remainder
    cash = 1000 - 0.1 * 100 - 0.2 * 100 + sold * 200
    accounts = [{"name": name, "budget": 1000 if name == "crypto" else 0,
                 "cash": cash if name == "crypto" else 0, "started_at": launch}
                for name in ("hold", "hunt", "crypto")]
    transactions = [
        {"id": minute, "sleeve": "crypto", "symbol": "BTC/USDT", "side": side,
         "quantity": quantity, "price": price, "fees": 0,
         "at": launch + timedelta(minutes=minute)}
        for minute, side, quantity, price in ((1, "buy", 0.1, 100), (2, "buy", 0.2, 100),
                                               (3, "sell", sold, 200))
    ]
    positions = [{"sleeve": "crypto", "symbol": "BTC/USDT", "quantity": remainder}] if remainder else []
    bars = {"BTC/USDT": [{"at": launch + timedelta(minutes=2), "close": 100}]}

    result = build_intraday(accounts, positions, transactions, bars, now=now)

    assert result["reason"] is None
    last = result["points"][-1]
    if remainder:
        assert last["at"] == transactions[-1]["at"].isoformat()
        assert last["sleeves"]["crypto"] - cash == pytest.approx(remainder * 100, abs=1e-12)
    else:
        assert last["at"] == result["as_of"]
        assert last["total"] == last["sleeves"]["crypto"] == cash == 1030
