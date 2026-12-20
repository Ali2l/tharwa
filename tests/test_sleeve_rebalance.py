"""Offline share-sizing and cash examples for sleeve rebalances."""

import math

import pytest

from mrmrktkt.core.config import HoldSleeveConfig
from mrmrktkt.sleeves.rebalance import plan_rebalance


def test_all_cash_buys_25_targets_with_one_percent_buffer():
    targets = [f"S{index:02d}" for index in range(25)]
    prices = dict.fromkeys(targets, 10.0)
    original = (list(targets), dict(prices))
    orders = plan_rebalance({}, targets, prices, 100_000, HoldSleeveConfig())
    assert len(orders) == 25
    assert all(order.side == "buy" and order.reason == "new" for order in orders)
    assert all(isinstance(order.quantity, float) and order.quantity.is_integer()
               and order.quantity > 0 for order in orders)
    assert math.fsum(order.quantity * order.est_price for order in orders) <= 99_000
    assert (targets, prices) == original


def test_all_cash_fractional_targets_use_nearly_all_budget():
    targets = [f"S{index:02d}" for index in range(25)]
    prices = dict.fromkeys(targets, 1350.0)
    cash = 65_000
    orders = plan_rebalance({}, targets, prices, cash, HoldSleeveConfig(), fractionable=targets)
    assert len(orders) == 25
    assert all(order.side == "buy" and not order.quantity.is_integer() for order in orders)
    cost = math.fsum(order.quantity * order.est_price for order in orders)
    assert cash * 0.985 <= cost <= cash * 0.99


def test_mixed_targets_only_buy_eligible_symbols_fractionally():
    targets = [f"S{index:02d}" for index in range(25)]
    prices = dict.fromkeys(targets, 1350.0)
    orders = plan_rebalance({}, targets, prices, 65_000, HoldSleeveConfig(),
                            fractionable=targets[1:])
    assert orders[0].symbol == targets[0] and orders[0].quantity == 1.0
    assert all(not order.quantity.is_integer() for order in orders[1:])


@pytest.mark.parametrize("fractionable", [(), ("OLD",)])
def test_dropped_fractional_holding_sells_exact_held_quantity(fractionable):
    held = 1.912345
    orders = plan_rebalance({"OLD": held}, [], {"OLD": 1350}, 0,
                            HoldSleeveConfig(), fractionable=fractionable)
    assert len(orders) == 1
    assert orders[0].side == "sell" and orders[0].quantity == held


def test_drift_trims_1_6_leaves_1_2_and_tops_up_0_4():
    positions = {"HIGH": 16, "MIDDLE": 12, "LOW": 4}
    original = dict(positions)
    orders = plan_rebalance(
        positions, list(positions), dict.fromkeys(positions, 100), 800,
        HoldSleeveConfig(holdings=4), cash_buffer_pct=0,
    )
    assert [(order.symbol, order.side, order.quantity, order.reason) for order in orders] == [
        ("HIGH", "sell", 6, "trim"), ("LOW", "buy", 6, "top_up"),
    ]
    assert positions == original


def test_dropped_sale_funds_new_buy_and_sells_come_first():
    for off_list, reason in (((), "exit_dropped"), ({"OLD"}, "exit_off_list")):
        orders = plan_rebalance(
            {"OLD": 10}, ["NEW"], {"OLD": 100, "NEW": 100}, 0,
            HoldSleeveConfig(holdings=1), off_list=off_list,
        )
        assert [(order.symbol, order.side, order.quantity, order.reason) for order in orders] == [
            ("OLD", "sell", 10, reason), ("NEW", "buy", 9, "new"),
        ]
        assert orders[0].quantity <= 10
        cash = 0
        for order in orders:
            cash += order.quantity * order.est_price * (1 if order.side == "sell" else -1)
            assert cash >= 0


def test_cash_shortage_scales_every_buy_and_never_spends_negative_cash():
    orders = plan_rebalance(
        {"KEPT": 140}, ["KEPT", "A", "B"], {"KEPT": 10, "A": 10, "B": 20},
        1600, HoldSleeveConfig(holdings=3),
    )
    # Unscaled buys are 99 A and 49 B; both use the same cash/cost factor.
    factor = 1600 / (99 * 10 + 49 * 20)
    assert [(order.symbol, order.quantity) for order in orders] == [
        ("A", math.floor(99 * factor)), ("B", math.floor(49 * factor)),
    ]
    cash = 1600
    for order in orders:
        cash -= order.quantity * order.est_price
        assert cash >= 0


def test_missing_or_invalid_prices_raise_and_unaffordable_share_is_omitted():
    cfg = HoldSleeveConfig(holdings=1)
    for missing_symbol in ("HELD", "NEW"):
        for invalid in (None, math.nan, math.inf, -math.inf, 0, -1):
            prices = {"HELD": 10, "NEW": 10}
            if invalid is None:
                del prices[missing_symbol]
            else:
                prices[missing_symbol] = invalid
            with pytest.raises(ValueError, match=missing_symbol):
                plan_rebalance({"HELD": 1}, ["NEW"], prices, 100, cfg)
    assert plan_rebalance({}, ["EXPENSIVE"], {"EXPENSIVE": 1000}, 100, cfg) == []
