"""Targeted arithmetic and missing-observation behavior for stock fill costs."""
import pytest

from mrmrktkt.sleeves.costs import quote_usability, trade_cost


@pytest.mark.parametrize(("bid", "ask", "age", "reason"), [
    (162.14, 162.42, 0, None), (213.67, 213.79, 0, None),
    (140.45, 140.50, 0, None), (144.92, 162.75, 0, "wide_quote"),
    (99.5, 100.5, 60, None), (99.499, 100.501, 0, "wide_quote"),
    (99.5, 100.5, 61, "stale_quote"), (99.5, 100.5, None, "stale_quote"),
    (99.5, 100.5, float("inf"), "stale_quote"), (99.5, 100.5, 10**309, "stale_quote"),
    (101, 99, 0, "invalid_quote"), (0, 100, 0, "invalid_quote"),
    (float("nan"), float("inf"), 0, "invalid_quote"), ("99", 100, 0, "invalid_quote"),
    (None, None, None, "no_quote"), (99, None, 0, "invalid_quote"),
])
def test_quote_usability(bid, ask, age, reason):
    result = quote_usability(bid, ask, age)
    assert result["usable"] is (reason is None)
    assert result["reason"] == reason
    if reason in (None, "wide_quote"):
        assert result["spread_bps"] == (ask - bid) / (bid / 2 + ask / 2) * 10_000


@pytest.mark.parametrize(("side", "price", "bps", "dollars", "beyond"), [
    ("buy", 100.5, 50, 1, 0), ("sell", 99.5, 50, 1, 0),
    ("buy", 102, 200, 4, 150), ("sell", 98, 200, 4, 150),
    ("buy", 99.5, -50, -1, 0), ("sell", 100.5, -50, -1, 0),
])
def test_trade_cost(side, price, bps, dollars, beyond):
    assert trade_cost(side, price, 2, {
        "bid": 99.5, "ask": 100.5, "mid": 100, "usable": True, "age_seconds": 0,
    }) == {
        "spread_bps": 100, "cost_vs_mid_bps": bps, "cost_vs_mid_usd": dollars,
        "beyond_quote_bps": beyond, "expected_real_cost_bps": 50,
    }


@pytest.mark.parametrize(("price", "quantity", "ref"), [
    (100, 2, None), (100, 2, {"usable": False}),
    (None, 2, {"bid": 99.5, "ask": 100.5, "mid": 100, "usable": True, "age_seconds": 0}),
    (100, 0, {"bid": 99.5, "ask": 100.5, "mid": 100, "usable": True, "age_seconds": 0}),
    (float("nan"), 2, {"bid": 99.5, "ask": 100.5, "mid": 100, "usable": True, "age_seconds": 0}),
    (100, 2, {"bid": 101, "ask": 99, "mid": 100, "usable": True, "age_seconds": 0}),
    (153.4, 2, {"bid": 144.92, "ask": 162.75, "mid": 153.835, "usable": True, "age_seconds": 0}),
])
def test_missing_or_invalid_cost_observation_is_not_zero(price, quantity, ref):
    assert all(value is None for value in trade_cost("buy", price, quantity, ref).values())
