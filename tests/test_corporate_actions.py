import pytest

from mrmrktkt.strategy.corporate_actions import (
    adjust_stop_loss_for_dividend,
    adjust_position_for_split,
    detect_assignment,
    SplitAdjustment,
    AssignmentType,
    AssignmentDetection,
)
from mrmrktkt.strategy.signals import Instrument


def test_ex_dividend_sl_adjustment():
    """SL adjusted down by dividend amount on ex-div day."""
    new_sl = adjust_stop_loss_for_dividend(
        current_stop_loss=191.0,
        dividend_amount=0.96,
    )
    assert new_sl == pytest.approx(190.04, abs=0.01)


def test_ex_dividend_sl_zero_dividend():
    """Zero dividend -> no adjustment."""
    new_sl = adjust_stop_loss_for_dividend(
        current_stop_loss=191.0,
        dividend_amount=0.0,
    )
    assert new_sl == 191.0


def test_stock_split_2_for_1():
    """2:1 split: quantity doubles, price halves, SL/TP halve."""
    result = adjust_position_for_split(
        quantity=100,
        avg_cost=200.0,
        stop_loss=190.0,
        take_profit=220.0,
        split_ratio=2.0,  # 2-for-1
    )
    assert result.new_quantity == 200
    assert result.new_avg_cost == pytest.approx(100.0)
    assert result.new_stop_loss == pytest.approx(95.0)
    assert result.new_take_profit == pytest.approx(110.0)


def test_stock_split_3_for_1():
    """3:1 split: quantity triples, price thirds."""
    result = adjust_position_for_split(
        quantity=100,
        avg_cost=300.0,
        stop_loss=280.0,
        take_profit=350.0,
        split_ratio=3.0,
    )
    assert result.new_quantity == 300
    assert result.new_avg_cost == pytest.approx(100.0)
    assert result.new_stop_loss == pytest.approx(280.0 / 3.0, abs=0.01)
    assert result.new_take_profit == pytest.approx(350.0 / 3.0, abs=0.01)


def test_reverse_split_1_for_10():
    """1:10 reverse split: quantity /10, price x10."""
    result = adjust_position_for_split(
        quantity=1000,
        avg_cost=2.0,
        stop_loss=1.50,
        take_profit=3.00,
        split_ratio=0.1,  # 1-for-10
    )
    assert result.new_quantity == 100
    assert result.new_avg_cost == pytest.approx(20.0)
    assert result.new_stop_loss == pytest.approx(15.0)
    assert result.new_take_profit == pytest.approx(30.0)


def test_detect_assignment_csp():
    """CSP assignment -> stock acquired."""
    detection = detect_assignment(
        instrument=Instrument.CASH_SECURED_PUT,
        option_action="sell",
        strike_price=150.0,
        quantity=1,
    )
    assert detection.assignment_type == AssignmentType.CSP_ASSIGNED
    assert detection.resulting_shares == 100
    assert detection.resulting_action == "buy"


def test_detect_assignment_covered_call():
    """Covered call assignment -> stock called away."""
    detection = detect_assignment(
        instrument=Instrument.COVERED_CALL,
        option_action="sell",
        strike_price=200.0,
        quantity=1,
    )
    assert detection.assignment_type == AssignmentType.COVERED_CALL_ASSIGNED
    assert detection.resulting_shares == 100
    assert detection.resulting_action == "sell"


def test_detect_assignment_spread():
    """Spread leg assignment -> partial, needs manual review."""
    detection = detect_assignment(
        instrument=Instrument.SPREAD,
        option_action="sell",
        strike_price=150.0,
        quantity=1,
    )
    assert detection.assignment_type == AssignmentType.SPREAD_LEG_ASSIGNED
    assert detection.requires_immediate_action is True


def test_detect_assignment_stock_no_assignment():
    """Stock instrument -> no assignment possible."""
    detection = detect_assignment(
        instrument=Instrument.STOCK,
        option_action="buy",
        strike_price=0.0,
        quantity=100,
    )
    assert detection.assignment_type == AssignmentType.NONE
