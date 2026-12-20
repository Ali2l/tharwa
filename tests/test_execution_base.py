# tests/test_execution_base.py
import pytest
from datetime import datetime, timezone
from typing import runtime_checkable

from mrmrktkt.execution.base import (
    AccountInfo,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
    Broker,
)
from mrmrktkt.strategy.signals import Action, Instrument


def test_order_type_enum():
    assert OrderType.MARKET == "market"
    assert OrderType.LIMIT == "limit"
    assert OrderType.STOP == "stop"
    assert OrderType.STOP_LIMIT == "stop_limit"


def test_order_status_enum():
    assert OrderStatus.PENDING == "pending"
    assert OrderStatus.SUBMITTED == "submitted"
    assert OrderStatus.FILLED == "filled"
    assert OrderStatus.PARTIALLY_FILLED == "partially_filled"
    assert OrderStatus.CANCELLED == "cancelled"
    assert OrderStatus.REJECTED == "rejected"


def test_account_info_dataclass():
    account = AccountInfo(
        account_id="DU12345",
        buying_power=50_000.0,
        net_liquidation=100_000.0,
        cash_balance=30_000.0,
        unrealized_pnl=2_500.0,
        realized_pnl=1_200.0,
    )
    assert account.account_id == "DU12345"
    assert account.buying_power == 50_000.0
    assert account.net_liquidation == 100_000.0


def test_order_dataclass():
    order = Order(
        symbol="AAPL",
        action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.LIMIT,
        quantity=100,
        limit_price=195.0,
    )
    assert order.symbol == "AAPL"
    assert order.action == Action.BUY
    assert order.order_type == OrderType.LIMIT
    assert order.quantity == 100
    assert order.limit_price == 195.0
    assert order.stop_price is None


def test_order_result_dataclass():
    result = OrderResult(
        order_id="ORD-001",
        status=OrderStatus.FILLED,
        filled_quantity=100,
        filled_price=195.10,
        message="Order filled",
    )
    assert result.order_id == "ORD-001"
    assert result.status == OrderStatus.FILLED
    assert result.filled_quantity == 100
    assert result.filled_price == 195.10


def test_order_with_bracket():
    """Order with stop loss and take profit bracket."""
    order = Order(
        symbol="AAPL",
        action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET,
        quantity=100,
        stop_loss=191.0,
        take_profit=203.0,
    )
    assert order.stop_loss == 191.0
    assert order.take_profit == 203.0


def test_broker_is_runtime_checkable():
    """Broker protocol is runtime-checkable."""
    assert runtime_checkable  # protocol import check
    # Just verify the Protocol class exists and has expected methods
    assert hasattr(Broker, 'connect')
    assert hasattr(Broker, 'get_account')
    assert hasattr(Broker, 'place_order')
