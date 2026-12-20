"""Broker protocol and execution data types.

Defines the pluggable Broker interface and all data types used across
the execution layer: orders, account info, results, and statuses.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from mrmrktkt.data.base import Quote
from mrmrktkt.data.errors import BrokerUnavailableError as BrokerUnavailableError  # noqa: PLC0414 -- public compatibility re-export
from mrmrktkt.strategy.signals import Action, Instrument


class OrderType(StrEnum):
    """Order type for execution."""

    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class OrderStatus(StrEnum):
    """Order lifecycle status."""

    PENDING = "pending"
    SUBMITTED = "submitted"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


@dataclass
class AccountInfo:
    """Broker account summary."""

    account_id: str
    buying_power: float
    net_liquidation: float
    cash_balance: float
    unrealized_pnl: float = 0.0
    realized_pnl: float = 0.0
    last_equity: float | None = None


@dataclass
class Order:
    """An order to be placed with a broker."""

    symbol: str
    action: Action
    instrument: Instrument
    order_type: OrderType
    quantity: float
    limit_price: float | None = None
    stop_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    created_at: datetime = field(
        default_factory=lambda: datetime.now(UTC)
    )
    client_order_id: str | None = None


@dataclass
class OrderResult:
    """Result of a placed order."""

    order_id: str
    status: OrderStatus
    filled_quantity: float = 0
    filled_price: float = 0.0
    message: str = ""
    timestamp: datetime = field(
        default_factory=lambda: datetime.now(UTC)
    )


@dataclass
class BrokerOrder(OrderResult):
    """Broker order snapshot, including ownership and cumulative fills."""

    client_order_id: str | None = None
    symbol: str = ""
    side: str = ""
    quantity: float = 0
    notional: float | None = None


@dataclass
class PositionInfo:
    """A position held in the broker account."""

    symbol: str
    instrument: Instrument
    quantity: float
    avg_cost: float
    market_value: float
    unrealized_pnl: float


@runtime_checkable
class Broker(Protocol):
    """Pluggable broker interface.

    Implement this protocol for IBKR, Alpaca, Tradier, etc.
    The paper trading engine also implements this protocol.
    """

    @property
    def connected(self) -> bool: ...

    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    async def get_account(self) -> AccountInfo: ...
    async def get_positions(self) -> list[PositionInfo]: ...
    async def place_order(self, order: Order) -> OrderResult: ...
    async def cancel_order(self, order_id: str) -> None: ...
    async def modify_order(self, order_id: str, changes: dict) -> OrderResult: ...
    async def stream_prices(self, symbols: list[str]) -> AsyncIterator[Quote]: ...
