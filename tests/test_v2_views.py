"""Dashboard calculations use recorded facts, including incomplete histories."""
import json
import math
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from itertools import product

import pytest

from mrmrktkt.dashboard.hold_why import hold_sentence
from mrmrktkt.dashboard.v2_views import (
    activity,
    costs,
    crypto_account_view,
    history,
    hold_view,
    next_rebalance_date,
    overview,
    reports,
    sleeve_history,
)


def test_crypto_account_orders_plain_statuses_real_fills_deduplicated_and_limited():
    events, transactions = [], []
    cases = [
        ({"booking": {"quantity": 0.9975, "filled_quantity": 1, "status": "filled",
                       "price": 100, "fees": 0.25, "unfilled_quantity": 0}}, "filled"),
        ({"booking": {"quantity": 0.5, "filled_quantity": 0.5, "status": "cancelled",
                       "price": 100, "fees": 0.125, "unfilled_quantity": 0.5}}, "partly filled"),
        ({"status": "rejected", "reason": "unsafe SDK message"}, "rejected"),
        ({"status": "not_submitted"}, "not sent"),
        ({"status": "not_accepted"}, "not sent"),
        ({"booking": {"quantity": 0, "filled_quantity": 0, "status": "cancelled"}}, "not sent"),
        ({"submission_attempted": True}, "waiting"),
    ]
    for index, (detail, _) in enumerate(cases):
        data = {"symbol": f"COIN{index}/USDT", "side": "buy", "quantity": 1,
                "notional": 100, "at": f"2026-11-25T00:05:{index:02}+00:00", **detail}
        events.append(_event("v2-crypto", "order_intent", data, headline=f"order{index}"))
    for quantity in (0.4, 0.5975):
        transactions.append({"sleeve": "crypto", "symbol": "COIN0/USDT", "side": "buy",
                             "client_order_id": "order0", "quantity": quantity, "price": 100,
                             "fees": 0.1 if quantity == 0.4 else 0.15})
    transactions.append({"sleeve": "crypto", "side": "buy", "client_order_id": "simulated",
                         "symbol": "SIM/USDT", "quantity": 20, "price": 1, "fees": 0})
    result = crypto_account_view([], [], {}, events, transactions, None)
    orders = result["orders"]
    assert [row["status"] for row in reversed(orders)] == [status for _, status in cases]
    assert len(orders) == 7 and orders[0]["symbol"] == "COIN6/USDT"
    assert orders[-1]["quantity"] == pytest.approx(0.9975)
    assert orders[-1]["price"] == pytest.approx(100)
    assert orders[-1]["value"] == pytest.approx(99.75) and orders[-1]["fee"] == 0.25
    assert orders[1]["note"] == "Cancelled without a fill"
    assert orders[0]["price"] is None and orders[0]["fee"] is None
    assert "unsafe SDK message" not in json.dumps(result)
    assert result["strategy_value"] is None
    for index in range(25):
        events.append(_event("v2-crypto", "order_intent", {
            "symbol": "NEW/USDT", "side": "sell", "quantity": 1,
            "at": f"2026-11-26T00:00:{index:02}+00:00"}, headline=f"new{index}"))
    latest = crypto_account_view([], [], {}, events, transactions, None)["orders"]
    assert len(latest) == 20 and latest[0]["at"].endswith("24+00:00")
    assert latest[-1]["at"].endswith("05+00:00")


def test_crypto_account_strategy_value_keeps_unpriced_positions_unknown():
    result = crypto_account_view([_account("crypto", 1000, cash=900)],
                                 [{"sleeve": "crypto", "symbol": "BTC/USDT", "quantity": 1}],
                                 {}, [], [], {"cash": 100000, "equity": 100000, "stale": False})
    assert result["strategy_cash"] == 900 and result["strategy_value"] is None


def _account(name, budget, *, cash=0, peak=None):
    return {"name": name, "budget": budget, "cash": cash, "peak_value": peak or budget,
            "state": "active", "state_reason": "", "started_at": "2026-01-02T12:00:00+00:00"}


def _daily(name, day, value, benchmark=100, *, cash=0, btc=None):
    return {"sleeve": name, "date": day, "value": value, "cash": cash,
            "benchmark_index": benchmark, "btc_index": btc}


def _event(source, kind, payload, at="2026-02-02T12:00:00+00:00", headline="", identity=1):
    return {"id": identity, "source": source, "event_type": kind, "headline": headline,
            "content_snippet": json.dumps(payload), "created_at": at, "acted_on": True}


def _live_rows():
    prices = {"hold": {"AAA": 100, "MISS": 30, "OLD": 20, "FUTURE": 10, "BAD": 5},
              "hunt": {"AAA": 100, "BBB": 50}, "crypto": {"BTC/USDT": 50000, "ETH/USDT": 2000}}
    quantities = {"AAA": 2, "BBB": 2, "BTC/USDT": 0.01, "ETH/USDT": 0.00001}
    return {
        "accounts": [_account("hold", 400, cash=100), _account("hunt", 250, cash=50),
                     _account("crypto", 550, cash=25)],
        # The recorded Hold value deliberately differs from current cash + positions.
        "daily": [_daily("hold", "2026-11-27", 370), _daily("hunt", "2026-11-27", 250),
                  _daily("crypto", "2026-11-27", 525.02)],
        "positions": [{"sleeve": name, "symbol": symbol,
                       "quantity": 1 if name == "hunt" and symbol == "AAA" else quantities.get(symbol, 1)}
                      for name, values in prices.items() for symbol in values],
        "events": [_event("v2-monitor", "daily_prices", values, headline=f"{name}:2026-11-27")
                   for name, values in prices.items()],
        "config": {"enabled": True}, "transactions": [],
    }


def _freeze_live_clock(monkeypatch, at):
    from mrmrktkt.dashboard import v2_live

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(at.isoformat()).astimezone(tz)

    monkeypatch.setattr(v2_live, "datetime", FrozenDatetime)
    return FrozenDatetime.now(UTC)


async def test_live_estimate_batches_isolated_prices_preserves_closes_and_lists_stale(monkeypatch, tmp_path):
    import threading
    from types import SimpleNamespace

    from mrmrktkt.dashboard import v2_live

    calls, stock_sessions, crypto_calls = [], [], []
    loop_thread, source_session = threading.get_ident(), object()
    quote_at = _freeze_live_clock(monkeypatch, datetime(2026, 11, 30, 19, 27, tzinfo=UTC))

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def mount(self, *_args):
            pass

        def get(self, url, **kwargs):
            crypto_calls.append((threading.get_ident(), url, kwargs))
            return SimpleNamespace(raise_for_status=lambda: None,
                                   json=lambda: [{"symbol": "BTCUSDT", "price": "51000"},
                                                 {"symbol": "ETHUSDT", "price": "2400"}])

    class SDK:
        _session, _retry = source_session, 3

        def get_stock_latest_trade(self, request):
            calls.append((threading.get_ident(), request.symbol_or_symbols, request.feed.value))
            stock_sessions.append(self._session)
            assert self._retry == 0 and self._retry_wait == 0 and self._retry_codes == ()
            return {symbol: SimpleNamespace(price=price, timestamp=at) for symbol, price, at in (
                ("AAA", 110, quote_at), ("BBB", 40, quote_at),
                ("OLD", 999, quote_at - timedelta(seconds=901)),
                ("FUTURE", 999, quote_at + timedelta(minutes=1)), ("BAD", float("inf"), quote_at))}

    monkeypatch.setattr(v2_live, "Session", Session)
    source = SDK()
    cache = v2_live.LiveEstimate(
        v2_live._stock_fetch(SimpleNamespace(_client=source)),
        v2_live._crypto_fetch(SimpleNamespace(cache_dir=tmp_path)),
    )
    rows = _live_rows()
    result = await cache.get(rows, now=datetime(2026, 11, 30, 19, 27, tzinfo=UTC))
    assert result["market"] == "open"
    assert result["total"] == pytest.approx({"official_value": 1145.02, "live_value": 1160.024,
                                            "change_usd": 15.004, "change_pct": 15.004 / 1145.02 * 100})
    hold = result["strategies"]["hold"]
    assert (hold["official_value"], hold["live_value"], hold["change_usd"]) == (370, 385, 15)
    assert hold["priced"] == 1 and hold["positions"] == 5
    assert hold["stale_symbols"] == ["BAD", "FUTURE", "MISS", "OLD"]
    assert result["strategies"]["crypto"]["positions"] == 2  # Includes dust.
    assert [(row["symbol"], row["strategy"]) for row in result["movers"]["best"]] == [
        ("ETH/USDT", "crypto"), ("AAA", "hold"), ("AAA", "hunt"), ("BTC/USDT", "crypto")]
    assert result["movers"]["worst"][0] == pytest.approx(
        {"symbol": "BBB", "strategy": "hunt", "change_usd": -20, "change_pct": -20})
    expected_positions = [
        ("hold", "AAA", 100, 110, 10, 20, False),
        ("hold", "MISS", 30, 30, 0, 0, True),
        ("hold", "OLD", 20, 20, 0, 0, True),
        ("hold", "FUTURE", 10, 10, 0, 0, True),
        ("hold", "BAD", 5, 5, 0, 0, True),
        ("hunt", "AAA", 100, 110, 10, 10, False),
        ("hunt", "BBB", 50, 40, -20, -20, False),
        ("crypto", "BTC/USDT", 50000, 51000, 2, 10, False),
        ("crypto", "ETH/USDT", 2000, 2400, 20, 0.004, False),
    ]
    assert len(result["positions"]) == len(rows["positions"]) == 9
    for actual, (strategy, symbol, official, live, pct, usd, stale) in zip(
            result["positions"], expected_positions, strict=True):
        assert actual == pytest.approx({
            "strategy": strategy, "symbol": symbol, "official_price": official,
            "live_price": live, "change_pct": pct, "change_usd": usd,
            "price_at": None if stale else quote_at.isoformat(), "stale": stale,
        })
    assert set(result["prices_at"]) == {"AAA", "BBB", "BTC/USDT", "ETH/USDT"}
    assert len(calls) == len(crypto_calls) == 1
    assert calls[0][1:] == (["AAA", "BAD", "BBB", "FUTURE", "MISS", "OLD"], "iex")
    assert calls[0][0] != loop_thread and crypto_calls[0][0] != loop_thread
    assert stock_sessions[0] is not source_session and source._retry == 3
    assert crypto_calls[0][1].endswith("/ticker/price") and not list(tmp_path.iterdir())
    json.dumps(result, allow_nan=False)


async def test_live_stock_freshness_uses_fetch_completion_and_current_session(monkeypatch):
    from mrmrktkt.dashboard.v2_live import LiveEstimate

    cases = [
        ("2026-11-30T19:27:00+00:00", "2026-11-30T19:22:00+00:00", True),  # Five minutes.
        ("2026-11-30T19:27:00+00:00", "2026-11-30T19:12:00+00:00", True),  # Inclusive limit.
        ("2026-11-30T19:27:00+00:00", "2026-11-30T19:11:00+00:00", False),  # Sixteen minutes.
        ("2026-11-30T14:32:00+00:00", "2026-11-27T17:59:00+00:00", False),  # Previous session.
        ("2026-11-30T14:32:00+00:00", "2026-11-30T14:28:00+00:00", False),  # Before the open.
        ("2026-11-30T19:27:00+00:00", "2026-11-30T19:28:00+00:00", False),  # Future trade.
        ("2026-11-26T19:27:00+00:00", "2026-11-26T19:22:00+00:00", False),  # Holiday.
        ("2026-11-27T18:02:00+00:00", "2026-11-27T18:01:00+00:00", False),  # After early close.
        ("2026-11-30T21:02:00+00:00", "2026-11-30T20:58:00+00:00", True),  # Fresh closing trade.
    ]
    for completed_at, trade_at, accepted in cases:
        completed = _freeze_live_clock(monkeypatch, datetime.fromisoformat(completed_at))
        trade = type(completed).fromisoformat(trade_at)
        rows = _live_rows()
        rows["daily"] = []
        rows["positions"] = [{"sleeve": "hold", "symbol": "AAA", "quantity": 2}]
        cache = LiveEstimate(lambda symbols: {symbol: {"price": 110, "at": trade} for symbol in symbols})
        # A trade can age past the limit while the fetch is running.
        result = await cache.get(rows, now=completed - timedelta(minutes=2))
        hold = result["strategies"]["hold"]
        assert hold["priced"] == int(accepted), (completed_at, trade_at)
        assert hold["stale_symbols"] == ([] if accepted else ["AAA"]), (completed_at, trade_at)
        assert ("AAA" in result["prices_at"]) is accepted, (completed_at, trade_at)


async def test_live_estimate_today_close_locks_stocks_on_cache_hit_crypto_stays_live():
    from mrmrktkt.dashboard.v2_live import LiveEstimate

    calls = []

    def stock(symbols):
        calls.append(symbols)
        return {symbol: {"price": 110, "at": datetime.now(UTC)} for symbol in symbols}

    def crypto(symbols):
        return {symbol: {"price": 51000, "at": datetime.now(UTC)} for symbol in symbols}

    cache, rows = LiveEstimate(stock, crypto), _live_rows()
    await cache.get(rows, now=datetime(2026, 11, 30, 19, tzinfo=UTC))
    for row in rows["daily"]:
        row["date"] = "2026-11-30"
    result = await cache.get(rows, now=datetime(2026, 11, 30, 22, tzinfo=UTC))
    assert result["market"] == "after"
    for name in ("hold", "hunt"):
        strategy = result["strategies"][name]
        assert strategy["live_value"] == (365 if name == "hold" else 250)
        assert strategy["priced"] == 0 and strategy["stale_symbols"] == []
    assert result["strategies"]["crypto"]["change_usd"] != 0
    for position in result["positions"]:
        if position["strategy"] in ("hold", "hunt"):
            assert position["stale"] is True and position["price_at"] is None
            assert position["live_price"] == position["official_price"]
            assert position["change_usd"] == position["change_pct"] == 0
    assert len(calls) == 1
    fresh = LiveEstimate(stock, crypto)
    result = await fresh.get(rows, now=datetime(2026, 12, 1, 2, tzinfo=UTC))
    assert result["market"] == "closed" and len(calls) == 1
    assert result["strategies"]["hold"]["official_value"] == 370
    assert result["strategies"]["hold"]["live_value"] == 365


def _today_live_rows(name, records, *, budget=10000):
    symbol = "BTC/USDT" if name == "crypto" else name.upper()
    return {
        "accounts": [_account(name, budget)],
        "daily": [_daily(name, day, value) for day, value in records],
        "positions": [{"sleeve": name, "symbol": symbol, "quantity": 1}],
        "events": ([_event("v2-monitor", "daily_prices", {symbol: records[-1][1]},
                           headline=f"{name}:{records[-1][0]}")] if records else []),
        "config": {"enabled": True, "crypto_swing" if name == "crypto" else name: {"enabled": True}},
        "transactions": [],
    }


def _assert_today_identity(result):
    today = result["today"]
    known = []
    for name, day in today["strategies"].items():
        if day["day"] is None:
            continue
        value_now = result["strategies"][name]["live_value"]
        if value_now is None or day["start_value"] is None:
            assert day["change_usd"] is None
        else:
            assert day["change_usd"] == value_now - day["start_value"]
            assert day["since_record_usd"] == (
                day["change_usd"] - day["recorded_usd"])
            known.append(day)
        assert day["live_priced"] == result["strategies"][name]["priced"]
        assert day["estimate"] is (day["live_priced"] > 0)
    total = today["total"]
    assert total["estimate"] is (total["live_priced"] > 0)
    if total["change_usd"] is not None:
        assert total["change_usd"] == pytest.approx(sum(day["change_usd"] for day in known))
        assert total["start_value"] == pytest.approx(sum(day["start_value"] for day in known))


@pytest.mark.parametrize(("at", "records", "price", "expected"), [
    ("2026-11-30T16:00:00+00:00", [("2026-11-27", 10000)], 10025,
     {"day": "2026-11-30", "start_value": 10000, "change_usd": 25, "change_pct": 0.25,
      "recorded_usd": 0, "since_record_usd": 25, "basis": "live", "estimate": True, "live_priced": 1}),
    ("2026-11-30T22:00:00+00:00", [("2026-11-27", 10000), ("2026-11-30", 10100)], 10112,
     {"day": "2026-11-30", "start_value": 10000, "change_usd": 100, "change_pct": 1,
      "recorded_usd": 100, "since_record_usd": 0, "basis": "close", "estimate": False, "live_priced": 0}),
    ("2026-11-30T16:00:00+00:00", [("2026-11-27", 10000), ("2026-11-30", 10100)], 10112,
     {"day": "2026-11-30", "start_value": 10000, "change_usd": 112, "change_pct": pytest.approx(1.12),
      "recorded_usd": 100, "since_record_usd": 12, "basis": "close_plus_live", "estimate": True, "live_priced": 1}),
    ("2026-11-28T16:00:00+00:00", [("2026-11-25", 9900), ("2026-11-27", 10000)], None,
     {"day": "2026-11-27", "start_value": 9900, "change_usd": 100,
      "change_pct": 100 / 9900 * 100, "recorded_usd": 100, "since_record_usd": 0,
      "basis": "last_trading_day", "estimate": False, "live_priced": 0}),
    ("2026-11-26T16:00:00+00:00", [("2026-11-24", 9800), ("2026-11-25", 9900)], None,
     {"day": "2026-11-25", "start_value": 9800, "change_usd": 100,
      "change_pct": 100 / 9800 * 100, "recorded_usd": 100, "since_record_usd": 0,
      "basis": "last_trading_day", "estimate": False, "live_priced": 0}),
    ("2026-11-30T13:00:00+00:00", [("2026-11-27", 10000)], None,
     {"day": "2026-11-30", "start_value": 10000, "change_usd": 0, "change_pct": 0,
      "recorded_usd": 0, "since_record_usd": 0, "basis": "none", "estimate": False, "live_priced": 0}),
])
def test_live_today_stocks_use_the_trading_days_start(at, records, price, expected):
    from mrmrktkt.dashboard.v2_live import estimate

    rows = _today_live_rows("hold", records)
    prices = {"HOLD": {"price": price, "at": at}} if price is not None else {}
    estimate_result = estimate(rows, prices, now=datetime.fromisoformat(at), as_of=at)
    result = estimate_result["today"]
    _assert_today_identity(estimate_result)
    assert result["strategies"]["hold"] == expected
    assert expected["change_usd"] == (
        estimate_result["strategies"]["hold"]["live_value"] - expected["start_value"])
    assert result["total"] == {**expected, "day": at[:10]}
    assert result["strategies"]["hunt"] == {
        "day": None, "start_value": None, "change_usd": None, "change_pct": None,
        "recorded_usd": None, "since_record_usd": None, "basis": "none", "estimate": False, "live_priced": 0,
    }
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize(("name", "records", "at", "cash", "start", "change", "basis", "recorded"), [
    ("crypto", [("2026-11-30", 10000)], "2026-11-30T16:00:00+00:00",
     10100, 10000, 100, "live", 0),
    ("hunt", [("2026-11-27", 10000)], "2026-11-30T16:00:00+00:00",
     10100, 10000, 100, "live", 0),
    ("hunt", [("2026-11-27", 10000), ("2026-11-30", 10100)], "2026-11-30T22:00:00+00:00",
     10125, 10000, 125, "close_plus_live", 100),
    ("hold", [("2026-11-25", 9900), ("2026-11-27", 10000)], "2026-11-28T16:00:00+00:00",
     10100, 10000, 100, "live", 0),
    ("hunt", [("2026-11-25", 9900), ("2026-11-27", 10000)], "2026-11-28T16:00:00+00:00",
     9990, 10000, -10, "live", 0),
    ("hunt", [("2026-11-27", 10000), ("2026-11-28", 10100)], "2026-11-28T16:00:00+00:00",
     10200, 10000, 200, "close_plus_live", 100),
    ("crypto", [("2026-11-29", 10000)], "2026-11-30T16:00:00+00:00",
     10100, 10000, 100, "live_from_previous", 0),
])
def test_live_today_cash_changes_survive_last_position_sale(name, records, at, cash, start,
                                                          change, basis, recorded):
    from mrmrktkt.dashboard.v2_live import estimate

    rows = _today_live_rows(name, records)
    rows["positions"] = []
    rows["accounts"][0]["cash"] = cash
    rows["transactions"] = [{"sleeve": name, "side": "sell"}]
    result = estimate(rows, {}, now=datetime.fromisoformat(at), as_of=at)
    _assert_today_identity(result)
    day = result["today"]["strategies"][name]
    assert day == {
        "day": at[:10], "start_value": start, "change_usd": change,
        "change_pct": change / start * 100, "recorded_usd": recorded,
        "since_record_usd": change - recorded, "live_priced": 0, "basis": basis, "estimate": False,
    }
    assert result["today"]["total"] == {
        **day, "basis": "live" if basis == "live_from_previous" else basis,
    }


def test_live_today_identity_for_generated_holdings_records_prices_and_cash_changes():
    from mrmrktkt.dashboard.v2_live import estimate

    at = datetime(2026, 11, 30, 16, tzinfo=UTC)
    for name, held, current_row, fresh_price, cash_change in product(
        ("hold", "hunt", "crypto"), (False, True), (False, True), (False, True), (-10, 0, 100),
    ):
        records = [("2026-11-27", 10000)] + ([("2026-11-30", 10100)] if current_row else [])
        rows = _today_live_rows(name, records)
        symbol = rows["positions"][0]["symbol"]
        last_value = records[-1][1]
        rows["accounts"][0]["cash"] = cash_change if held else last_value + cash_change
        if not held:
            rows["positions"] = []
        prices = {symbol: {"price": last_value + 12, "at": at}} if fresh_price else {}
        result = estimate(rows, prices, now=at, as_of=at)
        _assert_today_identity(result)
        day = result["today"]["strategies"][name]
        start = last_value if name == "crypto" else 10000
        expected_now = last_value + cash_change + (12 if held and fresh_price else 0)
        assert result["strategies"][name]["live_value"] == expected_now
        assert day["start_value"] == start and day["change_usd"] == expected_now - start
        assert day["live_priced"] == int(held and fresh_price)
        if name != "crypto" and current_row:
            basis = "close_plus_live" if cash_change + (12 if held and fresh_price else 0) else "close"
        elif day["live_priced"] or expected_now != start:
            basis = "live_from_previous" if name == "crypto" and not current_row else "live"
        else:
            basis = "none"
        assert day["basis"] == basis


@pytest.mark.parametrize(("records", "live", "start", "basis"), [
    ([("2026-11-29", 10000), ("2026-11-30", 10100)], 10110, 10100, "live"),
    ([("2026-11-29", 10100)], 10110, 10100, "live_from_previous"),
    ([("2026-11-29", 10100)], 10100, 10100, "live_from_previous"),
])
async def test_live_today_crypto_uses_utc_opening_baseline(records, live, start, basis):
    from mrmrktkt.dashboard.today import _launch, _values
    from mrmrktkt.dashboard.v2_live import estimate

    at = datetime(2026, 11, 30, 2, tzinfo=UTC)  # Still Sunday in New York.
    rows = _today_live_rows("crypto", records)
    estimate_result = estimate(rows, {"BTC/USDT": {"price": live, "at": at}}, now=at, as_of=at)
    _assert_today_identity(estimate_result)
    result = estimate_result["today"]
    assert result["strategies"]["crypto"] == {
        "day": "2026-11-30", "start_value": start, "change_usd": live - start,
        "change_pct": (live - start) / start * 100, "recorded_usd": 0, "since_record_usd": live - start,
        "basis": basis, "estimate": True, "live_priced": 1,
    }
    assert result["total"]["day"] == "2026-11-29"
    assert result["total"]["change_usd"] == live - start
    assert result["total"]["basis"] == "live" and result["total"]["estimate"] is True
    page = await _values(object(), rows, at.date(), at, UTC, _launch(rows))
    page_value = next(value for value in page["strategies"] if value["strategy"] == "crypto")
    # Only the live display can carry a prior row when today's UTC baseline is absent.
    assert page_value["value_start"] == (start if basis == "live" else None)
    rows["events"] = []
    unknown = estimate(rows, {}, now=at, as_of=at)["today"]
    assert unknown["strategies"]["crypto"]["change_usd"] is None
    assert unknown["strategies"]["crypto"]["basis"] == "none"
    assert unknown["strategies"]["crypto"]["since_record_usd"] is None
    assert unknown["strategies"]["crypto"]["estimate"] is False
    assert unknown["total"]["change_usd"] is None


def test_live_today_totals_keep_recorded_gains_and_live_parts_separate():
    from mrmrktkt.dashboard.v2_live import estimate

    rows = _today_live_rows("hold", [("2026-11-27", 10000), ("2026-11-30", 11330)])
    for name, records in (
        ("hunt", [("2026-11-27", 5000), ("2026-11-30", 4900)]),
        ("crypto", [("2026-11-29", 10000), ("2026-11-30", 10100)]),
    ):
        other = _today_live_rows(name, records)
        for key in ("accounts", "daily", "positions", "events"):
            rows[key].extend(other[key])
        rows["config"].update(other["config"])
    at = datetime(2026, 11, 30, 16, tzinfo=UTC)
    prices = {symbol: {"price": value, "at": at}
              for symbol, value in (("HOLD", 11342), ("HUNT", 4888), ("BTC/USDT", 10100))}
    total = estimate(rows, prices, now=at, as_of=at)["today"]["total"]
    assert total == {
        "day": "2026-11-30", "start_value": 25100, "change_usd": 1230,
        "change_pct": 1230 / 25100 * 100, "recorded_usd": 1230,
        "since_record_usd": 0, "basis": "close_plus_live", "estimate": True, "live_priced": 3,
    }  # Equal and opposite live parts do not hide that both kinds are present.
    at = at.replace(hour=22)
    total = estimate(rows, prices, now=at, as_of=at)["today"]["total"]
    assert total["basis"] == "close" and total["change_usd"] == 1230
    assert total["live_priced"] == 1 and total["estimate"] is True
    prices["BTC/USDT"]["price"] = 10110
    total = estimate(rows, prices, now=at, as_of=at)["today"]["total"]
    assert total == {
        "day": "2026-11-30", "start_value": 25100, "change_usd": 1240,
        "change_pct": 1240 / 25100 * 100, "recorded_usd": 1230,
        "since_record_usd": 10, "basis": "close_plus_live", "estimate": True, "live_priced": 1,
    }
    rows["daily"] = [row for row in rows["daily"] if row["date"] == "2026-11-30"]
    for account in rows["accounts"]:
        account["budget"] = None
    unknown = estimate(rows, prices, now=at, as_of=at)["today"]
    assert unknown["strategies"]["hold"]["recorded_usd"] is None
    assert unknown["strategies"]["hold"]["change_usd"] is None
    assert unknown["total"]["change_usd"] is None
    assert unknown["total"]["start_value"] is None
    for account in rows["accounts"]:
        account["state"] = "off"
    assert estimate(rows, prices, now=at, as_of=at)["today"]["total"]["change_usd"] is None


def _cash_only_today_rows():
    rows = _today_live_rows("hold", [("2026-11-27", 82683.14), ("2026-11-30", 84012.65)])
    rows["positions"] = [{"sleeve": "hold", "symbol": f"HOLD{index}", "quantity": 1}
                         for index in range(25)]
    rows["events"] = [_event("v2-monitor", "daily_prices",
                             {position["symbol"]: 84012.65 / 25 for position in rows["positions"]},
                             headline="hold:2026-11-30")]
    rows["accounts"].extend([_account("hunt", 32411.28, cash=32411.28),
                             _account("crypto", 19446.77, cash=19446.77)])
    rows["daily"].append(_daily("crypto", "2026-11-30", 19446.77, cash=19446.77))
    rows["config"].update({"hunt": {"enabled": True}, "crypto_swing": {"enabled": True}})
    return rows


@pytest.mark.parametrize("market_open", [False, True])
def test_live_today_cash_only_strategies_keep_the_full_official_start(market_open):
    from mrmrktkt.dashboard.v2_live import estimate

    rows = _cash_only_today_rows()
    at = datetime(2026, 11, 30, 16 if market_open else 22, tzinfo=UTC)
    prices = {}
    if market_open:
        rows["daily"] = [row for row in rows["daily"]
                         if row["sleeve"] != "hold" or row["date"] != "2026-11-30"]
        prices = {position["symbol"]: {"price": 84012.65 / 25, "at": at}
                  for position in rows["positions"]}
    result = estimate(rows, prices, now=at, as_of=at)
    _assert_today_identity(result)
    total, strategies = result["today"]["total"], result["today"]["strategies"]
    assert total == pytest.approx({
        "day": "2026-11-30", "start_value": 134541.19, "change_usd": 1329.51,
        "change_pct": 1329.51 / 134541.19 * 100,
        "recorded_usd": 0 if market_open else 1329.51,
        "since_record_usd": 1329.51 if market_open else 0,
        "basis": "live" if market_open else "close", "estimate": market_open,
        "live_priced": 25 if market_open else 0,
    })
    for name, start in (("hunt", 32411.28), ("crypto", 19446.77)):
        assert strategies[name] == {
            "day": "2026-11-30", "start_value": start, "change_usd": 0, "change_pct": 0,
            "recorded_usd": 0, "since_record_usd": 0, "basis": "none", "estimate": False, "live_priced": 0,
        }
        assert result["strategies"][name]["official_value"] == start
    assert result["strategies"]["hold"]["positions"] == 25
    assert result["strategies"]["hold"]["priced"] == (25 if market_open else 0)


def test_live_today_priced_crypto_adds_live_movement_after_the_stock_close():
    from mrmrktkt.dashboard.v2_live import estimate

    rows = _cash_only_today_rows()
    at = datetime(2026, 11, 30, 22, tzinfo=UTC)
    rows["accounts"][-1]["cash"] = 0
    rows["positions"].append({"sleeve": "crypto", "symbol": "BTC/USDT", "quantity": 1})
    estimate_result = estimate(rows, {"BTC/USDT": {"price": 19458.77, "at": at}}, now=at, as_of=at)
    _assert_today_identity(estimate_result)
    result = estimate_result["today"]
    assert result["total"] == pytest.approx({
        "day": "2026-11-30", "start_value": 134541.19, "change_usd": 1341.51,
        "change_pct": 1341.51 / 134541.19 * 100, "recorded_usd": 1329.51,
        "since_record_usd": 12, "basis": "close_plus_live", "estimate": True, "live_priced": 1,
    })
    assert result["strategies"]["crypto"]["basis"] == "live"
    assert result["strategies"]["crypto"]["since_record_usd"] == 12
    assert result["strategies"]["crypto"]["estimate"] is True


@pytest.mark.parametrize("missing_account", [False, True])
def test_live_today_enabled_unknown_start_never_produces_a_partial_total(missing_account):
    from mrmrktkt.dashboard.v2_live import estimate

    rows = _cash_only_today_rows()
    at = datetime(2026, 11, 30, 22, tzinfo=UTC)
    if missing_account:
        rows["accounts"] = [row for row in rows["accounts"] if row["name"] != "hunt"]
    else:
        rows["positions"].append({"sleeve": "hunt", "symbol": "UNKNOWN", "quantity": 1})
        next(account for account in rows["accounts"] if account["name"] == "hunt")["budget"] = None
    estimate_result = estimate(rows, {}, now=at, as_of=at)
    _assert_today_identity(estimate_result)
    result = estimate_result["today"]
    assert result["strategies"]["hunt"]["start_value"] is None
    assert result["strategies"]["hunt"]["change_usd"] is None
    assert result["total"]["start_value"] is None and result["total"]["change_pct"] is None
    assert result["total"]["change_usd"] is None
    assert result["total"]["basis"] == "close" and result["total"]["estimate"] is False


@pytest.mark.parametrize("name", ["hold", "hunt", "crypto"])
def test_live_today_launch_uses_original_funding_budget(name):
    from mrmrktkt.dashboard.v2_live import estimate

    at = datetime(2026, 11, 30, 22, tzinfo=UTC)
    rows = _today_live_rows(name, [("2026-11-30", 9995)], budget=12000)
    rows["events"].append(_event("v2", "launch", {"budgets": {name: 10000}},
                                 at="2026-11-30T15:00:00+00:00"))
    symbol = "BTC/USDT" if name == "crypto" else name.upper()
    result = estimate(rows, {symbol: {"price": 9995, "at": at}}, now=at, as_of=at)
    _assert_today_identity(result)
    value = result["today"]["strategies"][name]
    assert value["start_value"] == 10000
    assert value["change_usd"] == -5
    assert value["change_pct"] == -0.05
    assert value["recorded_usd"] == (0 if name == "crypto" else -5)
    assert value["since_record_usd"] == (-5 if name == "crypto" else 0)
    rows["daily"] = []
    rows["events"] = [rows["events"][-1]]  # Funding is known before the first daily row.
    result = estimate(rows, {symbol: {"price": 9995, "at": at}}, now=at, as_of=at,
                      raw_prices={symbol: 9995})
    _assert_today_identity(result)
    value = result["today"]["strategies"][name]
    assert value["start_value"] == 10000
    assert value["basis"] == ("live_from_previous" if name == "crypto" else "live")
    assert value["change_usd"] == -5
    rows["positions"] = []
    rows["accounts"][0]["cash"] = 9995
    rows["transactions"] = [{"sleeve": name, "side": "sell"}]
    result = estimate(rows, {}, now=at, as_of=at)
    _assert_today_identity(result)
    value = result["today"]["strategies"][name]
    assert value["start_value"] == 10000 and value["change_usd"] == -5
    assert value["estimate"] is False and value["live_priced"] == 0
    # Legacy cash-only accounts have no saved day or launch record to reconstruct.
    rows["events"] = []
    rows["accounts"][0]["started_at"] = None
    legacy = estimate(rows, {}, now=at, as_of=at)
    _assert_today_identity(legacy)
    assert legacy["today"]["strategies"][name]["start_value"] == 9995
    assert legacy["today"]["strategies"][name]["change_usd"] == 0


@pytest.mark.parametrize("name", ["hold", "hunt", "crypto"])
@pytest.mark.parametrize("day,stock_start,crypto_start", [
    ("2026-11-23", 10000, 10000),  # Launch day.
    ("2026-11-24", 10000, 10040),  # Day after launch.
    ("2026-11-25", 10040, 10040),  # Normal saved day.
    ("2026-11-27", 10040, 10040),  # Missing row; a complete cash ledger gives the boundary.
])
async def test_live_today_start_matches_today_page_for_each_strategy_and_day(name, day, stock_start, crypto_start):
    from mrmrktkt.core.scheduler import ET
    from mrmrktkt.dashboard.today import _launch, _values
    from mrmrktkt.dashboard.v2_live import estimate

    at = datetime.fromisoformat(day + "T22:00:00+00:00")
    records = [(saved_day, value) for saved_day, value in (
        ("2026-11-23", 10000), ("2026-11-24", 10040), ("2026-11-25", 10040),
    ) if saved_day <= day]
    rows = _today_live_rows(name, records)
    rows["positions"] = []
    rows["accounts"][0]["cash"] = records[-1][1]
    rows["events"].append(_event("v2", "launch", {"budgets": {name: 10000}},
                                 at="2026-11-23T10:00:00+00:00"))
    if day >= "2026-11-24":
        rows["transactions"] = [
            {"sleeve": name, "symbol": "AAA", "quantity": 1, "fees": 0,
             "side": side, "price": price, "at": f"2026-11-24T{hour}:00:00+00:00"}
            for side, price, hour in (("buy", 100, 12), ("sell", 140, 13))
        ]
    zone = UTC if name == "crypto" else ET
    page = await _values(object(), rows, date.fromisoformat(day), at, zone, _launch(rows))
    page_value = next(value for value in page["strategies"]
                      if value["strategy"] == ("hunting" if name == "hunt" else name))
    result = estimate(rows, {}, now=at, as_of=at)
    _assert_today_identity(result)
    live_value = result["today"]["strategies"][name]
    assert live_value["day"] == day
    assert live_value["start_value"] == page_value["value_start"] == (
        crypto_start if name == "crypto" else stock_start)
    assert page_value["start_is_launch"] is (day == "2026-11-23")
    assert page_value["from_cash"] is (day == "2026-11-27" and name == "crypto")


async def test_live_today_start_uses_new_york_dates_for_stocks_and_utc_for_crypto():
    from mrmrktkt.core.scheduler import ET
    from mrmrktkt.dashboard.today import _launch, _values
    from mrmrktkt.dashboard.v2_live import estimate

    at = datetime(2026, 12, 1, 2, tzinfo=UTC)  # Monday's close in New York, Tuesday in UTC.
    rows = {"accounts": [], "daily": [], "positions": [], "events": [], "transactions": [], "config": {}}
    for name in ("hold", "hunt", "crypto"):
        days = ("2026-11-30", "2026-12-01") if name == "crypto" else ("2026-11-27", "2026-11-30")
        other = _today_live_rows(name, list(zip(days, (10000, 10100))))
        for key in ("accounts", "daily", "positions", "events"):
            rows[key].extend(other[key])
        rows["config"].update(other["config"])
    result = estimate(rows, {}, now=at, as_of=at)
    _assert_today_identity(result)
    for name in ("hold", "hunt", "crypto"):
        zone = UTC if name == "crypto" else ET
        day = at.astimezone(zone).date()
        page = await _values(object(), rows, day, at, zone, _launch(rows))
        page_value = next(value for value in page["strategies"]
                          if value["strategy"] == ("hunting" if name == "hunt" else name))
        live_value = result["today"]["strategies"][name]
        assert live_value["day"] == ("2026-12-01" if name == "crypto" else "2026-11-30")
        assert live_value["start_value"] == page_value["value_start"] == (10100 if name == "crypto" else 10000)


def test_live_today_after_close_offsetting_movements_keep_recorded_total_visible():
    from mrmrktkt.dashboard.v2_live import estimate

    at = datetime(2026, 11, 30, 22, tzinfo=UTC)
    rows = {"accounts": [], "daily": [], "positions": [], "events": [], "transactions": [], "config": {}}
    for name, previous, close, cash in (
        ("hold", 10000, 10300, 10350), ("hunt", 10000, 10000, 9950), ("crypto", 10000, 10100, 10100),
    ):
        rows["accounts"].append(_account(name, 10000, cash=cash))
        rows["daily"].extend([_daily(name, "2026-11-27", previous), _daily(name, "2026-11-30", close)])
        rows["config"]["crypto_swing" if name == "crypto" else name] = {"enabled": True}
    result = estimate(rows, {}, now=at, as_of=at)
    _assert_today_identity(result)
    assert result["today"]["strategies"]["hold"]["since_record_usd"] == 50
    assert result["today"]["strategies"]["hunt"]["since_record_usd"] == -50
    assert result["today"]["total"] == {
        "day": "2026-11-30", "start_value": 30100, "change_usd": 300,
        "change_pct": 300 / 30100 * 100, "recorded_usd": 300, "since_record_usd": 0,
        "basis": "close_plus_live", "estimate": False, "live_priced": 0,
    }
    official = overview(rows["accounts"], rows["daily"], [], {}, rows["config"], as_of=at)
    assert official["total"]["day_change"] == 400  # Includes Crypto's previous interval.


def test_live_today_saved_copy_preserves_recorded_change_without_live_estimates():
    from mrmrktkt.dashboard.v2_live import estimate

    at = datetime(2026, 11, 30, 22, tzinfo=UTC)
    rows = _today_live_rows("hold", [("2026-11-27", 10000), ("2026-11-30", 10100)])
    other = _today_live_rows("crypto", [("2026-11-29", 10000), ("2026-11-30", 10100)])
    for key in ("accounts", "daily", "positions", "events"):
        rows[key].extend(other[key])
    rows["config"].update(other["config"])
    estimate_result = estimate(rows, {}, now=at, as_of=at, saved=True)
    _assert_today_identity(estimate_result)
    result = estimate_result["today"]
    assert result["total"]["change_usd"] == 100
    assert result["total"]["basis"] == "close"
    assert result["strategies"]["crypto"]["change_usd"] == 0
    for value in (result["total"], result["strategies"]["hold"], result["strategies"]["crypto"]):
        assert value["since_record_usd"] == 0 and value["estimate"] is False
    json.dumps(result, allow_nan=False)


async def test_live_cache_single_flight_returns_previous_or_empty_without_waiting():
    import asyncio
    import threading

    from mrmrktkt.dashboard.v2_live import LiveEstimate

    calls, release, entered, ticks = [], threading.Event(), threading.Event(), [0.0]

    def fetch(symbols):
        calls.append(symbols)
        entered.set()
        assert release.wait(2)
        return {symbol: {"price": 110, "at": datetime.now(UTC)} for symbol in symbols}

    cache, rows = LiveEstimate(fetch, clock=lambda: ticks[0]), _live_rows()
    now = datetime(2026, 11, 30, 19, tzinfo=UTC)
    leading = asyncio.create_task(cache.get(rows, now=now))
    while not entered.is_set():
        await asyncio.sleep(0.001)
    pending = await asyncio.wait_for(asyncio.gather(*(cache.get(rows, now=now) for _ in range(20))), 0.2)
    assert all(result["as_of"] is None for result in pending) and len(calls) == 1
    release.set()
    first = await leading
    assert all(result == first for result in await asyncio.gather(*(cache.get(rows, now=now) for _ in range(20))))
    assert len(calls) == 1
    ticks[0] = 61
    release.clear()
    entered.clear()
    leading = asyncio.create_task(cache.get(rows, now=now))
    while not entered.is_set():
        await asyncio.sleep(0.001)
    assert await asyncio.wait_for(cache.get(rows, now=now), 0.2) == first
    leading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await leading
    assert not cache.inflight.cancelled()  # Disconnecting one viewer does not cancel the refresh.
    release.set()
    await cache.inflight
    assert len(calls) == 2


@pytest.mark.parametrize("failure", [False, True])
async def test_live_cache_timeout_and_errors_are_cached_without_overlapping_workers(failure, caplog):
    import asyncio
    import threading
    import time

    from mrmrktkt.dashboard.v2_live import LiveEstimate

    calls, release, ticks = [], threading.Event(), [0.0]

    def fetch(symbols):
        calls.append(symbols)
        if failure:
            raise RuntimeError("SECRET credential in SDK message")
        release.wait(10)
        return {symbol: {"price": 999, "at": datetime.now(UTC)} for symbol in symbols}

    cache, rows = LiveEstimate(fetch, clock=lambda: ticks[0]), _live_rows()
    now = datetime(2026, 11, 30, 19, tzinfo=UTC)
    try:
        start = time.monotonic()
        result = await cache.get(rows, now=now)
        assert time.monotonic() - start < 3.25
        assert result["strategies"]["hold"]["priced"] == 0
        assert await cache.get(rows, now=now) == result and len(calls) == 1
        if not failure:
            ticks[0] = 61
            assert (await asyncio.wait_for(cache.get(rows, now=now), 0.2))["strategies"]["hold"]["priced"] == 0
            assert len(calls) == 1  # Expired TTL cannot overlap the original stuck worker.
        records = [record for record in caplog.records if record.name.endswith("v2_live")]
        assert len(records) == 1
        assert records[0].getMessage() == "Live estimate prices unavailable: " + (
            "RuntimeError" if failure else "TimeoutError")
        assert records[0].exc_info is None and "SECRET" not in caplog.text
    finally:
        release.set()
        while cache.workers["stock"].thread.is_alive():
            await asyncio.sleep(0.001)
        await asyncio.sleep(0)
    assert cache.prices == {}  # A late SDK result never replaces the failed snapshot.


async def test_live_official_first_close_fallback_respects_existing_overview_cache(monkeypatch):
    from types import SimpleNamespace

    from mrmrktkt.dashboard.v2_live import LiveEstimate, _overview_fallback
    from mrmrktkt.sleeves.price_cache import PriceCache

    quote_at = _freeze_live_clock(monkeypatch, datetime(2026, 11, 30, 19, tzinfo=UTC))
    provider = SimpleNamespace()
    shared = provider._valuation_price_cache = PriceCache(provider, clock=lambda: 10)
    shared._prices.update({"AAA": (0, 100), "MISS": (0, None), "OLD": (-61, 99)})
    state = SimpleNamespace(sleeve_monitor=SimpleNamespace(bars=provider))
    cached = _overview_fallback(state)
    assert cached == {"hold": {"AAA": 100, "MISS": None}, "hunt": {"AAA": 100, "MISS": None}}
    rows = _live_rows()
    rows["daily"], rows["events"] = [], []
    rows["positions"] = [row for row in rows["positions"] if row["symbol"] == "AAA"]
    cache = LiveEstimate(lambda symbols: {symbol: {"price": 110, "at": quote_at} for symbol in symbols})
    result = await cache.get(rows, now=datetime(2026, 11, 30, 19, tzinfo=UTC), official_prices=cached)
    assert result["strategies"]["hold"]["official_value"] == 300
    assert result["strategies"]["hold"]["live_value"] == 320
    rows["positions"].append({"sleeve": "hold", "symbol": "MISS", "quantity": 1})
    unpriced = await cache.get(rows, official_prices=cached)
    assert unpriced["strategies"]["hold"]["official_value"] is None
    assert next(row for row in unpriced["positions"] if row["symbol"] == "MISS") == {
        "strategy": "hold", "symbol": "MISS", "official_price": None,
        "live_price": None, "change_pct": None, "change_usd": None,
        "price_at": None, "stale": True,
    }
    stale = LiveEstimate(lambda symbols: {symbol: {"price": 90,
                                                  "at": quote_at - timedelta(seconds=901)}
                                         for symbol in symbols})
    fallback = await stale.get(rows, now=datetime(2026, 11, 30, 19, tzinfo=UTC))
    assert fallback["strategies"]["hold"]["official_value"] == 370
    assert fallback["strategies"]["hold"]["live_value"] == 370
    assert fallback["strategies"]["hold"]["stale_symbols"] == ["AAA", "MISS"]


def test_live_display_module_never_imported_by_trading_code():
    import ast
    from pathlib import Path

    package = Path(__file__).resolve().parents[1] / "mrmrktkt"
    forbidden = "mrmrktkt.dashboard.v2_live"
    for directory in ("sleeves", "hunt", "crypto_swing", "core"):
        for path in (package / directory).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Import):
                    assert all(alias.name != forbidden for alias in node.names), path
                if isinstance(node, ast.ImportFrom):
                    assert node.module not in (forbidden, "dashboard.v2_live"), path
                    if node.module in ("mrmrktkt.dashboard", "dashboard") or (node.level and node.module == "dashboard"):
                        assert all(alias.name != "v2_live" for alias in node.names), path


def test_stock_costs_summary_counts_orders_without_reference_and_uses_booked_quantity():
    def order(strategy, symbol, side, quantity, price, bid=None, ask=None, **extra):
        data = {"symbol": symbol, "side": side, "quantity": 99,
                "filled_quantity": quantity, "filled_price": price, **extra}
        if bid is not None:
            data["ref"] = {"bid": bid, "ask": ask, "mid": (bid + ask) / 2,
                           "usable": True, "age_seconds": 0}
        return _event(f"v2-{strategy}", "order_intent", data)

    events = [
        order("hold", "AAA", "buy", 2, 100.5, 99.75, 100.25),
        order("hunt", "BBB", "sell", 3, 49, 49.875, 50.125, status="OrderStatus.CANCELLED"),
        order("hold", "AAA", "sell", 1, 101, 99.5, 100.5),
        order("hold", "OLD", "buy", 1, 10),
        order("hunt", "BAD", "buy", 1, 11,
              ref={"bid": 10, "ask": 12, "mid": 11, "usable": False},
              cost={"spread_bps": 9999, "cost_vs_mid_usd": 9999}),
        order("hold", "UNFILLED", "buy", 0, None),
        order("crypto", "BTC/USDT", "buy", 1, 100, 99, 101),
        _event("v2-hold", "order_intent", {"filled_quantity": 1}),
        _event("v2-hold", "order_intent", []),
    ]
    result = costs(events, as_of="2026-11-28T15:00:00Z")
    summary = result["summary"]["overall"]
    assert result["as_of"] == "2026-11-28T15:00:00+00:00"
    assert summary["orders"] == 5 and summary["orders_with_reference"] == 3
    assert summary["traded_usd"] == 470
    assert summary["median_spread_bps"] == pytest.approx(50)
    assert summary["expected_real_cost_usd"] == pytest.approx(1.375)
    assert summary["value_weighted_expected_real_cost_bps"] == pytest.approx(1.375 / 449 * 10000)
    assert summary["paper_cost_vs_mid_usd"] == pytest.approx(3)
    assert summary["worst"] == [{"symbol": "AAA", "spread_bps": 100}, {"symbol": "BBB", "spread_bps": 50}]
    assert summary["orders_wide_quote"] == 0 and summary["wide_quotes"] == []
    hold, hunt = result["summary"]["hold"], result["summary"]["hunt"]
    assert (hold["orders"], hold["orders_with_reference"], hold["traded_usd"]) == (3, 2, 312)
    assert hold["expected_real_cost_usd"] == pytest.approx(1.0075)
    assert hold["paper_cost_vs_mid_usd"] == pytest.approx(0)
    assert (hunt["orders"], hunt["orders_with_reference"], hunt["traded_usd"]) == (2, 1, 158)
    assert hunt["value_weighted_expected_real_cost_bps"] == pytest.approx(25)
    partial = next(row for row in result["orders"] if row["symbol"] == "BBB")
    assert partial["quantity"] == 3 and partial["fill_price"] == 49
    assert partial["cost_vs_mid_bps"] == pytest.approx(200)
    assert partial["beyond_quote_bps"] == pytest.approx(175)
    assert partial["expected_real_cost_bps"] == pytest.approx(25)
    favorable = next(row for row in result["orders"] if row["symbol"] == "AAA" and row["side"] == "sell")
    assert favorable["cost_vs_mid_usd"] == pytest.approx(-1)
    assert favorable["beyond_quote_bps"] == 0
    for symbol in ("OLD", "BAD"):
        row = next(row for row in result["orders"] if row["symbol"] == symbol)
        assert row["cost_vs_mid_usd"] is None and row["spread_bps"] is None
        assert row["ref"]["usable"] is False
        assert row["ref"]["reason"] == ("no_quote" if symbol == "OLD" else "stale_quote")
    without_reference = costs([events[3]], as_of=None)["summary"]
    assert without_reference["overall"]["orders"] == 1
    for name in ("overall", "hold", "hunt"):
        assert without_reference[name]["median_spread_bps"] is None
        assert without_reference[name]["expected_real_cost_usd"] is None
        assert without_reference[name]["paper_cost_vs_mid_usd"] is None
        assert without_reference[name]["value_weighted_expected_real_cost_bps"] is None
    assert without_reference["hunt"]["orders"] == 0 and without_reference["hunt"]["traded_usd"] == 0
    json.dumps(result, allow_nan=False)


def test_stock_costs_keeps_invalid_references_and_counts_unreadable_orders():
    invalid_bids = [10**309, float("nan"), float("inf"), float("-inf"),
                    True, "99", {"nested": 99}, [99], None]
    events = [_event("v2-hold" if index % 2 == 0 else "v2-hunt", "order_intent", {
        "symbol": f"BAD{index}", "side": "buy", "filled_quantity": 2, "filled_price": 100,
        "ref": {"bid": bid, "ask": 101 if bid is not None else None, "mid": 100,
                "usable": True, "reason": "invalid_quote", "age_seconds": 0},
    }, identity=index) for index, bid in enumerate(invalid_bids)]
    events.append(_event("v2-hold", "order_intent", {
        "symbol": "VALID", "side": "buy", "filled_quantity": 2, "filled_price": 100,
        "ref": {"bid": 99.5, "ask": 100.5, "mid": 100, "usable": True, "age_seconds": 0},
    }, identity=9))
    unreadable = _event("v2-hold", "order_intent", {}, identity=10)
    unreadable["content_snippet"] = '{"symbol":'
    events.extend([unreadable, _event("v2-hunt", "order_intent", []),
                   _event("v2-hunt", "order_intent", {"filled_quantity": 0})])

    result = costs(events, as_of=None)
    assert len(result["orders"]) == 10
    for row in result["orders"]:
        assert (row["quantity"], row["fill_price"], row["traded_usd"]) == (2, 100, 200)
        if row["symbol"] != "VALID":
            assert row["ref"] == {"bid": None, "ask": None if row["symbol"] == "BAD8" else 101,
                                  "mid": 100, "usable": False, "reason": "invalid_quote"}
            assert all(row[key] is None for key in (
                "spread_bps", "cost_vs_mid_bps", "cost_vs_mid_usd",
                "beyond_quote_bps", "expected_real_cost_bps"))
    overall, hold, hunt = (result["summary"][name] for name in ("overall", "hold", "hunt"))
    assert (overall["orders"], overall["orders_with_reference"], overall["traded_usd"]) == (10, 1, 2000)
    assert (hold["orders"], hold["orders_with_reference"], hold["traded_usd"]) == (6, 1, 1200)
    assert (hunt["orders"], hunt["orders_with_reference"], hunt["traded_usd"]) == (4, 0, 800)
    assert (overall["unreadable_orders"], hold["unreadable_orders"], hunt["unreadable_orders"]) == (1, 1, 0)
    assert overall["median_spread_bps"] == 100
    assert overall["expected_real_cost_usd"] == 1
    assert overall["value_weighted_expected_real_cost_bps"] == 50
    assert overall["paper_cost_vs_mid_usd"] == 0
    assert hunt["median_spread_bps"] is None
    json.dumps(result, allow_nan=False)


def test_stock_costs_summary_uses_all_history_but_limits_newest_orders_and_worst_symbols():
    events = []
    start = datetime(2026, 11, 28, tzinfo=UTC)
    for index in range(202):
        spread_half = (index % 7 + 1) / 20
        events.append(_event("v2-hold", "order_intent", {
            "symbol": f"S{index % 7}", "side": "buy", "filled_quantity": 1, "filled_price": 100,
            "ref": {"bid": 100 - spread_half, "ask": 100 + spread_half, "mid": 100,
                    "usable": True, "age_seconds": 0},
        }, at=(start + timedelta(seconds=index)).isoformat(), identity=index))
    for index in range(8):
        events.append(_event("v2-hold", "order_intent", {
            "symbol": f"W{index % 7}", "side": "buy", "filled_quantity": 1, "filled_price": 100,
            "ref": {"bid": 99 - index, "ask": 101 + index, "mid": 100,
                    "usable": True, "age_seconds": 0},
        }, at=(start - timedelta(seconds=index + 1)).isoformat(), identity=202 + index))
    result = costs(list(reversed(events)), as_of=start)
    assert result["summary"]["overall"]["orders"] == 210
    assert result["summary"]["overall"]["orders_with_reference"] == 202
    assert result["summary"]["overall"]["traded_usd"] == 21000
    assert len(result["orders"]) == 200
    assert result["orders"][0]["at"] == (start + timedelta(seconds=201)).isoformat()
    assert result["orders"][-1]["at"] == (start + timedelta(seconds=2)).isoformat()
    assert [row["symbol"] for row in result["summary"]["overall"]["worst"]] == ["S6", "S5", "S4", "S3", "S2"]
    assert result["summary"]["overall"]["orders_wide_quote"] == 8
    assert result["summary"]["overall"]["wide_quotes"] == [
        {"symbol": symbol, "spread_bps": pytest.approx(spread)} for symbol, spread in
        (("W0", 1600), ("W6", 1400), ("W5", 1200), ("W4", 1000), ("W3", 800))]


def test_stock_costs_rejects_wide_saved_reference_without_rewriting_orders():
    quotes = [("XOM", 162.14, 162.42, 162.41), ("CVX", 213.67, 213.79, 213.76),
              ("COP", 140.45, 140.50, 140.49), ("EOG", 144.92, 162.75, 153.40)]
    # Exact quantities were not supplied; each fill represents $345 of stock.
    events = [_event("v2-hunt", "order_intent", {
        "symbol": symbol, "side": "buy", "filled_quantity": 345 / fill, "filled_price": fill,
        "ref": {"bid": bid, "ask": ask, "mid": bid / 2 + ask / 2, "usable": True,
                "quote_at": "2026-12-01T15:00:00Z", "taken_at": "2026-12-01T15:00:00Z"},
    }, at="2026-12-01T15:00:01Z", identity=index) for index, (symbol, bid, ask, fill) in enumerate(quotes)]
    original = deepcopy(events)
    result = costs(events, as_of="2030-01-01T00:00:00Z")
    expected = math.fsum((345 / fill * fill) * ((ask - bid) / (bid / 2 + ask / 2) * 10_000 / 2) / 10_000
                         for _, bid, ask, fill in quotes[:3])
    for strategy in ("overall", "hunt"):
        summary = result["summary"][strategy]
        assert (summary["orders"], summary["orders_with_reference"], summary["orders_wide_quote"]) == (4, 3, 1)
        assert summary["expected_real_cost_usd"] == expected
        assert summary["value_weighted_expected_real_cost_bps"] == expected / 1035 * 10_000
        assert summary["median_spread_bps"] == (213.79 - 213.67) / (213.67 / 2 + 213.79 / 2) * 10_000
        assert summary["paper_cost_vs_mid_usd"] == math.fsum(
            (fill - (bid / 2 + ask / 2)) * (345 / fill) for _, bid, ask, fill in quotes[:3])
        assert [row["symbol"] for row in summary["worst"]] == ["XOM", "CVX", "COP"]
        assert summary["wide_quotes"] == [{
            "symbol": "EOG", "spread_bps": (162.75 - 144.92) / (144.92 / 2 + 162.75 / 2) * 10_000}]
    assert result["summary"]["hold"]["orders_wide_quote"] == 0
    eog = next(row for row in result["orders"] if row["symbol"] == "EOG")
    assert eog["ref"] == {"bid": 144.92, "ask": 162.75, "mid": 144.92 / 2 + 162.75 / 2,
                          "usable": False, "reason": "wide_quote"}
    assert all(eog[key] is None for key in (
        "spread_bps", "cost_vs_mid_bps", "cost_vs_mid_usd", "beyond_quote_bps", "expected_real_cost_bps"))
    assert events == original


def test_overview_hand_calculated_returns_weights_drawdown_and_missing_history():
    accounts = [_account("hold", 600, peak=750), _account("hunt", 300, peak=300),
                _account("crypto", 100, peak=120)]
    daily = [_daily(name, "2026-01-02", start) for name, start in
             (("hold", 600), ("hunt", 300), ("crypto", 100))]
    daily += [_daily("hold", "2026-01-05", 720, 110), _daily("hunt", "2026-01-05", 270, 105),
              _daily("crypto", "2026-01-05", 110, 120)]
    config = {"enabled": True, "hold": {"enabled": True}, "hunt": {"enabled": True},
              "crypto_swing": {"enabled": True}}
    result = overview(accounts, daily, [], {}, config, as_of="2026-01-06T00:00:00Z")
    hold, hunt, crypto = result["sleeves"]
    assert [row["share_pct"] for row in result["sleeves"]] == pytest.approx([720 / 11, 270 / 11, 10])
    assert [row["return_pct"] for row in result["sleeves"]] == pytest.approx([20, -10, 10])
    assert [row["relative_pts"] for row in result["sleeves"]] == pytest.approx([10, -15, -10])
    assert [row["drawdown_pct"] for row in result["sleeves"]] == pytest.approx([4, 10, 100 / 12])
    assert hold["sparkline"] == [600, 720]
    assert hunt["enabled"] is True and crypto["value"] == 110
    assert result["total"]["value"] == 1100
    assert result["total"]["day_change"] == 100
    assert result["total"]["day_change_pct"] == pytest.approx(10)
    assert result["total"]["return_pct_since_start"] == pytest.approx(10)
    assert result["total"]["benchmark_return_pct"] == pytest.approx((720 * 10 + 270 * 5 + 110 * 20) / 1100)

    # An unused allocation has cash value but no invented performance history.
    no_crypto = [row for row in daily if row["sleeve"] != "crypto"]
    accounts[-1]["cash"] = 100
    empty = overview(accounts, no_crypto, [], {}, config, as_of="2026-01-06")
    assert empty["sleeves"][-1]["value"] == 100
    for field in ("return_pct", "benchmark_return_pct", "relative_pts", "drawdown_pct"):
        assert empty["sleeves"][-1][field] is None
    assert empty["sleeves"][-1]["sparkline"] == []
    assert empty["total"]["day_change"] == 90
    assert empty["total"]["benchmark_return_pct"] == pytest.approx((720 * 10 + 270 * 5) / 1090)
    assert empty["total"]["return_pct_since_start"] == pytest.approx(9)
    unpriced = overview(accounts, no_crypto,
                        [{"sleeve": "crypto", "symbol": "BTC/USDT", "quantity": 1}],
                        {"crypto": {"BTC/USDT": float("nan")}}, config, as_of="2026-01-06")
    assert unpriced["sleeves"][-1]["value"] is None
    assert unpriced["total"]["value"] is None
    json.dumps(unpriced, allow_nan=False)
    accounts[-1].update(cash=0, budget=0)
    zero_allocation = overview(accounts, no_crypto, [], {}, config, as_of="2026-01-06")
    assert zero_allocation["total"]["benchmark_return_pct"] == pytest.approx((720 * 10 + 270 * 5) / 990)


def test_overview_comparisons_start_at_the_first_of_two_saved_closes():
    accounts = [_account("hold", 100), _account("hunt", 50, cash=50)]
    daily = [_daily("hold", "2026-11-25", 103, 100)]
    kwargs = {"as_of": "2026-11-27"}
    first = overview(accounts, daily, [], {}, {}, **kwargs)
    hold = first["sleeves"][0]
    assert hold["return_pct"] == pytest.approx(3)
    assert hold["benchmark_return_pct"] is None and hold["relative_pts"] is None
    assert first["total"]["benchmark_return_pct"] is None

    daily.append(_daily("hold", "2026-11-26", 104.03, 100.4))
    second = overview(accounts, daily, [], {}, {}, **kwargs)
    hold = second["sleeves"][0]
    assert hold["return_pct"] == pytest.approx(4.03)
    assert hold["benchmark_return_pct"] == pytest.approx(0.4)
    assert hold["relative_pts"] == pytest.approx(0.6)
    assert second["total"]["benchmark_return_pct"] == pytest.approx(104.03 * 0.4 / 154.03)

    all_unused = overview([_account("hold", 100, cash=100)], [], [], {}, {}, **kwargs)
    assert all_unused["total"]["benchmark_return_pct"] is None
    daily.append(_daily("hunt", "2026-11-26", 0))
    active_unknown = overview(accounts, daily, [], {}, {}, **kwargs)
    assert active_unknown["total"]["benchmark_return_pct"] is None


def test_history_aligns_missing_dates_and_hides_incomplete_crypto_benchmarks():
    accounts = [_account("hold", 60), _account("hunt", 25), _account("crypto", 15)]
    daily = [_daily("hold", "2026-01-02", 60), _daily("hold", "2026-01-05", 66, 110),
             _daily("hunt", "2026-01-05", 25), _daily("crypto", "2026-01-02", 15, btc=100),
             _daily("crypto", "2026-01-03", 16, btc=105),
             _daily("crypto", "2026-01-05", 18, 120, btc=130)]
    points = history(accounts, daily)["points"]
    assert [point["date"] for point in points] == ["2026-01-02", "2026-01-03", "2026-01-05"]
    assert points[0]["sleeves"] == {"hold": 60, "hunt": None, "crypto": 15}
    assert points[1]["sleeves"] == {"hold": None, "hunt": None, "crypto": 16}
    assert points[0]["total"] is None and points[1]["total"] is None
    assert points[2]["total"] == 109
    assert points[2]["benchmark_value"] == pytest.approx(100 * (1 + (66 * 10 + 18 * 20) / 10900))
    incomplete = [_event("v2-monitor", "crypto_benchmark",
                         {"benchmark_complete": False, "btc_complete": False}, headline="crypto:2026-01-05")]
    assert history(accounts, daily, events=incomplete)["points"][-1]["benchmark_value"] is None
    crypto = sleeve_history("crypto", daily, events=incomplete)["points"][-1]
    assert crypto["benchmark_index"] is None and crypto["btc_index"] is None
    assert sleeve_history("hold", daily)["points"][-1]["btc_index"] is None


def test_history_includes_unused_cash_and_carries_weekend_values_and_benchmarks():
    accounts = [_account("hold", 60), _account("hunt", 25, cash=25), _account("crypto", 15)]
    daily = [_daily("hold", "2026-01-01", 60), _daily("crypto", "2026-01-01", 15),
             _daily("hold", "2026-01-02", 66, 110), _daily("crypto", "2026-01-02", 18, 120),
             _daily("crypto", "2026-01-03", 19, 130)]
    first, friday, saturday = history(accounts, daily)["points"]
    assert first["total"] == 100 and first["benchmark_value"] is None
    assert friday["total"] == 109 and saturday["total"] == 110
    assert saturday["sleeves"] == {"hold": None, "hunt": None, "crypto": 19}
    assert saturday["benchmark_value"] == pytest.approx(100 * (1 + (66 * 10 + 19 * 30) / 11000))

    result = overview(accounts, daily, [], {}, {"enabled": True}, as_of="2026-01-04")
    assert result["total"]["day_change"] == 1
    assert result["total"]["day_change_pct"] == pytest.approx(100 / 109)
    assert result["total"]["benchmark_return_pct"] == pytest.approx((66 * 10 + 19 * 30) / 110)
    hunt = next(row for row in result["sleeves"] if row["name"] == "hunt")
    assert hunt["return_pct"] is None and hunt["benchmark_return_pct"] is None


def test_history_keeps_unrecorded_traded_or_held_sleeves_unknown():
    accounts = [_account("hold", 60), _account("hunt", 25, cash=25)]
    daily = [_daily("hold", "2026-01-02", 60)]
    # A completed round trip can leave cash equal to the original budget.
    transactions = [{"sleeve": "hunt", "side": side, "symbol": "AAA", "quantity": 1, "price": 10}
                    for side in ("buy", "sell")]
    assert history(accounts, daily, transactions=transactions)["points"][0]["total"] is None
    held = [{"sleeve": "hunt", "symbol": "AAA", "quantity": 1}]
    assert history(accounts, daily, positions=held)["points"][0]["total"] is None


def test_hold_uses_latest_ranking_without_changing_last_rebalance():
    snapshot = {"date": "2026-01-02", "_created_at": "2026-01-02T15:00:00Z",
                "selection": {"candidates": [{"symbol": "AAA", "rank": 9}], "notes": ["rebalance note"]},
                "report": {"fills": [{"symbol": "AAA", "side": "buy", "quantity": 2, "price": 100}]}}
    ranking = {"date": "2026-01-03", "selection": {"candidates": [
        {"symbol": "AAA", "rank": 1, "weight_pct": 10, "roe": 0.3,
         "momentum": 0.2, "flags": ["new ranking"]}], "notes": ["ranking note"]}}
    kwargs = {"today": date(2026, 1, 3), "month_complete": True, "cash": 800}
    result = hold_view([{"symbol": "AAA", "quantity": 2, "avg_cost": 100}], {"AAA": 110},
                       snapshot, ranking_snapshot=ranking, **kwargs)
    assert result["ranking_as_of"] == "2026-01-03"
    assert result["ranking"] == [{"symbol": "AAA", "rank": 1, "weight_pct": 10,
                                  "roe": 0.3, "momentum": 0.2, "flags": ["new ranking"], "held": True}]
    assert {key: result["positions"][0][key] for key in ("rank", "roe", "momentum", "flags")} == {
        "rank": 1, "roe": 0.3, "momentum": 0.2, "flags": ["new ranking"]}
    assert result["last_rebalance"] == {"date": "2026-01-02", "bought": snapshot["report"]["fills"],
                                         "sold": [], "unfilled": [], "notes": ["rebalance note"]}
    ranking.update(date="2026-01-02", _created_at="2026-01-02T16:00:00Z")
    assert hold_view([], {}, snapshot, ranking_snapshot=ranking, **kwargs)["ranking"][0]["rank"] == 1
    ranking["_created_at"] = "2026-01-02T14:00:00Z"
    assert hold_view([], {}, snapshot, ranking_snapshot=ranking, **kwargs)["ranking"][0]["rank"] == 9


def test_hold_derives_last_rebalance_and_aggregates_partial_fills():
    def fill(symbol, side, quantity, price, run="20260105", **extra):
        return {"sleeve": "hold", "symbol": symbol, "side": side, "quantity": quantity, "price": price,
                "client_order_id": f"v2-hold-{run}-{1 if side == 'buy' else 0}-{symbol}",
                "at": "2026-01-06T01:00:00Z", **extra}

    transactions = [fill("OLD", "buy", 1, 5, run="20260102"),
                    fill("BRK-B", "buy", 1, 100), fill("BRK-B", "buy", 2, 130),
                    fill("BBB", "sell", 2, 40),
                    fill("OFF", "sell", 1, 20, run="20260106", note="exit_off_list")]
    result = hold_view([], {}, None, today=date(2026, 1, 6), month_complete=True,
                       transactions=transactions)
    assert result["ranking_as_of"] is None and result["ranking"] == []
    assert result["last_rebalance"] == {
        "date": "2026-01-05",
        "bought": [{"symbol": "BRK-B", "side": "buy", "quantity": 3, "price": 120,
                    "client_order_id": "v2-hold-20260105-1-BRK-B", "reason": ""}],
        "sold": [{"symbol": "BBB", "side": "sell", "quantity": 2, "price": 40,
                  "client_order_id": "v2-hold-20260105-0-BBB", "reason": ""}],
        "unfilled": [], "notes": [],
    }


def _hold_why_example():
    candidates = [{"symbol": f"STOCK{i}", "rank": i, "roe": i / 100,
                   "momentum": i / 10, "flags": []} for i in range(1, 61)]
    candidates[2] = {"symbol": "AAA", "rank": 3, "roe": 0.61, "momentum": 3.25, "flags": [],
                     "quality_better_than_pct": 80.0, "trend_better_than_pct": 97.0}
    transactions = [{"id": i, "sleeve": "hold", "symbol": "AAA", "side": "buy",
                     "quantity": quantity, "price": price,
                     "client_order_id": "v2-hold-20261125-1-AAA", "at": f"2026-11-25T15:0{i}:00Z"}
                    for i, quantity, price in ((1, 1, 100), (2, 2, 130))]
    snapshot = {"date": "2026-11-25", "run_id": "20261125", "selection": {
        "candidates": candidates, "exits_off_list": []}, "report": {"first_purchase": True,
        "fills": [{**transactions[0], "quantity": 3, "price": 120}]}}
    ranking = json.loads(json.dumps(snapshot))
    ranking.update(date="2026-11-28", run_id="20261128")
    return {"positions": [{"symbol": "AAA", "quantity": 3, "avg_cost": 120}],
            "prices": {"AAA": 150}, "snapshot": snapshot, "ranking_snapshot": ranking,
            "transactions": transactions, "today": date(2026, 11, 28), "month_complete": True}


def test_hold_why_first_purchase_saved_factors_and_configured_rule():
    kwargs = _hold_why_example()
    result = hold_view(**kwargs)
    why = result["positions"][0]["why"]
    assert why == {
        "bought": {"date": "2026-11-25", "price": 120.0, "rank": 3, "of": 60, "roe": 0.61,
                   "momentum": 3.25, "quality_better_than_pct": 80.0,
                   "trend_better_than_pct": 97.0, "reason": "top_25", "approx_from": None},
        "now": {"rank": 3, "of": 60, "roe": 0.61, "momentum": 3.25,
                "quality_better_than_pct": 80.0, "trend_better_than_pct": 97.0, "as_of": "2026-11-28"},
        "status": "keep_top", "flags": [], "basis": "purchase",
        "sentence": "Bought on 25 Nov at rank 3 of 60; return on equity 61% beat 80% of the group; "
                    "12-month trend +325% beat 97%; today it ranks 3, so it stays.",
    }
    assert result["rule"] == {"group_size": 60, "holdings": 25, "keep_rank": 40,
                               "keep_size_rank": 80, "quality": "return on equity",
                               "trend": "price change over 12 months, ignoring the latest month",
                               "next_rebalance": "2026-12-01"}
    # The request's mark-to-market price cannot change the saved explanation.
    kwargs["prices"] = {"AAA": 99999}
    assert hold_view(**kwargs)["positions"][0]["why"] == why
    custom = hold_view(**kwargs, cfg={"size_group": 50, "holdings": 2, "keep_rank": 4})
    assert custom["rule"]["group_size"] == 50
    assert custom["positions"][0]["why"]["status"] == "keep_band"
    assert custom["positions"][0]["why"]["now"]["of"] == 60
    kwargs["snapshot"]["report"]["first_purchase"] = False
    assert hold_view(**kwargs)["positions"][0]["why"]["bought"]["reason"] == "replacement"


@pytest.mark.parametrize("purchase_saved", [True, False])
@pytest.mark.parametrize("rank,off_list,missing,flags,status", [
    (31, False, False, [], "keep_band"),
    (41, False, False, [], "leaving"),
    (3, True, False, [], "off_list"),
    (3, False, True, [], "leaving"),
    (None, False, False, ["no_momentum"], "leaving"),
    (None, False, False, [], "unknown"),
])
def test_hold_why_current_retention_status(rank, off_list, missing, flags, status, purchase_saved):
    kwargs = _hold_why_example()
    if not purchase_saved:
        kwargs["snapshot"] = None
        kwargs["ranking_snapshot"]["date"] = "2026-11-29"
    selection = kwargs["ranking_snapshot"]["selection"]
    selection["candidates"][2].update(rank=rank, flags=flags)
    if "no_momentum" in flags:
        selection["candidates"][2].update(momentum=None, trend_better_than_pct=None)
    if missing:
        selection["candidates"].pop(2)
    if off_list:
        selection["exits_off_list"] = ["AAA"]
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["status"] == status and why["bought"]["rank"] == (3 if purchase_saved else None)
    assert why["basis"] == ("purchase" if purchase_saved else "today")
    assert why["flags"] == (["no_trend_data"] if flags else [])
    assert len(why["sentence"]) <= 240 and "None" not in why["sentence"]
    if status == "keep_band":
        assert "would not be bought now" in why["sentence"] and "40 or better" in why["sentence"]
    elif status == "off_list":
        assert "next daily check" in why["sentence"]
    elif status == "leaving":
        assert "next rebalance" in why["sentence"]
        if "no_momentum" in flags:
            assert "today it has no price trend data, so it cannot be ranked" in why["sentence"]
            assert "outside the group" not in why["sentence"]


def test_hold_why_leaving_outside_the_ranked_group():
    kwargs = _hold_why_example()
    kwargs["ranking_snapshot"]["selection"]["candidates"].pop(2)
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["now"]["rank"] is None and why["now"]["of"] == 59
    assert why["sentence"].endswith(
        "today it is outside the group the bot ranks, so it will be sold at the next rebalance.")


def test_hold_why_trend_only_and_legacy_percentiles_require_complete_factor_columns():
    kwargs = _hold_why_example()
    for snapshot in (kwargs["snapshot"], kwargs["ranking_snapshot"]):
        candidate = snapshot["selection"]["candidates"][2]
        candidate.pop("quality_better_than_pct")
        candidate.pop("trend_better_than_pct")
        candidate.update(roe=None, flags=["no_roe"])
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["flags"] == ["no_quality_data"]
    assert why["bought"]["quality_better_than_pct"] is None
    assert why["bought"]["trend_better_than_pct"] == pytest.approx(32 / 60 * 100)
    assert "trend alone" in why["sentence"] and "return on equity" in why["sentence"]
    # Omitting a legacy field is not proof of a missing factor. The other
    # factor can still be ranked from its complete saved column.
    kwargs["snapshot"]["selection"]["candidates"][0].pop("momentum")
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["bought"]["trend_better_than_pct"] is None
    assert why["now"]["trend_better_than_pct"] == pytest.approx(32 / 60 * 100)
    kwargs = _hold_why_example()
    kwargs["ranking_snapshot"]["selection"]["candidates"][2].update(roe=None, flags=["no_roe"])
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["bought"]["roe"] == 0.61 and "return on equity 61%" in why["sentence"]
    assert "now ranked on trend alone" in why["sentence"]


def test_hold_why_missing_purchase_fields_never_borrow_current_ranking():
    kwargs = _hold_why_example()
    historical = kwargs["snapshot"]["selection"]["candidates"][2]
    for key in ("roe", "quality_better_than_pct"):
        historical.pop(key)
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["bought"]["roe"] is None and why["bought"]["quality_better_than_pct"] is None
    assert "return on equity" not in why["sentence"] and "None" not in why["sentence"]
    assert why["basis"] == "purchase" and why["bought"]["approx_from"] is None
    # A ranking outside the approximation window explains today, not the purchase.
    kwargs["snapshot"] = None
    kwargs["ranking_snapshot"]["date"] = "2026-11-29"
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["bought"] == {"date": "2026-11-25", "price": 120.0, "rank": None, "of": None,
                              "roe": None, "momentum": None, "quality_better_than_pct": None,
                              "trend_better_than_pct": None, "reason": "top_25", "approx_from": None}
    assert why["now"]["rank"] == 3
    assert why["basis"] == "today"
    assert why["sentence"] == (
        "Bought on 25 Nov as one of the best 25. Today it ranks 3 of 60: "
        "return on equity 61% beats 80% of the group; 12-month trend +325% beats 97%, so it stays.")
    kwargs["ranking_snapshot"] = None
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["status"] == "unknown" and all(value is None for value in why["now"].values())
    assert why["basis"] == "today"
    assert why["sentence"] == "Bought on 25 Nov; no saved ranking is available to explain whether it stays."
    kwargs["transactions"] = []
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert all(value is None for value in why["bought"].values())
    assert why["sentence"] == "Purchase date unavailable; no saved ranking is available to explain whether it stays."
    kwargs["ranking_snapshot"] = {"date": "2026-11-28", "selection": {
        "candidates": [], "notes": ["halal list unavailable"]}}
    assert hold_view(**kwargs)["positions"][0]["why"]["status"] == "unknown"


@pytest.mark.parametrize("rank,roe,trend,quality,percentile,flags,expected", [
    (1, 1.27, 2.05, 98, 95, [],
     ("Bought on 25 Nov as one of the best 25. Today it ranks 1 of 60: return on equity 127% "
      "beats 98% of the group; 12-month trend +205% beats 95%, so it stays.")),
    (26, 0.57, -0.02, 80, 30, [],
     ("Bought on 25 Nov as one of the best 25. Today it ranks 26 of 60: return on equity 57% "
      "beats 80% of the group; 12-month trend -2.0% beats 30%: it would not be bought now, "
      "but is kept at rank 40 or better.")),
    (1, None, 2.05, None, 95, ["no_roe"],
     ("Bought on 25 Nov as one of the best 25. Today it ranks 1 of 60: its filings gave no "
      "usable return on equity, so it is ranked on trend alone; 12-month trend +205% beats 95%, so it stays.")),
])
def test_hold_why_explains_today_when_purchase_factors_missing(rank, roe, trend, quality, percentile, flags, expected):
    kwargs = _hold_why_example()
    kwargs["snapshot"] = None
    kwargs["ranking_snapshot"]["date"] = "2026-11-29"
    kwargs["ranking_snapshot"]["selection"]["candidates"][2].update(
        rank=rank, roe=roe, momentum=trend, quality_better_than_pct=quality,
        trend_better_than_pct=percentile, flags=flags)
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["basis"] == "today" and why["bought"]["rank"] is None
    assert why["sentence"] == expected and len(expected) <= 240
    if rank == 1:
        custom = hold_view(**kwargs, cfg={"holdings": 10})["positions"][0]["why"]
        assert "best 10" in custom["sentence"]


def test_hold_why_first_ranking_approximation_uses_earliest_legacy_factors():
    kwargs = _hold_why_example()
    earliest = json.loads(json.dumps(kwargs["ranking_snapshot"]))
    earliest.update(date="2026-11-26", run_id="20261126")
    earliest.pop("report")
    earliest["selection"]["candidates"][2].pop("quality_better_than_pct")
    earliest["selection"]["candidates"][2].pop("trend_better_than_pct")
    kwargs["snapshot"] = None
    kwargs["ranking_snapshot"].pop("report")
    kwargs["ranking_snapshot"]["selection"]["candidates"][2].update(rank=1, roe=1.27, momentum=2.05)
    kwargs["events"] = [
        _event("v2-hold", "ranking_snapshot", kwargs["ranking_snapshot"], identity=2),
        _event("v2-hold", "ranking_snapshot", earliest),
    ]
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["basis"] == "purchase"
    assert (why["bought"]["date"], why["bought"]["price"], why["bought"]["approx_from"],
            why["bought"]["rank"], why["bought"]["of"]) == ("2026-11-25", 120, "2026-11-26", 3, 60)
    assert why["bought"]["roe"] == 0.61 and why["bought"]["momentum"] == 3.25
    assert why["bought"]["quality_better_than_pct"] == 100
    assert why["bought"]["trend_better_than_pct"] == pytest.approx(32 / 60 * 100)
    assert why["now"]["rank"] == 1 and why["now"]["roe"] == 1.27
    assert why["sentence"] == (
        "Bought on 25 Nov; ranked 3 of 60 on 26 Nov, the first saved ranking: return on equity 61% "
        "beat 100% of the group; 12-month trend +325% beat 53%; today it ranks 1, so it stays.")
    # Current missing quality remains distinct from usable historical quality.
    current = kwargs["ranking_snapshot"]["selection"]["candidates"][2]
    current.update(rank=20, roe=None, momentum=0.29, quality_better_than_pct=None,
                   trend_better_than_pct=58, flags=["no_roe"])
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["bought"]["roe"] == 0.61 and why["now"]["roe"] is None
    assert why["sentence"] == (
        "Bought on 25 Nov; ranked 3 of 60 on 26 Nov, the first saved ranking: return on equity 61% "
        "beat 100%; 12-month trend +325% beat 53%; now ranked on trend alone: filings gave no usable "
        "return on equity; today it ranks 20, so it stays.")
    assert len(why["sentence"]) <= 240
    current.update(rank=None, momentum=None, trend_better_than_pct=None, flags=["no_roe", "no_momentum"])
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["sentence"] == (
        "Bought 25 Nov; first saved ranking, 26 Nov: rank 3 of 60: ROE 61% beat 100%; "
        "12-month trend +325% beat 53%; no current quality data; "
        "today it has no price trend data, so it cannot be ranked, so it will be sold at the next rebalance.")
    assert len(why["sentence"]) <= 240 and "trend alone" not in why["sentence"]
    earliest["selection"]["candidates"][2].update(roe=None, flags=["no_roe"])
    kwargs["events"][1] = _event("v2-hold", "ranking_snapshot", earliest)
    current.update(rank=20, momentum=0.29, flags=["no_roe"])
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["sentence"].count("trend alone") == 1
    # Daily rankings cannot manufacture opening fills or overwrite an exact purchase.
    kwargs["transactions"] = []
    assert hold_view(**kwargs)["positions"][0]["why"]["bought"]["date"] is None
    exact = _hold_why_example()
    exact["events"] = kwargs["events"]
    why = hold_view(**exact)["positions"][0]["why"]
    assert why["bought"]["approx_from"] is None and why["bought"]["trend_better_than_pct"] == 97


@pytest.mark.parametrize("first_date,scenario,expected", [
    ("2026-11-28", "initial", "2026-11-28"),
    ("2026-11-29", "initial", None),
    ("2026-11-24", "initial", None),
    ("2026-11-25", "initial", None),
    ("2026-11-26", "missing_symbol", None),
    ("2026-11-26", "replacement_flag", None),
    ("2026-11-26", "later_buy", None),
])
def test_hold_why_approximation_is_only_initial_purchase_within_three_calendar_days(first_date, scenario, expected):
    kwargs = _hold_why_example()
    earliest = json.loads(json.dumps(kwargs["ranking_snapshot"]))
    earliest.update(date=first_date, run_id=first_date.replace("-", ""))
    earliest.pop("report")
    kwargs["snapshot"] = None
    kwargs["ranking_snapshot"].update(date="2026-11-30", run_id="20261130")
    # Purchase fills early in the day and a late third-day snapshot still count
    # as three calendar days, even when their timestamps are over 72 hours apart.
    kwargs["transactions"][0]["at"] = "2026-11-25T05:01:00Z"
    if scenario == "missing_symbol":
        earliest["selection"]["candidates"].pop(2)
    elif scenario == "replacement_flag":
        kwargs["snapshot"] = {"date": "2026-11-25", "report": {"first_purchase": False}}
    elif scenario == "later_buy":
        kwargs["transactions"].insert(0, {**kwargs["transactions"][0], "symbol": "OLD", "id": 0,
            "at": "2026-10-01T15:00:00Z", "client_order_id": "v2-hold-20261001-1-OLD"})
    kwargs["events"] = [_event("v2-hold", "ranking_snapshot", earliest, at=first_date + "T23:59:00-05:00")]
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["bought"]["approx_from"] == expected
    assert why["bought"]["rank"] == (3 if expected else None)
    assert why["basis"] == ("purchase" if expected else "today")
    assert len(why["sentence"]) <= 240 and why["sentence"].endswith(".")
    if expected:
        # The newest daily ranking alone is sufficient when no event list was supplied.
        kwargs["events"] = []
        kwargs["ranking_snapshot"] = earliest
        assert hold_view(**kwargs)["positions"][0]["why"]["bought"]["approx_from"] == expected


def test_hold_why_ownership_episode_preserves_topups_splits_and_resets_after_sale():
    kwargs = _hold_why_example()
    original = kwargs["snapshot"]
    later = json.loads(json.dumps(original))
    later.update(date="2026-12-01", run_id="20261201")
    later["selection"]["candidates"][2]["rank"] = 8
    topup = {**kwargs["transactions"][0], "id": 3, "at": "2026-12-01T15:00:00Z",
             "client_order_id": "v2-hold-20261201-1-AAA", "quantity": 1, "price": 180}
    later["report"] = {"first_purchase": False, "fills": [topup]}
    kwargs["events"] = [_event("v2-hold", "rebalance_snapshot", original, at="2026-11-25T16:00:00Z")]
    kwargs["snapshot"] = later
    kwargs["transactions"].extend([topup, {"id": 4, "sleeve": "hold", "symbol": "AAA",
        "side": "adjustment", "quantity": 4, "filled_qty_total": 8, "price": 67.5,
        "at": "2026-12-02T15:00:00Z"}])
    kwargs["positions"][0].update(quantity=8, avg_cost=67.5)
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert (why["bought"]["date"], why["bought"]["price"], why["bought"]["rank"]) == ("2026-11-25", 120, 3)
    kwargs["transactions"].extend([
        {**topup, "id": 5, "side": "sell", "quantity": 8, "at": "2026-12-03T15:00:00Z"},
        {**topup, "id": 6, "quantity": 2, "price": 90, "at": "2027-01-04T15:00:00Z",
         "client_order_id": "v2-hold-20270104-1-AAA"},
    ])
    replacement = json.loads(json.dumps(later))
    replacement.update(date="2027-01-04", run_id="20270104")
    replacement["selection"]["candidates"][2]["rank"] = 5
    replacement["report"]["fills"] = [kwargs["transactions"][-1]]
    kwargs["events"].append(_event("v2-hold", "rebalance_snapshot", later, identity=2))
    kwargs["snapshot"] = replacement
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert (why["bought"]["date"], why["bought"]["price"], why["bought"]["rank"],
            why["bought"]["reason"]) == ("2027-01-04", 90, 5, "replacement")


def test_hold_why_purchase_snapshot_matches_order_retry_not_later_recovery_selection():
    kwargs = _hold_why_example()
    first = json.loads(json.dumps(kwargs["snapshot"]))
    first["report"]["fills"] = []
    first["selection"]["candidates"][2]["rank"] = 10
    kwargs["events"] = [_event("v2-hold", "rebalance_snapshot", first, at="2026-11-25T15:00:00Z")]
    kwargs["snapshot"]["report"]["first_purchase"] = False
    bought = hold_view(**kwargs)["positions"][0]["why"]["bought"]
    assert bought["rank"] == 3 and bought["reason"] == "top_25"
    # A recovery receipt from another run cannot supply the original factors.
    kwargs["events"] = []
    kwargs["snapshot"]["date"] = "2026-12-01"
    kwargs["snapshot"]["run_id"] = "20261201"
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["bought"]["date"] == "2026-11-25" and why["bought"]["rank"] is None
    saved_transactions = kwargs["transactions"]
    kwargs["transactions"] = []
    why = hold_view(**kwargs)["positions"][0]["why"]
    assert why["bought"]["date"] == "2026-11-25" and why["bought"]["rank"] is None
    assert why["bought"]["price"] == 120
    kwargs["transactions"] = saved_transactions
    # Hashed legacy IDs use their original intent date, not recovery time.
    coid = "v2-hold-abcdef0123456789-1-AAA"
    for row in kwargs["transactions"]:
        row.update(client_order_id=coid, at="2026-12-01T15:00:00Z")
    kwargs["events"] = [_event("v2-hold", "order_intent", {}, headline=coid, at="2026-11-25T15:00:00Z")]
    assert hold_view(**kwargs)["positions"][0]["why"]["bought"]["date"] == "2026-11-25"


@pytest.mark.parametrize("status,rank,flags,needle", [
    ("keep_top", 3, [], "so it stays"),
    ("keep_band", 31, [], "40 or better"),
    ("leaving", 41, [], "next rebalance"),
    ("off_list", None, [], "next daily check"),
    ("unknown", None, [], "no saved ranking"),
    ("keep_band", 31, ["no_quality_data"], "trend alone"),
    ("leaving", None, ["no_quality_data", "no_trend_data"], "no current quality data"),
])
def test_hold_sentence_rounding_missing_fields_and_complete_length_cap(status, rank, flags, needle):
    bought = {"date": "2025-11-25", "rank": 3, "of": 60, "roe": 0.06125,
              "momentum": 3.254, "quality_better_than_pct": 80.4, "trend_better_than_pct": 97.2}
    sentence = hold_sentence(bought, {"rank": rank}, status, flags)
    assert len(sentence) <= 240 and sentence.endswith(".") and needle in sentence
    assert "2025" not in sentence and "25 Nov" in sentence
    if status == "keep_top":
        assert "6.1%" in sentence and "+325%" in sentence and "80%" in sentence
    missing = hold_sentence({}, {"rank": rank}, status, flags)
    assert len(missing) <= 240 and "None" not in missing and needle in missing


def test_activity_groups_rebalances_partial_fills_and_thesis_lifecycle():
    transactions = [
        {"id": 1, "sleeve": "hold", "symbol": "BRK-B", "side": "buy", "quantity": 1,
         "client_order_id": "v2-hold-20260202-1-BRK-B", "at": "2026-02-02T15:00:00Z"},
        {"id": 2, "sleeve": "hold", "symbol": "BRK-B", "side": "buy", "quantity": 2,
         "client_order_id": "v2-hold-20260202-1-BRK-B", "at": "2026-02-02T15:01:00Z"},
        {"id": 3, "sleeve": "hold", "symbol": "ABC", "side": "buy", "quantity": 1,
         "client_order_id": "v2-hold-abcdef0123456789-1-ABC", "at": "2026-02-02T15:02:00Z"},
        {"id": 4, "sleeve": "hold", "symbol": "OLD", "side": "sell", "quantity": 4,
         "client_order_id": "v2-hold-20260202-0-OLD", "at": "2026-02-02T15:03:00Z"},
    ]
    events = [_event("v2-hold", "rebalance_snapshot", {
        "date": "2026-02-02", "run_id": "20260202",
        "selection": {}, "report": {"fills": transactions}}, at="2026-02-02T15:04:00Z")]
    thesis_events = [
        {"thesis_id": 7, "kind": "status", "detail": {"from": "pending_entry", "to": "open",
         "reason": "entry complete"}, "at": "2026-02-02T14:00:00Z"},
        {"thesis_id": 7, "kind": "status", "detail": {"from": "open", "to": "open",
         "reason": "renewed"}, "at": "2026-02-02T15:30:00Z"},
        {"thesis_id": 7, "kind": "status", "detail": {"from": "closing", "to": "closed",
         "reason": "proven_wrong"}, "at": "2026-02-03T14:00:00Z"},
        {"thesis_id": 8, "kind": "status", "detail": {"from": "waiting", "to": "pending_entry",
         "reason": "trigger met"}, "at": "2026-02-01T14:00:00Z"},
    ]
    result = activity(transactions, thesis_events, events,
                      theses=[{"id": 7, "proposal": {"title": "New chips"}}], limit=30)
    assert len(result) == 4
    assert result[0]["kind"] == "closed"
    assert result[0]["text"] == "Thesis New chips closed: proven_wrong."
    assert result[1]["text"] == "Monthly rebalance: bought 2, sold 1."
    assert len(result[1]["detail"]["transactions"]) == 4
    assert result[2]["text"] == "Thesis New chips opened: entry complete."
    assert result[3]["kind"] == "triggered"
    assert [item["at"] for item in result] == sorted([item["at"] for item in result], reverse=True)
    assert len(activity(transactions, thesis_events, events, limit=2)) == 2


def test_monthly_reports_use_previous_close_and_month_peak_for_drawdown():
    daily = [_daily("hold", "2026-01-02", 100, 100), _daily("hold", "2026-01-20", 120, 102),
             _daily("hold", "2026-01-30", 90, 105), _daily("hold", "2026-02-02", 99, 110),
             _daily("hold", "2026-02-03", 81, 108), _daily("hold", "2026-02-04", 108, 115.5),
             _daily("hunt", "2026-02-02", 50, 100), _daily("hunt", "2026-02-04", 55, 104)]
    result = reports(daily, [], accounts=[_account("hold", 100), _account("hunt", 50)])
    assert result["weekly"] == []
    assert [(row["month"], row["sleeve"]) for row in result["monthly"]] == [
        ("2026-02", "hold"), ("2026-02", "hunt"), ("2026-01", "hold")]
    february, hunt, january = result["monthly"]
    assert january["return_pct"] == pytest.approx(-10)
    assert january["benchmark_return_pct"] == pytest.approx(5)
    assert january["max_drawdown_pct"] == pytest.approx(25)
    assert february["return_pct"] == pytest.approx(20)
    assert february["benchmark_return_pct"] == pytest.approx(10)
    assert february["max_drawdown_pct"] == pytest.approx((99 - 81) / 99 * 100)
    assert hunt["return_pct"] == pytest.approx(10)
    assert hunt["max_drawdown_pct"] == 0


def test_monthly_reports_count_launch_from_budget_and_comparison_from_first_reading():
    accounts = [_account("hold", 100)]
    daily = [_daily("hold", "2026-11-25", 103, 100)]
    first = reports(daily, [], accounts=accounts)["monthly"][0]
    assert first["return_pct"] == pytest.approx(3)
    assert first["from"] == "budget"
    assert first["benchmark_return_pct"] is None
    assert "benchmark_from" not in first

    daily.append(_daily("hold", "2026-11-26", 105, 100.4))
    launch = reports(daily, [], accounts=accounts)["monthly"][0]
    assert launch["return_pct"] == pytest.approx(5)
    assert launch["from"] == "budget"
    assert launch["benchmark_return_pct"] == pytest.approx(0.4)
    assert launch["benchmark_from"] == "2026-11-25"
    assert launch["max_drawdown_pct"] == 0

    daily.append(_daily("hold", "2026-12-01", 107.1, 101.404))
    following = reports(daily, [], accounts=accounts)["monthly"][0]
    assert following["return_pct"] == pytest.approx(2)
    assert following["from"] == "2026-11-26"
    assert following["benchmark_return_pct"] == pytest.approx(1)

    dropped = reports([_daily("hold", "2026-11-25", 97)], [], accounts=accounts)["monthly"][0]
    assert dropped["return_pct"] == pytest.approx(-3)
    assert dropped["max_drawdown_pct"] == pytest.approx(3)


@pytest.mark.parametrize(("today", "complete", "expected"), [
    (date(2026, 11, 15), True, "2026-12-01"),
    (date(2026, 11, 15), False, "2026-11-02"),
    (date(2026, 12, 20), True, "2027-01-04"),
])
def test_next_rebalance_date_uses_first_trading_day(today, complete, expected):
    assert next_rebalance_date(today, complete) == expected


def test_write_guard_rejects_remote_clients_and_foreign_origins():
    from fastapi import HTTPException
    from starlette.requests import Request

    from mrmrktkt.dashboard.controls import ensure_local_write

    def request(host, origin=None):
        headers = [] if origin is None else [(b"origin", origin.encode())]
        return Request({"type": "http", "client": (host, 1234), "headers": headers})

    for host, origin in [("192.0.2.2", None), ("127.0.0.1", "https://foreign.example"),
                         ("127.0.0.1", "null"), ("127.0.0.1", "localhost"),
                         ("127.0.0.1", "http://[::1]"),
                         ("127.0.0.1", "http://localhost:"),
                         ("127.0.0.1", "http://localhost:bad")]:
        with pytest.raises(HTTPException) as error:
            ensure_local_write(request(host, origin))
        assert error.value.status_code == 403
    for host, origin in [("127.0.0.1", None), ("::1", None),
                         ("127.0.0.1", "http://localhost:5173")]:
        ensure_local_write(request(host, origin))


def test_v2_routes_require_enabled_and_initialised_ledger(dashboard_client_options):
    from fastapi.testclient import TestClient

    from mrmrktkt.core.config import AppConfig
    from mrmrktkt.core.event_bus import EventBus
    from mrmrktkt.dashboard.app import create_app

    config = AppConfig()
    app = create_app(EventBus(), None, config=config)
    reads = ["overview", "history", "sleeves/hold/history", "hold", "hunt", "activity", "crypto",
             "reports", "settings", "costs", "live"]
    writes = ["pause", "resume", "sleeves/hold/pause", "sleeves/hold/resume"]
    with TestClient(app, **dashboard_client_options) as client:
        for enabled in (False, True):
            config.v2.enabled = enabled
            for method, paths in ((client.get, reads), (client.post, writes)):
                for path in paths:
                    response = method(f"/api/v2/{path}")
                    assert response.status_code == 503
                    assert response.json()["detail"]


async def test_v2_local_controls_share_pause_and_reset_sleeve_peak(tmp_path, dashboard_client_options):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from mrmrktkt.core.config import AppConfig
    from mrmrktkt.core.event_bus import EventBus
    from mrmrktkt.crypto_swing.engine import CryptoSwingEngine
    from mrmrktkt.dashboard.app import create_app
    from mrmrktkt.dashboard.controls import TradingControl
    from mrmrktkt.dashboard.telegram import TelegramNotifier
    from mrmrktkt.sleeves.engine_v2 import V2Engine
    from mrmrktkt.sleeves.ledger import SleeveLedger
    from mrmrktkt.sleeves.monitor import SleeveMonitor
    from mrmrktkt.storage.database import Database
    from mrmrktkt.storage.models import EventRecord, Sleeve

    class Bars:
        async def last_prices(self, symbols):
            return dict.fromkeys(symbols, 120.0)

    config = AppConfig()
    config.v2.enabled = True
    db = Database(tmp_path / "v2-routes.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hold": 1000, "hunt": 500, "crypto": 500})
        await ledger.record_fill("hold", "AAA", "buy", 2, 100, 0, "seed", datetime.now(UTC))
        control = TradingControl(db=db)
        monitor = SleeveMonitor(ledger, Bars(), list, config.v2, None)
        bus = EventBus()
        notifier = TelegramNotifier("", "1", bus)
        notifier.set_trading_control(control)
        bootstrap = SimpleNamespace(
            config=config, sleeve_ledger=ledger, sleeve_monitor=monitor, trading_control=control,
            telegram=None, hold_sleeve=None, crypto_swing_sleeve=SimpleNamespace(market=SimpleNamespace()),
        )
        stock = V2Engine(bootstrap)
        crypto = CryptoSwingEngine(bootstrap)
        app = create_app(bus, db, config=config, trading_control=control)
        app.state.sleeve_ledger = ledger
        app.state.sleeve_monitor = monitor
        with TestClient(app, **dashboard_client_options) as client:
            overview = client.get("/api/v2/overview")
            assert overview.status_code == 200
            assert overview.json()["total"]["value"] == 2040
            assert overview.json()["account_type"] == "paper"
            # Even a contradictory execution label cannot misidentify the endpoint.
            config.broker.alpaca_paper = False
            assert client.get("/api/v2/overview").json()["account_type"] == "live"
            config.broker.alpaca_paper = True
            assert client.get("/api/v2/settings").json() == config.v2.model_dump(mode="json")
            assert client.post("/api/v2/pause").json() == {"state": "paused"}
            assert notifier.paused and not stock._trading_allowed() and not crypto.sleeve.orders_allowed()
            assert client.post("/api/v2/resume").json() == {"state": "running"}
            assert not notifier.paused and stock._trading_allowed() and crypto.sleeve.orders_allowed()
            paused = client.post("/api/v2/sleeves/hold/pause")
            assert paused.status_code == 200 and paused.json()["state"] == "paused"
            resumed = client.post("/api/v2/sleeves/hold/resume")
            assert resumed.status_code == 200 and resumed.json()["value"] == 1040
            assert client.get("/api/v2/sleeves/unknown/history").status_code == 404
            assert client.post("/api/v2/sleeves/unknown/pause").status_code == 404
        async with db.session() as session:
            account = await session.get(Sleeve, "hold")
            assert account.state == "active" and account.peak_value == 1040
            kinds = list(await session.scalars(select(EventRecord.event_type).where(
                EventRecord.source == "v2-controls").order_by(EventRecord.id)))
            assert kinds == ["global_paused", "global_resumed", "sleeve_paused", "sleeve_resumed"]
    finally:
        await db.close()


@pytest.fixture
def control_route_request(monkeypatch):
    from types import SimpleNamespace

    from mrmrktkt.core.config import AppConfig
    from mrmrktkt.dashboard import controls

    config = AppConfig()
    config.v2.enabled = True
    ledger = SimpleNamespace(_db=None)
    monitor = SimpleNamespace(ledger=ledger)
    control = controls.TradingControl(ledger=ledger, monitor=monitor)
    state = SimpleNamespace(config=config, sleeve_ledger=ledger, sleeve_monitor=monitor,
                            trading_control=control, notifications=None)

    def request_for(result):
        async def outcome(*_args, **_kwargs):
            return result

        monkeypatch.setattr(controls, "set_global_paused", outcome)
        monkeypatch.setattr(controls, "change_sleeve_state", outcome)
        return SimpleNamespace(app=SimpleNamespace(state=state))

    return request_for


@pytest.mark.parametrize("target", ["bot", "hold"])
@pytest.mark.parametrize(("status", "status_code", "detail"), [
    ("failed", 503, "Current prices are unavailable. Buying remains paused."),
    ("superseded", 409, "A newer pause replaced this resume."),
    ("in_progress", 503, "Resume is still in progress. Buying remains paused."),
])
async def test_resume_routes_reject_outcomes_that_have_not_resumed(
    control_route_request, target, status, status_code, detail,
):
    from fastapi import HTTPException

    from mrmrktkt.dashboard.routes import v2_resume, v2_resume_sleeve

    request = control_route_request({"status": status, "state": "paused", "detail": detail,
                                     "persistent": False})
    with pytest.raises(HTTPException) as error:
        if target == "bot":
            await v2_resume(request)
        else:
            await v2_resume_sleeve(request, target)
    assert error.value.status_code == status_code
    assert error.value.detail == detail


@pytest.mark.parametrize("target", ["bot", "hold"])
@pytest.mark.parametrize("status", ["saved", "not_paused"])
async def test_resume_routes_accept_saved_and_already_active(
    control_route_request, target, status,
):
    from mrmrktkt.dashboard.routes import v2_resume, v2_resume_sleeve

    state = "running" if target == "bot" else "active"
    request = control_route_request({"status": status, "state": state, "persistent": True})
    result = (await v2_resume(request) if target == "bot"
              else await v2_resume_sleeve(request, target))
    assert result["state"] == state


@pytest.mark.parametrize("target", ["bot", "hold"])
@pytest.mark.parametrize(("status", "detail"), [
    ("not_saved", "Buying stays paused. The pause is not saved yet; saving is being retried."),
    ("in_progress", "The request is still in progress."),
])
async def test_pause_routes_keep_unsaved_pauses_successful(
    control_route_request, target, status, detail,
):
    from mrmrktkt.dashboard.routes import v2_pause, v2_pause_sleeve

    request = control_route_request({"status": status, "state": "paused", "persistent": False,
                                     "in_progress": status == "in_progress", "detail": detail})
    result = (await v2_pause(request) if target == "bot"
              else await v2_pause_sleeve(request, target))
    assert result["state"] == "paused"
    assert result["persistent"] is False
    assert result["detail"] == detail


async def test_sleeve_control_preserves_pause_when_account_has_not_started(control_route_request):
    from fastapi import HTTPException

    from mrmrktkt.dashboard.routes import v2_pause_sleeve, v2_resume_sleeve

    detail = "Buying could not be resumed now."
    request = control_route_request({
        "status": "failed", "name": "hold", "state": "paused", "state_reason": "manual",
        "persistent": False, "started": False, "detail": detail,
    })
    paused = await v2_pause_sleeve(request, "hold")
    assert paused["state"] == "paused" and paused["persistent"] is False
    assert paused["detail"] == "Buying stays paused. The pause is not saved yet; saving is being retried."
    with pytest.raises(HTTPException) as error:
        await v2_resume_sleeve(request, "hold")
    assert error.value.status_code == 503 and error.value.detail == detail


async def test_first_day_sleeve_endpoints_mark_holdings_or_return_null(tmp_path, dashboard_client_options):
    from fastapi.testclient import TestClient

    from mrmrktkt.core.config import AppConfig
    from mrmrktkt.core.event_bus import EventBus
    from mrmrktkt.dashboard.app import create_app
    from mrmrktkt.sleeves.ledger import SleeveLedger
    from mrmrktkt.sleeves.monitor import SleeveMonitor
    from mrmrktkt.sleeves.price_cache import get_price_cache
    from mrmrktkt.storage.database import Database

    class Prices:
        available = True

        async def last_prices(self, symbols):
            if not self.available:
                raise RuntimeError("prices unavailable")
            prices = {"AAA": 120.0, "BTC/USDT": 150.0}
            return {symbol: prices[symbol] for symbol in symbols}

    cfg = AppConfig()
    cfg.v2.enabled = True
    db = Database(tmp_path / "first-day-values.db")
    await db.initialize()
    try:
        ledger = SleeveLedger(db)
        await ledger.initialise({"hold": 1000, "hunt": 500, "crypto": 500})
        for sleeve, symbol, quantity in (("hold", "AAA", 2), ("crypto", "BTC/USDT", 1)):
            await ledger.record_fill(sleeve, symbol, "buy", quantity, 100, 0,
                                     f"first-{sleeve}", datetime.now(UTC))
        prices = Prices()
        app = create_app(EventBus(), db, config=cfg)
        app.state.sleeve_ledger = ledger
        app.state.sleeve_monitor = SleeveMonitor(ledger, prices, list, cfg.v2, None,
                                                crypto_market=prices)
        with TestClient(app, **dashboard_client_options) as client:
            for path in ("/api/sleeves", "/api/v2/overview"):
                response = client.get(path)
                assert response.status_code == 200
                payload = response.json()
                rows = payload if isinstance(payload, list) else payload["sleeves"]
                assert {row["name"]: row["value"] for row in rows} == {
                    "hold": 1040, "hunt": 500, "crypto": 550}
                assert all(row["return_pct"] is None for row in rows)
                if isinstance(payload, dict):
                    assert payload["total"]["value"] == 2090
            prices.available = False
            get_price_cache(prices).clear()
            for path in ("/api/sleeves", "/api/v2/overview"):
                response = client.get(path)
                assert response.status_code == 200
                payload = response.json()
                rows = payload if isinstance(payload, list) else payload["sleeves"]
                assert {row["name"]: row["value"] for row in rows} == {
                    "hold": None, "hunt": 500, "crypto": None}
                if isinstance(payload, dict):
                    assert payload["total"]["value"] is None
    finally:
        await db.close()


async def _seed_hunt_real_case(db):
    from sqlalchemy import select

    from mrmrktkt.core.config import AppConfig
    from mrmrktkt.hunt.schema import ThesisProposal
    from mrmrktkt.hunt.store import ThesisStore
    from mrmrktkt.sleeves.ledger import SleeveLedger
    from mrmrktkt.storage.models import EventRecord, Sleeve, SleeveDaily, SleeveTransaction

    cfg = AppConfig()
    cfg.v2.enabled = cfg.v2.hunt.enabled = True
    cfg.v2.hunt.min_hold_days = 3
    ledger, store = SleeveLedger(db), ThesisStore(db)
    await ledger.initialise({"hold": 60000, "hunt": 25000, "crypto": 15000})
    bought = datetime(2026, 12, 1, 20, 19, tzinfo=UTC)
    run_id = await store.record_run(bought, True, 0, {"learning_period": True}, None)
    for identity in (1, 2, 3):
        proposal = ThesisProposal(
            kind="enter_now" if identity == 3 else "wait_for_trigger",
            title="Oil producers may recover as Gulf shipping threats lift oil prices" if identity == 3
            else f"Waiting idea {identity}", story="Oil shipping threats may increase producer earnings.",
            scenarios=[{"name": "base", "description": "Producer earnings recover",
                        "picks": [{"symbol": symbol, "reason": "Oil production exposure"}
                                  for symbol in ("XOM", "CVX", "COP", "EOG")]}],
            trigger="Shipping threat observed", deadline="2026-12-31",
            proven_wrong_if="Oil prices fall despite the shipping threat", conviction="low",
            holding_days=10, expected_gain_pct=10, max_loss_pct=5,
        )
        assert await store.create(proposal, run_id if identity == 3 else None, bought) == identity
    await store.set_status(3, "open", "Entry filled", bought)
    for index, (symbol, quantity, price) in enumerate((
        ("XOM", 2.12281, 162.41), ("CVX", 1.613667, 213.76),
        ("COP", 1.0, 140.49), ("COP", 2.454097, 140.49), ("EOG", 2.246977, 153.40),
    )):
        await ledger.record_fill("hunt", symbol, "buy", quantity, price, 0, f"hunt-3-{symbol}", bought)
        async with db.session() as session:
            fill = await session.scalar(select(SleeveTransaction).order_by(SleeveTransaction.id.desc()).limit(1))
            detail = {"transaction_id": fill.id, "symbol": symbol, "side": "buy",
                      "shares": fill.quantity, "average_price": fill.price, "fees": fill.fees}
        await store.add_event(3, "fill", detail, bought)
    await store.add_event(3, "gain_mark", {"gains": {"XOM": 12, "CVX": 1, "COP": 7, "EOG": 2}},
                          bought + timedelta(minutes=30))
    closes = {"XOM": 165, "CVX": 210, "COP": 145, "EOG": 155}
    invested = math.fsum(quantity * closes[symbol] for symbol, quantity in (
        ("XOM", 2.12281), ("CVX", 1.613667), ("COP", 2.454097), ("EOG", 2.246977)))
    async with db.session() as session:
        account = await session.get(Sleeve, "hunt")
        session.add(SleeveDaily(sleeve="hunt", date="2026-12-01", value=account.cash + invested,
                                cash=account.cash, benchmark_index=100))
        session.add(EventRecord(source="v2-monitor", event_type="daily_prices", headline="hunt:2026-12-01",
                                content_snippet=json.dumps(closes), created_at=bought + timedelta(minutes=41)))
        await session.commit()
    return cfg, ledger


async def test_hunt_route_real_fills_match_overview_and_idea_metadata(tmp_path, monkeypatch, dashboard_client_options):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from mrmrktkt.core.event_bus import EventBus
    from mrmrktkt.dashboard import routes
    from mrmrktkt.dashboard.app import create_app
    from mrmrktkt.storage.database import Database

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 2, 15, tzinfo=UTC).astimezone(tz)

    class NoPrices:
        calls = 0

        async def last_prices(self, symbols):
            self.calls += 1
            raise AssertionError("Recorded closes cover every holding")

    monkeypatch.setattr(routes, "datetime", FrozenDatetime)
    db = Database(tmp_path / "hunt-holdings.db")
    await db.initialize()
    try:
        cfg, ledger = await _seed_hunt_real_case(db)
        prices = NoPrices()
        app = create_app(EventBus(), db, config=cfg)
        app.state.sleeve_ledger = ledger
        app.state.sleeve_monitor = SimpleNamespace(bars=prices)
        with TestClient(app, **dashboard_client_options) as client:
            response = client.get("/api/v2/hunt")
            assert response.status_code == 200
            result = response.json()
            official = next(row for row in client.get("/api/v2/overview").json()["sleeves"]
                            if row["name"] == "hunt")
        assert prices.calls == 0
        assert result["as_of"] == "2026-12-02T15:00:00+00:00"
        assert result["ideas"] == {"open": 1, "waiting": 2, "closed": 0}
        assert result["rule"] == {"min_hold_days": 3, "max_hold_days": 60, "max_open": 8,
                                   "conviction_pct": {"low": 1.0, "medium": 2.0, "high": 3.0}}
        assert [row["symbol"] for row in result["positions"]] == ["COP", "CVX", "EOG", "XOM"]
        expected = {"XOM": (2.12281, 162.41, 165, 12), "CVX": (1.613667, 213.76, 210, 1),
                    "COP": (2.454097, 140.49, 145, 7), "EOG": (2.246977, 153.40, 155, 2)}
        for row in result["positions"]:
            quantity, cost, close, peak = expected[row["symbol"]]
            assert row == pytest.approx({
                "symbol": row["symbol"], "quantity": quantity, "avg_cost": cost,
                "last_price": close, "price_date": "2026-12-01", "value": quantity * close,
                "weight_pct": quantity * close / result["value"] * 100,
                "pnl": quantity * (close - cost), "pnl_pct": (close / cost - 1) * 100,
                "idea_id": 3, "idea_title": "Oil producers may recover as Gulf shipping threats lift oil prices",
                "idea_status": "open", "conviction": "low", "learning_period": True,
                "bought_at": "2026-12-01T20:19:00+00:00", "days_held": 0,
                "may_sell_from": "2026-12-04", "highest_gain_pct": peak,
                "expected_gain_pct": 10, "target_reached": row["symbol"] == "XOM",
            })
        total_cost = math.fsum(quantity * cost for quantity, cost, _, _ in expected.values())
        total_value = math.fsum(quantity * close for quantity, _, close, _ in expected.values())
        assert result["cost_basis"] == pytest.approx(total_cost)
        assert result["invested_value"] == pytest.approx(total_value)
        assert result["pnl"] == pytest.approx(total_value - total_cost)
        assert result["pnl_pct"] == pytest.approx((total_value / total_cost - 1) * 100)
        assert result["cash"] == official["cash"] == pytest.approx(25000 - total_cost)
        assert result["value"] == official["value"] == result["cash"] + result["invested_value"]
    finally:
        await db.close()


async def test_hunt_shared_stock_orphan_provider_fallback_and_empty():
    from types import SimpleNamespace

    from mrmrktkt.dashboard import v2_data
    from mrmrktkt.dashboard.v2_views import hunt_view

    at = datetime(2026, 12, 2, 22, tzinfo=UTC)
    rows = {"accounts": [_account("hunt", 1000, cash=300)], "daily": [],
            "positions": [{"sleeve": "hunt", "symbol": "AAA", "quantity": 5, "avg_cost": 700 / 6},
                          {"sleeve": "hunt", "symbol": "BBB", "quantity": 2, "avg_cost": 20}],
            "theses": [{"id": identity, "status": "open", "run_id": None,
                        "proposal": {"title": f"Idea {identity}", "conviction": "low", "expected_gain_pct": 10}}
                       for identity in (1, 2)],
            "thesis_events": [], "transactions": [], "config": {"hunt": {"min_hold_days": 3}},
            "events": [_event("v2-monitor", "daily_prices", {"AAA": 130}, headline="hunt:2026-12-01")]}
    for identity, owner, side, quantity, price, day in (
        (1, 1, "buy", 4, 100, 23), (2, 2, "buy", 2, 150, 24), (3, 1, "sell", 1, 110, 25),
    ):
        rows["thesis_events"].append({
            "id": identity, "thesis_id": owner, "kind": "fill", "at": f"2026-11-{day}T15:00:00+00:00",
            "detail": {"symbol": "AAA", "side": side, "shares": quantity, "average_price": price, "fees": 1}})

    class Prices:
        calls = []

        async def last_prices(self, symbols):
            self.calls.append(symbols)
            return {"BBB": 25}

    provider = Prices()
    state = SimpleNamespace(sleeve_monitor=SimpleNamespace(bars=provider))
    prices = await v2_data.valuation_prices(state, rows)
    result = hunt_view(rows, prices["hunt"], as_of=at, price_dates=v2_data.recorded_price_dates(rows)["hunt"])
    first, second, orphan = result["positions"]
    assert [(row["symbol"], row["idea_id"], row["quantity"]) for row in result["positions"]] == [
        ("AAA", 1, 3), ("AAA", 2, 2), ("BBB", None, 2)]
    assert first["avg_cost"] == pytest.approx((700 / 6 * 5) / 2 / 3)
    assert second["avg_cost"] == pytest.approx((700 / 6 * 5) / 2 / 2)
    assert first["bought_at"] == "2026-11-23T15:00:00+00:00"
    assert second["bought_at"] == "2026-11-24T15:00:00+00:00"
    assert first["highest_gain_pct"] == pytest.approx(10) and first["target_reached"] is True
    assert second["highest_gain_pct"] is None and second["target_reached"] is None
    assert orphan["avg_cost"] == 20 and orphan["value"] == 50 and orphan["pnl"] == 10
    assert orphan["price_date"] is None
    assert all(orphan[key] is None for key in (
        "idea_id", "idea_title", "idea_status", "conviction", "learning_period", "bought_at",
        "days_held", "may_sell_from", "highest_gain_pct", "expected_gain_pct", "target_reached"))
    assert result["cost_basis"] == pytest.approx(5 * 700 / 6 + 40)
    assert result["value"] == 1000 and result["invested_value"] == 700
    assert result["pnl"] == pytest.approx(700 - (5 * 700 / 6 + 40))
    await v2_data.valuation_prices(state, rows)
    assert provider.calls == [["BBB"]]  # Missing closes use the existing shared cache.
    rows.update(positions=[], theses=[], thesis_events=[], accounts=[_account("hunt", 1000, cash=1000)])
    empty = hunt_view(rows, {}, as_of=at)
    assert empty["positions"] == [] and empty["ideas"] == {"open": 0, "waiting": 0, "closed": 0}
    assert empty["value"] == empty["cash"] == 1000
    assert empty["invested_value"] == empty["cost_basis"] == empty["pnl"] == 0
    assert empty["pnl_pct"] is None


def test_hunt_holding_days_skip_weekend_holiday_and_require_completed_session():
    from mrmrktkt.dashboard.hunt_positions import holding_dates

    bought = "2026-11-25T20:19:00+00:00"  # Thanksgiving is Thursday; Friday closes at 13:00 ET.
    for now, completed in (("2026-11-26T22:00:00+00:00", 0),
                           ("2026-11-27T17:59:00+00:00", 0),
                           ("2026-11-27T18:00:00+00:00", 1),
                           ("2026-11-29T22:00:00+00:00", 1),
                           ("2026-11-30T21:00:00+00:00", 2),
                           ("2026-12-01T15:00:00+00:00", 2),
                           ("2026-12-01T21:00:00+00:00", 3)):
        assert holding_dates(bought, now, 3) == (completed, "2026-12-01")
