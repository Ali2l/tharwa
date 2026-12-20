"""SPUS holdings parsing, bounded caching, and weight-ranked stock universe."""

import os
import time
from itertools import islice, product
from unittest.mock import Mock

import pytest
import requests

from mrmrktkt.data import halal_list, universes

_HEADER = (
    "Date,Account,StockTicker,CUSIP,SecurityName,Shares,Price,MarketValue,"
    "Weightings,NetAssets,SharesOutstanding,CreationUnits\n"
)
# Rows copied from research/data/etf/spus_holdings.csv; BRK.B and the money
# market row exercise share-class normalization and a plausible fund ticker.
_SAMPLE = _HEADER + """11/20/2026,SPUS,MSFT,594918104,Microsoft Corp,670729,498.3,334224260.7,10.40%,3213885625.0,59375000,2375.0
11/20/2026,SPUS,NVDA,67066G104,NVIDIA Corp,2186025,145.98,319115929.5,9.93%,3213885625.0,59375000,2375.0
11/20/2026,SPUS,AAPL,037833100,Apple Inc,1318329,349.21,460373670.09,14.32%,3213885625.0,59375000,2375.0
11/20/2026,SPUS,Cash&Other,Cash&Other,Cash & Other,9279580,1.0,9279580.4,0.29%,3213885625.0,59375000,2375.0
11/20/2026,SPUS,003654100CVR,003654100CVR,ABIOMED INC,405,0.0,0.0,0.00%,3213885625.0,59375000,2375.0
11/20/2026,SPUS,2602335D,BBG01Y2F01K3,TPG Inc,14708,0.0,0.0,0.00%,3213885625.0,59375000,2375.0
11/20/2026,SPUS,BRK.B,084670702,Berkshire Hathaway Inc,1,100,100,1.00%,100,1,1
11/20/2026,SPUS,SPAXX,31617H102,Fidelity Government Money Market,1,1,1,0.01%,100,1,1
11/20/2026,SPUS,FGVXX,31846V567,First American Government Obligations Fund,1,1,1,0.01%,100,1,1
"""


def _holdings_csv(count=100, weight=1.0):
    tickers = ("".join(letters) for letters in islice(product("ABCDEFGHIJKLMNOPQRSTUVWXYZ", repeat=3), count))
    return _HEADER + "".join(
        f"11/20/2026,SPUS,{ticker},{index:09d},Example Inc,1,100,100,{weight}%,100,1,1\n"
        for index, ticker in enumerate(tickers)
    )


def _cached_csv(tmp_path, age_days):
    contents = _holdings_csv()
    path = tmp_path / halal_list._CACHE_FILENAME
    path.write_text(contents)
    timestamp = time.time() - age_days * 86400
    os.utime(path, (timestamp, timestamp))
    return path, contents


def test_parse_holdings_sorted_normalized_and_equities_only():
    assert halal_list._parse_holdings(_SAMPLE) == [
        ("AAPL", 14.32), ("MSFT", 10.4), ("NVDA", 9.93), ("BRK-B", 1.0),
    ]


def test_fresh_cache_avoids_network(tmp_path, monkeypatch):
    _, contents = _cached_csv(tmp_path, age_days=1)
    get = Mock(side_effect=AssertionError("Fresh cache must avoid network"))
    monkeypatch.setattr(halal_list.requests, "get", get)

    assert halal_list.fetch_halal_list(tmp_path) == halal_list._parse_holdings(contents)
    get.assert_not_called()


@pytest.mark.parametrize("age_days,usable", [(8, True), (31, False)])
def test_failed_refresh_obeys_hard_cache_age(tmp_path, monkeypatch, age_days, usable):
    path, contents = _cached_csv(tmp_path, age_days)
    original_mtime = path.stat().st_mtime
    monkeypatch.setattr(halal_list.requests, "get", Mock(side_effect=requests.Timeout))

    expected = halal_list._parse_holdings(contents) if usable else []
    assert halal_list.fetch_halal_list(tmp_path) == expected
    assert path.stat().st_mtime == original_mtime


def test_failed_fetch_without_cache_fails_closed(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(halal_list.requests, "get", Mock(side_effect=requests.ConnectionError))

    assert halal_list.fetch_halal_list(tmp_path) == []
    assert "all stock buys are blocked" in caplog.text


@pytest.mark.parametrize("count,weight", [(99, 1.0), (100, 0.5), (100, 1.1)])
def test_invalid_download_rejected_without_overwriting_cache(tmp_path, monkeypatch, count, weight):
    path, contents = _cached_csv(tmp_path, age_days=8)
    original_mtime = path.stat().st_mtime
    response = Mock(text=_holdings_csv(count, weight))
    monkeypatch.setattr(halal_list.requests, "get", Mock(return_value=response))

    assert halal_list.fetch_halal_list(tmp_path) == halal_list._parse_holdings(contents)
    assert path.read_text() == contents
    assert path.stat().st_mtime == original_mtime
    path.unlink()
    assert halal_list.fetch_halal_list(tmp_path) == []
    assert not path.exists()


def test_combined_universe_uses_weight_order_and_preferred_share_classes(monkeypatch):
    tickers = ["".join(letters) for letters in islice(product("ABCDEFGHIJKLMNOPQRSTUVWXYZ", repeat=2), 52)]
    holdings = [(ticker, float(index)) for index, ticker in enumerate(tickers)]
    holdings += [("MSFT", 100), ("NVDA", 99), ("META", 98), ("GOOG", 97), ("GOOGL", 96)]
    monkeypatch.setattr(universes, "fetch_halal_list", lambda *_: holdings)

    tier1, tier2 = universes.get_combined_universe()

    expected = ["MSFT", "NVDA", "META", "GOOGL", *reversed(tickers)]
    assert tier1 == expected[:50]
    assert tier2 == expected[50:]
