"""Offline Alpaca request and response checks using the installed SDK models."""
import asyncio
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from threading import Event, current_thread
from time import monotonic
from types import SimpleNamespace

import pandas as pd
import pytest
from alpaca.common.enums import Sort
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.models import BarSet, Quote
from alpaca.data.requests import StockLatestQuoteRequest
from alpaca.data.timeframe import TimeFrame
from requests import Session

from mrmrktkt.data.alpaca_bars import AlpacaDailyBars
from mrmrktkt.execution.base import BrokerUnavailableError


async def test_symbol_conversion_both_ways_with_fake_client():
    class Client:
        def get_stock_bars(self, request):
            self.bars_request = request

            def bar(day, price):
                return {"t": f"2025-03-{day:02}T04:00:00Z", "o": price,
                        "h": price, "l": price, "c": price, "v": 100, "n": 2, "vw": price}

            return BarSet({
                "BRK.B": [bar(12, 510), bar(10, 500), bar(11, 505)],
                "AAPL": [bar(11, 220), bar(12, 221)],
                "EMPTY": [],
            })

        def get_stock_latest_trade(self, request):
            self.trades_request = request
            trades = {
                "BRK.B": SimpleNamespace(price=511, timestamp=datetime.fromisoformat("2026-11-25T10:00:00-05:00")),
                "AAPL": SimpleNamespace(price=222),
                "MSFT": SimpleNamespace(price=350, timestamp=datetime(2026, 11, 25, 15)),
            }
            return {symbol: trades[symbol] for symbol in request.symbol_or_symbols}

    client = Client()
    source = AlpacaDailyBars("", "", client=client)
    before = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=20)
    closes = await source.closes(["BRK-B", "AAPL", "EMPTY"], 2)
    after = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=20)
    assert list(closes.columns) == ["BRK-B", "AAPL"]
    assert closes.index.equals(pd.DatetimeIndex(["2025-03-11", "2025-03-12"], name="date"))
    assert closes["BRK-B"].tolist() == [505, 510]
    assert closes["AAPL"].tolist() == [220, 221]
    request = client.bars_request
    assert request.symbol_or_symbols == ["BRK.B", "AAPL", "EMPTY"]
    assert request.timeframe.value == TimeFrame.Day.value == "1Day"
    assert request.adjustment == Adjustment.ALL
    assert request.feed == DataFeed.SIP
    assert request.sort == Sort.ASC
    assert request.limit is None
    assert before <= request.end <= after
    assert request.end - request.start == timedelta(days=34)
    assert await source.last_prices(["BRK-B", "AAPL"]) == {"BRK-B": 511, "AAPL": 222}
    assert client.trades_request.symbol_or_symbols == ["BRK.B", "AAPL"]
    assert client.trades_request.feed == DataFeed.IEX
    assert await source.latest_trade_snapshot(["BRK-B", "AAPL", "MSFT"]) == {
        "BRK-B": (511, datetime(2026, 11, 25, 15, tzinfo=UTC)), "AAPL": (222, None), "MSFT": (350, None),
    }
    assert client.trades_request.symbol_or_symbols == ["BRK.B", "AAPL", "MSFT"]
    assert client.trades_request.feed == DataFeed.IEX


async def test_split_factors_since_uses_last_shared_bar_on_or_before_each_date():
    requests = []

    class Client:
        def get_stock_bars(self, request):
            requests.append(request)
            raw = request.adjustment == Adjustment.RAW

            def bar(day, price):
                return {"t": f"2026-{day}T05:00:00Z", "o": price, "h": price, "l": price,
                        "c": price, "v": 100, "n": 2, "vw": price}

            return BarSet({
                "SNDK": [bar("10-30", 800 if raw else 100), bar("11-20", 110)],
                "BRK.B": [bar("10-29", 500), bar("10-30", 505)],
                "WEEK": [bar("10-29", 90 if raw else 30), bar("10-30", 80 if raw else 40),
                         bar("11-02", 42)],
                "GAP": [bar("10-29", 60 if raw else 20), bar("10-30" if raw else "10-28", 50)],
                "LATE": [bar("10-30", 10)],
            })

    source = AlpacaDailyBars("", "", client=Client())
    assert await source.split_factors_since({}) == {}
    assert not requests
    factors = await source.split_factors_since({
        "SNDK": date(2026, 10, 30), "BRK-B": date(2026, 10, 30), "WEEK": date(2026, 11, 1),
        "GAP": date(2026, 10, 30), "LATE": date(2026, 10, 29),
    })
    assert factors == {"SNDK": 8.0, "BRK-B": 1.0, "WEEK": 2.0, "GAP": 3.0}
    assert len(requests) == 2
    assert {request.adjustment for request in requests} == {Adjustment.RAW, Adjustment.SPLIT}
    for request in requests:
        assert request.symbol_or_symbols == ["SNDK", "BRK.B", "WEEK", "GAP", "LATE"]
        assert request.start == datetime(2026, 10, 19) and request.end == requests[0].end
        assert request.timeframe.value == TimeFrame.Day.value and request.feed == DataFeed.SIP
        assert request.sort == Sort.ASC and request.limit is None


async def test_latest_trades_batches_converts_symbols_and_filters_invalid_trades():
    requests = []
    timestamp = datetime.fromisoformat("2026-11-25T10:00:00-05:00")

    class Client:
        def get_stock_latest_trade(self, request):
            requests.append(request)
            trades = {symbol: SimpleNamespace(price=125, timestamp=timestamp)
                      for symbol in request.symbol_or_symbols}
            if "BRK.B" in trades:
                trades["A0"] = SimpleNamespace(price=100)
                trades["A1"].price = 0
                trades["A2"].price = -1
                trades["A3"].price = float("nan")
            return trades

    symbols = ["BRK-B", *[f"A{i}" for i in range(449)]]
    trades = await AlpacaDailyBars("", "", client=Client()).latest_trades(symbols)
    assert [len(request.symbol_or_symbols) for request in requests] == [200, 200, 50]
    assert all(request.feed == DataFeed.IEX for request in requests)
    assert requests[0].symbol_or_symbols[0] == "BRK.B"
    assert trades == {symbol: (125.0, datetime(2026, 11, 25, 15, tzinfo=UTC))
                      for symbol in symbols if symbol not in {"A0", "A1", "A2", "A3"}}
    assert trades["BRK-B"][1].tzinfo is UTC


async def test_client_error_raises_broker_unavailable():
    secret = "SENTINEL_SDK_HEADER_SECRET"

    class Client:
        @staticmethod
        def fail():
            error = RuntimeError(f"SDK failure: {secret}")
            error.status_code = 503
            raise error from RuntimeError(f"SDK cause: {secret}")

        def get_stock_bars(self, request):
            self.fail()

        def get_stock_latest_trade(self, request):
            self.fail()

        def get_stock_latest_quote(self, request):
            self.fail()

    source = AlpacaDailyBars("", "", client=Client())
    for call, safe in ((source.closes(["BRK-B"], 252), False),
                       (source.last_prices(["BRK-B"]), True),
                       (source.latest_trade_snapshot(["BRK-B"]), True),
                       (source.latest_quotes(["BRK-B"]), True)):
        with pytest.raises(BrokerUnavailableError) as error:
            await call
        if safe:
            assert error.value.__cause__ is None
            assert error.value.__suppress_context__ is True
            assert error.value.failure_type is RuntimeError
            assert error.value.status_code == 503
            assert secret not in "".join(traceback.format_exception(error.value))
        else:
            assert isinstance(error.value.__cause__, RuntimeError)


async def test_hunting_daily_bars_batches_and_shares_fields_without_partial_session():
    class Client:
        def __init__(self):
            self.requests = []

        def get_stock_bars(self, request):
            self.requests.append(request)
            return BarSet({symbol: [
                {"t": f"2026-11-{day}T05:00:00Z", "o": day, "h": day,
                 "l": day, "c": day, "v": day * 100, "n": 2, "vw": day}
                for day in (24, 25)
            ] for symbol in request.symbol_or_symbols})

    client = Client()
    source = AlpacaDailyBars("", "", client=client)
    symbols = [f"A{index}" for index in range(401)]
    closes, volumes = await source.daily_bars(symbols, 20, now=datetime(2026, 11, 25, 18, tzinfo=UTC))
    assert [len(request.symbol_or_symbols) for request in client.requests] == [200, 200, 1]
    assert all(request.adjustment == Adjustment.ALL and request.limit is None for request in client.requests)
    assert list(closes.columns) == symbols == list(volumes.columns)
    assert closes.index.tolist() == [pd.Timestamp("2026-11-24")]
    assert closes.iloc[0, 0] == 24 and volumes.iloc[0, 0] == 2400


async def test_daily_ohlcv_shares_one_request_and_keeps_closes_when_optional_prices_are_missing():
    requests = []

    class Client:
        def get_stock_bars(self, request):
            requests.append(request)
            return SimpleNamespace(data={
                "BRK.B": [
                    SimpleNamespace(timestamp=datetime(2026, 11, day, 5, tzinfo=UTC),
                                    open=day - 1, high=day + 2, low=day - 3, close=day, volume=day * 100)
                    for day in (23, 24, 25)
                ],
                "AAA": [SimpleNamespace(timestamp=datetime(2026, 11, 24, 5, tzinfo=UTC),
                                        close=50, volume=500, high=None)],
            })

    source = AlpacaDailyBars("", "", client=Client())
    frames = await source.daily_ohlcv(["BRK-B", "AAA"], 1, now=datetime(2026, 11, 25, 18, tzinfo=UTC))
    assert len(requests) == 1 and requests[0].symbol_or_symbols == ["BRK.B", "AAA"]
    for frame, expected in ((frames.closes, 24), (frames.volumes, 2400), (frames.opens, 23),
                            (frames.highs, 26), (frames.lows, 21)):
        assert frame.index.tolist() == [pd.Timestamp("2026-11-24")]
        assert frame["BRK-B"].tolist() == [expected]
    assert frames.closes["AAA"].tolist() == [50] and frames.volumes["AAA"].tolist() == [500]
    assert all(frame["AAA"].isna().all() for frame in (frames.opens, frames.highs, frames.lows))


async def test_latest_quotes_one_batch_isolates_retries_and_preserves_audit_fields():
    calls = []
    timestamp = datetime(2026, 11, 25, 15, tzinfo=UTC)

    class Client:
        _retry, _retry_wait, _retry_codes = 3, 3, [429, 504]

        def __init__(self):
            self._session = Session()

        def get_stock_latest_quote(self, request):
            calls.append((self, request))
            return {
                "BRK.B": Quote("BRK.B", {"t": timestamp, "bp": 100, "bs": 10,
                                         "ap": 102, "as": 20}),
                "CROSSED": Quote("CROSSED", {"t": timestamp, "bp": 3, "bs": 10,
                                             "ap": 2, "as": 20}),
                "BAD": SimpleNamespace(bid_price=float("nan"), ask_price="bad", timestamp=timestamp),
                "EMPTY": None,
            }

        def get_stock_latest_trade(self, request):
            raise AssertionError("Quote recording must not request a latest trade")

    client = Client()
    source = AlpacaDailyBars("", "", client=client)
    try:
        assert await source.latest_quotes([]) == {}
        assert not calls
        result = await source.latest_quotes(["BRK-B", "BRK.B", "CROSSED", "BAD", "MISSING"])
        assert len(calls) == 1
        worker, request = calls[0]
        assert isinstance(request, StockLatestQuoteRequest)
        assert request.symbol_or_symbols == ["BRK.B", "CROSSED", "BAD", "MISSING"]
        assert request.feed == DataFeed.IEX
        assert worker is not client and worker._session is not client._session
        assert (worker._retry, worker._retry_wait, worker._retry_codes) == (0, 0, ())
        assert worker._session.adapters["https://"].max_retries.total == 0
        assert (client._retry, client._retry_wait, client._retry_codes) == (3, 3, [429, 504])
        assert result == {
            "BRK-B": {"bid": 100.0, "ask": 102.0, "quote_at": timestamp, "feed": "iex"},
            "CROSSED": {"bid": 3.0, "ask": 2.0, "quote_at": timestamp, "feed": "iex"},
            "BAD": {"bid": None, "ask": None, "quote_at": timestamp, "feed": "iex"},
        }
    finally:
        client._session.close()


async def test_latest_quotes_deadline_keeps_trading_pool_free_and_skips_busy_worker():
    release, started, finished = Event(), Event(), Event()
    calls, workers = [], []

    class Client:
        def get_stock_latest_quote(self, request):
            calls.append(request)
            workers.append(current_thread())
            started.set()
            try:
                release.wait(2)
                return {}
            finally:
                finished.set()

    source = AlpacaDailyBars("", "", client=Client())
    loop = asyncio.get_running_loop()
    previous_pool = loop._default_executor
    with ThreadPoolExecutor(max_workers=1) as trading_pool:
        loop.set_default_executor(trading_pool)
        begin = monotonic()
        try:
            with pytest.raises(BrokerUnavailableError) as error:
                await source.latest_quotes(["AAA"], timeout=0.02)
            assert error.value.__cause__ is None
            assert error.value.failure_type is TimeoutError
            assert monotonic() - begin < 0.5
            assert started.is_set() and not finished.is_set()
            assert len(calls) == 1 and workers[0].daemon
            # Broker-like SDK work retains the whole default pool after timeout.
            assert await asyncio.wait_for(asyncio.to_thread(lambda: "submitted"), 0.2) == "submitted"
            assert await source.latest_quotes(["BBB"], timeout=0.02) == {}
            assert len(calls) == 1
            release.set()
            assert await asyncio.to_thread(finished.wait, 0.5)

            async def wait_for_worker_cleanup():
                while source._quote_lock.locked():
                    await asyncio.sleep(0)

            await asyncio.wait_for(wait_for_worker_cleanup(), 0.5)
            assert await source.latest_quotes(["BBB"], timeout=0.2) == {}
            assert len(calls) == 2 and all(worker.daemon for worker in workers)
        finally:
            release.set()
            if previous_pool is not None:
                loop.set_default_executor(previous_pool)
            else:
                loop._default_executor = None
