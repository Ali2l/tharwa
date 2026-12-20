"""Tests for SPUS stock universe and legacy Alpaca providers."""
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import pandas as pd

from mrmrktkt.data.universes import (
    _deduplicate,
    _fetch_alpaca_universe,
    _fetch_nasdaq100,
    _filter_by_exchange,
    _load_alpaca_cache,
    _parse_nasdaq100,
    _parse_sp400,
    _parse_sp500,
    _save_alpaca_cache,
    fetch_alpaca_universe,
    get_combined_universe,
    fetch_stock_universe,
)
from mrmrktkt.data.stock_list import StockListProvider

try:
    from mrmrktkt.data.universes import get_extended_universe as _get_extended_universe
    _HAS_EXTENDED = True
except ImportError:
    _get_extended_universe = None  # type: ignore[assignment]
    _HAS_EXTENDED = False

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_FAKE_ASSETS = [
    {"symbol": "AAPL", "exchange": "NASDAQ", "name": "Apple", "tradable": True, "shortable": True, "fractionable": True},
    {"symbol": "JPM",  "exchange": "NYSE",   "name": "JPMorgan", "tradable": True, "shortable": True, "fractionable": False},
    {"symbol": "PENNY","exchange": "OTC",    "name": "Penny Stock", "tradable": True, "shortable": False, "fractionable": False},
    {"symbol": "SPY",  "exchange": "ARCA",   "name": "SPDR S&P 500", "tradable": True, "shortable": True, "fractionable": True},
    {"symbol": "TEST", "exchange": "AMEX",   "name": "Test Corp", "tradable": True, "shortable": False, "fractionable": False},
    {"symbol": "BAT",  "exchange": "BATS",   "name": "Bats Stock", "tradable": True, "shortable": False, "fractionable": False},
]


# ---------------------------------------------------------------------------
# Test 1: _filter_by_exchange with default exchanges (None → NASDAQ only)
# ---------------------------------------------------------------------------

def test_filter_by_exchange_defaults():
    result = _filter_by_exchange(_FAKE_ASSETS, None)
    # Only NASDAQ should pass by default
    assert "AAPL" in result
    assert "JPM" not in result   # NYSE
    assert "SPY" not in result   # ARCA
    assert "TEST" not in result  # AMEX
    assert "PENNY" not in result # OTC
    assert "BAT" not in result   # BATS
    assert result == ["AAPL"]


# ---------------------------------------------------------------------------
# Test 2: _filter_by_exchange with custom exchanges
# ---------------------------------------------------------------------------

def test_filter_by_exchange_custom():
    result = _filter_by_exchange(_FAKE_ASSETS, ["NASDAQ"])
    assert result == ["AAPL"]


# ---------------------------------------------------------------------------
# Test 3: _filter_by_exchange with all exchanges
# ---------------------------------------------------------------------------

def test_filter_by_exchange_all():
    all_exchanges = ["NASDAQ", "NYSE", "AMEX", "ARCA", "OTC", "BATS"]
    result = _filter_by_exchange(_FAKE_ASSETS, all_exchanges)
    assert len(result) == 6
    assert sorted(result) == sorted(["AAPL", "JPM", "PENNY", "SPY", "TEST", "BAT"])


# ---------------------------------------------------------------------------
# Test 4: get_combined_universe with no args — backward compat
# ---------------------------------------------------------------------------

def test_get_combined_universe_no_args_backward_compat():
    holdings = [("MSFT", 10.4), ("NVDA", 9.93), ("GOOGL", 4.49)]
    with patch("mrmrktkt.data.universes.fetch_halal_list", return_value=holdings):
        result = get_combined_universe()

    assert isinstance(result, tuple)
    assert len(result) == 2
    tier1, tier2 = result
    assert isinstance(tier1, list)
    assert isinstance(tier2, list)
    assert len(tier1) > 0
    assert all(isinstance(s, str) for s in tier1)
    assert all(isinstance(s, str) for s in tier2)


# ---------------------------------------------------------------------------
# Test 5: get_combined_universe with Alpaca keys
# ---------------------------------------------------------------------------

def test_get_combined_universe_with_alpaca_keys():
    holdings = [("MSFT", 10.4), ("NVDA", 9.93), ("GOOGL", 4.49)]
    with (
        patch("mrmrktkt.data.universes.fetch_halal_list", return_value=holdings),
        patch("mrmrktkt.data.universes.fetch_alpaca_universe", side_effect=AssertionError("Unexpected Alpaca call")),
    ):
        result = get_combined_universe(
            alpaca_api_key="test_key",
            alpaca_api_secret="test_secret",
        )

    assert isinstance(result, tuple)
    assert len(result) == 2
    tier1, tier2 = result
    assert isinstance(tier1, list)
    assert isinstance(tier2, list)
    assert all(isinstance(s, str) for s in tier1)
    assert all(isinstance(s, str) for s in tier2)


# ---------------------------------------------------------------------------
# Test 6: get_combined_universe fails closed when certified holdings are empty
# ---------------------------------------------------------------------------

def test_get_combined_universe_missing_holdings_fails_closed():
    with (
        patch("mrmrktkt.data.universes.fetch_halal_list", return_value=[]),
        patch("mrmrktkt.data.universes.fetch_universe", side_effect=AssertionError("Unexpected Wikipedia fallback")),
        patch("mrmrktkt.data.universes.fetch_alpaca_universe", side_effect=AssertionError("Unexpected Alpaca call")),
    ):
        result = get_combined_universe(
            alpaca_api_key="test_key",
            alpaca_api_secret="test_secret",
        )

    assert result == ([], [])


# ---------------------------------------------------------------------------
# Test 7: fetch_alpaca_universe returns empty list when alpaca-py not installed
# ---------------------------------------------------------------------------

def test_fetch_alpaca_universe_no_sdk():
    # Patch _load_alpaca_cache to return None (no cache) so it tries live fetch
    with (
        patch("mrmrktkt.data.universes._load_alpaca_cache", return_value=None),
        patch("mrmrktkt.data.universes._fetch_alpaca_universe", side_effect=ImportError("alpaca-py not installed")),
    ):
        result = fetch_alpaca_universe("key", "secret")

    assert isinstance(result, list)
    assert result == []


# ---------------------------------------------------------------------------
# Test 8: get_extended_universe returns symbol list, OTC excluded by default
# ---------------------------------------------------------------------------

def test_get_extended_universe_returns_symbols():
    if not _HAS_EXTENDED:
        pytest.skip("get_extended_universe not yet implemented")

    alpaca_assets = [
        {"symbol": "AAPL",  "exchange": "NASDAQ", "name": "Apple", "tradable": True, "shortable": True, "fractionable": True},
        {"symbol": "MSFT",  "exchange": "NASDAQ", "name": "Microsoft", "tradable": True, "shortable": True, "fractionable": True},
        {"symbol": "PENNY", "exchange": "OTC",    "name": "Penny Stock", "tradable": True, "shortable": False, "fractionable": False},
        {"symbol": "SPY",   "exchange": "ARCA",   "name": "SPDR S&P 500", "tradable": True, "shortable": True, "fractionable": True},
    ]

    with patch("mrmrktkt.data.universes.fetch_alpaca_universe", return_value=alpaca_assets):
        result = _get_extended_universe(alpaca_api_key="test", alpaca_api_secret="test")

    assert isinstance(result, list)
    assert all(isinstance(s, str) for s in result)
    # Only NASDAQ passes by default
    assert "PENNY" not in result  # OTC
    assert "SPY" not in result    # ARCA
    assert "AAPL" in result       # NASDAQ
    assert "MSFT" in result       # NASDAQ


# ---------------------------------------------------------------------------
# Test 9: Alpaca cache save and load round-trip
# ---------------------------------------------------------------------------

def test_alpaca_cache_save_and_load(tmp_path):
    fake_cache_file = tmp_path / ".alpaca_universe_cache.json"
    fake_assets = [
        {"symbol": "AAPL", "exchange": "NASDAQ", "name": "Apple", "tradable": True, "shortable": True, "fractionable": True},
        {"symbol": "TSLA", "exchange": "NASDAQ", "name": "Tesla", "tradable": True, "shortable": True, "fractionable": True},
    ]

    with patch("mrmrktkt.data.universes._alpaca_cache_file", return_value=fake_cache_file):
        _save_alpaca_cache(fake_assets)
        loaded = _load_alpaca_cache()

    assert loaded is not None
    assert len(loaded) == 2
    symbols = [a["symbol"] for a in loaded]
    assert "AAPL" in symbols
    assert "TSLA" in symbols


# ---------------------------------------------------------------------------
# Test 10: Alpaca cache returns None when expired (> 24 hours old)
# ---------------------------------------------------------------------------

def test_alpaca_cache_expired(tmp_path):
    fake_cache_file = tmp_path / ".alpaca_universe_cache.json"
    fake_assets = [
        {"symbol": "AAPL", "exchange": "NASDAQ", "name": "Apple", "tradable": True, "shortable": True, "fractionable": True},
    ]

    # Write cache with a timestamp 25 hours in the past
    stale_timestamp = time.time() - (25 * 3600)
    fake_cache_file.write_text(json.dumps({
        "timestamp": stale_timestamp,
        "assets": fake_assets,
    }))

    with patch("mrmrktkt.data.universes._alpaca_cache_file", return_value=fake_cache_file):
        result = _load_alpaca_cache()

    assert result is None


# ---------------------------------------------------------------------------
# Test 11: _deduplicate removes dual-class shares, keeps preferred ticker
# ---------------------------------------------------------------------------

def test_deduplicate_removes_dual_class():
    symbols = ["AAPL", "GOOG", "GOOGL", "MSFT"]
    result = _deduplicate(symbols)
    # GOOG is a duplicate of GOOGL — drop it, keep GOOGL
    assert "GOOG" not in result
    assert "GOOGL" in result
    assert "AAPL" in result
    assert "MSFT" in result
    assert len(result) == 3


def test_stock_indexes_combine_fixtures_and_keep_stale_cache(tmp_path, monkeypatch):
    now = datetime(2026, 11, 25, 17, tzinfo=UTC)
    requests = []

    def response(url, **_):
        requests.append(url)
        if "500" in url:
            column, symbols = "Symbol", ["AAPL", "BRK.B", "GOOG"]
        elif "400" in url:
            column, symbols = "Symbol", ["AAPL", "MIDD"]
        else:
            column, symbols = "Ticker", ["AAPL", "GOOGL"]
        from types import SimpleNamespace
        html = pd.DataFrame({column: symbols}).to_html()
        html = html.replace(">AAPL<", "><a href='/wiki/Apple'>AAPL</a><sup>[1]</sup><")
        return SimpleNamespace(text=html, raise_for_status=lambda: None)

    monkeypatch.setattr("mrmrktkt.data.universes.requests.get", response)
    monkeypatch.setattr("mrmrktkt.data.universes.pd.read_html", lambda *_: (_ for _ in ()).throw(ImportError()))
    expected = ["AAPL", "BRK-B", "GOOG", "GOOGL", "MIDD"]
    assert fetch_stock_universe(tmp_path, now) == expected
    assert len(requests) == 3
    assert fetch_stock_universe(tmp_path, now + timedelta(hours=23)) == expected
    assert len(requests) == 3

    def fail(*_, **__):
        requests.append("failed")
        raise RuntimeError("offline")

    monkeypatch.setattr("mrmrktkt.data.universes.requests.get", fail)
    status = {}
    assert fetch_stock_universe(tmp_path, now + timedelta(days=2), status=status) == expected
    assert status == {"sp500": "stale", "nasdaq100": "stale", "sp400": "stale"}
    assert fetch_stock_universe(tmp_path, now + timedelta(days=2, hours=1)) == expected
    assert requests.count("failed") == 6
    assert fetch_stock_universe(tmp_path, now + timedelta(days=30)) == expected
    assert fetch_stock_universe(tmp_path, now + timedelta(days=30, seconds=1)) == []
    assert fetch_stock_universe(tmp_path / "empty", now) == []
    path = tmp_path / "stock_universe.json"
    path.write_text("not json")
    assert fetch_stock_universe(tmp_path, now) == []
    path.write_text(json.dumps({"fetched_at": now.timestamp(),
                                "attempted_at": now.timestamp(), "symbols": expected}))
    assert fetch_stock_universe(tmp_path, now) == []


def test_stock_index_real_html_fixtures_without_optional_parsers(monkeypatch):
    monkeypatch.setattr("mrmrktkt.data.universes.pd.read_html", lambda *_: (_ for _ in ()).throw(ImportError()))
    fixtures = Path(__file__).parent / "fixtures"
    for name, parse, expected in (
        ("sp500", _parse_sp500, ["ABBV", "ABT", "AOS", "MMM"]),
        ("nasdaq100", _parse_nasdaq100, ["ABNB", "ADBE", "ALNY", "AMD"]),
        ("sp400", _parse_sp400, ["AA", "AAL", "AAON", "ACI"]),
    ):
        html = (fixtures / f"{name}_constituents.html").read_text(encoding="utf-8")
        assert len(html.encode("utf-8")) < 30_000
        assert parse(html) == sorted(expected)
        nested = "<table><tbody><tr><td>" + html.replace(">Ticker<", ">ticker<").replace(">Symbol<", ">symbol<")
        assert parse(nested + "</td></tr></tbody></table>") == sorted(expected)

    listed = (fixtures / "nasdaq100_constituents.html").read_text(encoding="utf-8")
    no_table = (fixtures / "nasdaq100_no_constituents.html").read_text(encoding="utf-8")
    assert _parse_nasdaq100(no_table) == []
    urls, pages = [], [listed]

    def response(url, **_):
        urls.append(url)
        return SimpleNamespace(text=pages.pop(0), raise_for_status=lambda: None)

    monkeypatch.setattr("mrmrktkt.data.universes.requests.get", response)
    expected = ["ABNB", "ADBE", "ALNY", "AMD"]
    assert _fetch_nasdaq100() == expected
    assert urls == ["https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies"]
    urls.clear()
    pages.extend([no_table, listed.replace(">Ticker<", ">tIcKeR<")])
    assert _fetch_nasdaq100() == expected
    assert urls == ["https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies",
                    "https://en.wikipedia.org/wiki/Nasdaq-100"]


def test_stock_indexes_fallback_independently_and_retry_failed_refresh_after_hour(tmp_path, monkeypatch):
    now = datetime(2026, 11, 25, 17, tzinfo=UTC)
    calls = {key: 0 for key in ("sp500", "nasdaq100", "sp400")}
    members = {"sp500": ["AAPL"], "nasdaq100": [], "sp400": ["MIDD"]}

    def fetch(key):
        calls[key] += 1
        return members[key]

    for key in calls:
        monkeypatch.setattr(f"mrmrktkt.data.universes._fetch_{key}", lambda key=key: fetch(key))
    status = {}
    assert fetch_stock_universe(tmp_path, now, status=status) == ["AAPL", "MIDD"]
    assert status == {"sp500": "fresh", "nasdaq100": "missing", "sp400": "fresh"}
    assert fetch_stock_universe(tmp_path, now + timedelta(minutes=59), status=status) == ["AAPL", "MIDD"]
    assert calls == {"sp500": 1, "nasdaq100": 1, "sp400": 1}
    members["nasdaq100"] = ["GOOGL"]
    assert fetch_stock_universe(tmp_path, now + timedelta(hours=1), status=status) == ["AAPL", "GOOGL", "MIDD"]
    assert calls == {"sp500": 1, "nasdaq100": 2, "sp400": 1}
    assert status == {"sp500": "fresh", "nasdaq100": "fresh", "sp400": "fresh"}
    assert fetch_stock_universe(tmp_path, now + timedelta(hours=23)) == ["AAPL", "GOOGL", "MIDD"]
    assert calls == {"sp500": 1, "nasdaq100": 2, "sp400": 1}
    assert fetch_stock_universe(tmp_path, now + timedelta(hours=24)) == ["AAPL", "GOOGL", "MIDD"]
    assert calls == {"sp500": 2, "nasdaq100": 2, "sp400": 2}
    members["sp500"] = []
    assert fetch_stock_universe(tmp_path / "missing-sp500", now, status=status) == []
    assert status == {"sp500": "missing", "nasdaq100": "fresh", "sp400": "fresh"}


async def test_stock_list_filters_dollar_volume_and_broker_eligibility_once_per_run(tmp_path, monkeypatch):
    now = datetime(2026, 11, 25, 17, tzinfo=UTC)
    symbols = ["FLOOR", "LOW", "LARGE", "INACTIVE", "BLOCKED", "SHORT", "GAP"]
    dates = pd.bdate_range(end="2026-11-24", periods=20)
    closes = pd.DataFrame(100.0, index=dates, columns=[*symbols, "SPY"])
    volumes = pd.DataFrame(200_000.0, index=dates, columns=closes.columns)
    volumes["LOW"], volumes["LARGE"] = 199_999, 400_000
    closes.loc[dates[0], "SHORT"] = float("nan")
    closes.loc[dates[-1], "GAP"] = float("nan")
    calls = []

    class Bars:
        async def daily_bars(self, requested, lookback_days, *, now):
            calls.append(requested)
            return closes.reindex(columns=requested), volumes.reindex(columns=requested)

    monkeypatch.setattr("mrmrktkt.data.stock_list.fetch_stock_universe", lambda *_, **__: symbols)
    assets = [{"symbol": symbol, "status": "inactive" if symbol == "INACTIVE" else "active",
               "tradable": symbol != "BLOCKED"} for symbol in symbols]
    provider = StockListProvider(Bars(), tmp_path, lambda: assets, 20_000_000)
    ranked, actual, _ = await provider.prepare(now, ["SPY"])
    assert ranked == [("LARGE", 40_000_000), ("FLOOR", 20_000_000)]
    assert actual["SPY"].tolist() == [100] * 20
    assert "INACTIVE" not in calls[0] and "BLOCKED" not in calls[0]
    await provider.prepare(now, ["SPY"])
    assert len(calls) == 1
    monkeypatch.setattr("mrmrktkt.data.stock_list.fetch_stock_universe", lambda *_, **__: [])
    ranked, actual, _ = await provider.prepare(now + timedelta(minutes=1), ["SPY"])
    assert ranked == [] and list(actual.columns) == ["SPY"]
    assert "S&P 500" in provider.unavailable_reason


def test_raw_alpaca_universe_keeps_new_exchange_and_checks_payload(monkeypatch):
    assets = [
        {"symbol": "NEW", "status": "active", "tradable": True, "exchange": "TXSE",
         "name": "New listing", "fractionable": True, "shortable": False},
        {"symbol": "OLD", "status": "inactive", "tradable": True},
        {"symbol": "BLOCKED", "status": "active", "tradable": False},
    ]

    class Client:
        def __init__(self, key, secret, *, paper, raw_data):
            assert (key, secret, paper, raw_data) == ("key", "secret", True, True)

        def get_all_assets(self, request):
            assert request.status.value == "active" and request.asset_class.value == "us_equity"
            return assets

    monkeypatch.setattr("alpaca.trading.client.TradingClient", Client)
    assert _fetch_alpaca_universe("key", "secret") == [assets[0]]
    for malformed in ({"message": "unavailable"}, [None], [{"symbol": "NEW", "tradable": "true"}]):
        assets = malformed
        with pytest.raises((TypeError, ValueError), match="Invalid broker asset"):
            _fetch_alpaca_universe("key", "secret")


class _StockListBars:
    async def daily_bars(self, requested, lookback_days, *, now):
        dates = pd.bdate_range(end=now.date(), periods=20)
        return (pd.DataFrame(100.0, index=dates, columns=requested),
                pd.DataFrame(300_000.0, index=dates, columns=requested))


@pytest.mark.parametrize("failure", ["fetch", "parse", "empty"])
@pytest.mark.parametrize("age_days", [2, 7])
async def test_stock_list_restarts_with_last_successful_broker_eligibility(tmp_path, monkeypatch, failure, age_days):
    now = datetime(2026, 11, 25, 17, tzinfo=UTC)
    monkeypatch.setattr("mrmrktkt.data.stock_list.fetch_stock_universe", lambda *_, **__: ["AAA"])
    assets = [{"symbol": symbol, "status": "active", "tradable": tradable}
              for symbol, tradable in (("AAA", True), ("BLOCKED", False), ("SPECIAL/WS", True))]
    provider = StockListProvider(_StockListBars(), tmp_path, lambda: assets, 20_000_000)
    assert (await provider.prepare(now))[0] == [("AAA", 30_000_000)]
    assert provider.asset_status == "fresh" and provider.unavailable_reason is None
    path = tmp_path / "broker_asset_eligibility.json"
    saved = path.read_bytes()
    assert json.loads(saved) == {"version": 1, "fetched_at": now.timestamp(), "symbols": ["AAA"]}

    calls = []

    def failing_assets():
        calls.append(True)
        if failure == "fetch":
            raise RuntimeError("private broker failure")
        return [{"symbol": "AAA", "tradable": True}] if failure == "parse" else []

    restarted = StockListProvider(_StockListBars(), tmp_path, failing_assets, 20_000_000)
    later = now + timedelta(days=age_days)
    assert (await restarted.prepare(later, ["SPY"]))[0] == [("AAA", 30_000_000)]
    assert restarted.asset_status == "cached" and restarted.unavailable_reason is None
    assert "cached eligibility" in restarted.broker_asset_note
    assert path.read_bytes() == saved
    await restarted.prepare(later, ["SPY"])
    assert len(calls) == 1
    await restarted.prepare(later + timedelta(seconds=1), ["SPY"])
    assert len(calls) == 2 and path.read_bytes() == saved
    if age_days == 7:
        assert restarted.asset_status == "unavailable"


@pytest.mark.parametrize("cache", ["missing", "stale", "future", "nonfinite", "negative", "malformed"])
async def test_stock_list_broker_failure_without_usable_cache_is_unavailable(tmp_path, monkeypatch, cache, caplog):
    now = datetime(2026, 11, 25, 17, tzinfo=UTC)
    path = tmp_path / "broker_asset_eligibility.json"
    stamps = {"stale": now.timestamp() - 7 * 86400 - 1, "future": now.timestamp() + 1,
              "nonfinite": float("nan"), "negative": -1, "malformed": now.timestamp()}
    if cache != "missing":
        path.write_text(json.dumps({"version": 1, "fetched_at": stamps[cache],
                                    "symbols": [None] if cache == "malformed" else ["AAA"]}))
    saved = path.read_bytes() if path.exists() else None
    monkeypatch.setattr("mrmrktkt.data.stock_list.fetch_stock_universe", lambda *_, **__: ["AAA"])

    def fail():
        raise RuntimeError("private broker failure")

    provider = StockListProvider(_StockListBars(), tmp_path, fail, 20_000_000)
    ranked, closes, volumes = await provider.prepare(now, ["HELD", "SPY"])
    assert ranked == [] and list(closes.columns) == list(volumes.columns) == ["HELD", "SPY"]
    assert provider.asset_status == "unavailable"
    assert "broker asset list" in provider.unavailable_reason
    assert "private" not in provider.unavailable_reason
    assert provider.unavailable_reason in caplog.text
    assert (path.read_bytes() if path.exists() else None) == saved


async def test_stock_list_zero_passing_stocks_is_unavailable(tmp_path, monkeypatch, caplog):
    now = datetime(2026, 11, 25, 17, tzinfo=UTC)
    monkeypatch.setattr("mrmrktkt.data.stock_list.fetch_stock_universe", lambda *_, **__: ["AAA"])
    provider = StockListProvider(_StockListBars(), tmp_path, lambda: [
        {"symbol": "AAA", "status": "active", "tradable": True},
    ], 40_000_000)
    ranked, closes, _ = await provider.prepare(now, ["HELD", "SPY"])
    assert ranked == [] and "HELD" in closes
    assert provider.asset_status == "fresh"
    assert "no index stocks passed" in provider.unavailable_reason
    assert provider.unavailable_reason in caplog.text
