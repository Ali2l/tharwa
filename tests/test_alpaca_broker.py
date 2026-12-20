"""Tests for Alpaca broker implementation.

All tests mock the alpaca-py SDK; no real API credentials or network
access are required.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import MagicMock, call, patch

import pytest

from mrmrktkt.execution.base import (
    AccountInfo,
    Broker,
    BrokerUnavailableError,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
    PositionInfo,
)
from mrmrktkt.strategy.signals import Action, Instrument


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_trading_client_mock(mock_account: MagicMock) -> MagicMock:
    """Return a MagicMock that replaces TradingClient."""
    client_instance = MagicMock()
    client_instance.get_account.return_value = mock_account
    return client_instance


def _build_broker(client_instance: MagicMock) -> "AlpacaBroker":  # type: ignore[name-defined]
    """Create an AlpacaBroker while patching the SDK at import-time."""
    # alpaca.py imports TradingClient inside __init__, so we must patch the
    # symbol inside the alpaca.trading.client module AND the local lookup.
    with (
        patch("alpaca.trading.client.TradingClient", return_value=client_instance),
        patch("mrmrktkt.execution.alpaca._alpaca_available", return_value=True),
    ):
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415
        broker = AlpacaBroker(api_key="test-key", api_secret="test-secret", paper=True)
        # Replace the real client with our mock after construction.
        broker._client = client_instance
    return broker


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_alpaca_account() -> MagicMock:
    """Mock Alpaca TradeAccount response."""
    account = MagicMock()
    account.account_number = "PA1234567"
    account.buying_power = "250000.00"
    account.equity = "500000.00"
    account.last_equity = "495000.00"
    account.cash = "300000.00"
    account.unrealized_pl = "1500.00"
    account.realized_pl = "3200.00"
    return account


@pytest.fixture
def mock_alpaca_position() -> MagicMock:
    """Mock Alpaca Position response."""
    pos = MagicMock()
    pos.symbol = "AAPL"
    pos.qty = "10"
    pos.avg_entry_price = "175.50"
    pos.market_value = "1800.00"
    pos.unrealized_pl = "45.00"
    return pos


@pytest.fixture
def mock_alpaca_order() -> MagicMock:
    """Mock Alpaca Order response."""
    order = MagicMock()
    order.id = "b0b6dd9d-8b9b-48a7-8988-1c7ba7bce7c0"
    # status is an enum-like object with a .value attribute
    status_mock = MagicMock()
    status_mock.value = "filled"
    order.status = status_mock
    order.filled_qty = "10"
    order.filled_avg_price = "176.25"
    order.symbol = "AAPL"
    order.side = "buy"
    order.type = "market"
    order.submitted_at = datetime.now(timezone.utc)
    return order


@pytest.fixture
def sample_buy_order() -> Order:
    """Sample BUY order for testing."""
    return Order(
        symbol="AAPL",
        action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET,
        quantity=10.0,
    )


@pytest.fixture
def sample_bracket_order() -> Order:
    """Sample BUY order with SL/TP for bracket testing."""
    return Order(
        symbol="AAPL",
        action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET,
        quantity=10.0,
        stop_loss=170.00,
        take_profit=190.00,
    )


@pytest.fixture
def sample_sell_order() -> Order:
    """Sample SELL order for testing."""
    return Order(
        symbol="AAPL",
        action=Action.SELL,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET,
        quantity=10.0,
    )


@pytest.fixture(autouse=True)
async def mock_to_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make asyncio.to_thread (and wait_for) run synchronously for testing.

    The broker wraps every SDK call in ``asyncio.wait_for(asyncio.to_thread(...))``.
    Patching both ensures the mock client methods are called directly without
    spawning real threads or requiring a running event loop.
    """
    async def _direct_to_thread(func, *args, **kwargs):  # type: ignore[no-untyped-def]
        return func(*args, **kwargs)

    async def _direct_wait_for(coro, *, timeout=None):  # type: ignore[no-untyped-def]
        return await coro

    monkeypatch.setattr(asyncio, "to_thread", _direct_to_thread)
    monkeypatch.setattr(asyncio, "wait_for", _direct_wait_for)


@pytest.fixture
def broker(mock_alpaca_account: MagicMock) -> "AlpacaBroker":  # type: ignore[name-defined]
    client = _make_trading_client_mock(mock_alpaca_account)
    return _build_broker(client)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestProtocolConformance:
    """AlpacaBroker must satisfy the runtime-checkable Broker protocol."""

    def test_protocol_conformance(self, broker: object) -> None:
        assert isinstance(broker, Broker)


class TestConnect:
    """connect() / disconnect() lifecycle."""

    async def test_connect_success(self, mock_alpaca_account: MagicMock) -> None:
        client = _make_trading_client_mock(mock_alpaca_account)
        b = _build_broker(client)
        assert not b.connected

        await b.connect()

        assert b.connected
        client.get_account.assert_called()

    async def test_connect_failure(self, mock_alpaca_account: MagicMock) -> None:
        client = _make_trading_client_mock(mock_alpaca_account)
        client.get_account.side_effect = Exception("auth error")
        b = _build_broker(client)

        with pytest.raises(Exception, match="auth error"):
            await b.connect()

        assert not b.connected

    async def test_disconnect(self, broker: object) -> None:
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)
        broker._connected = True
        await broker.disconnect()
        assert not broker.connected


class TestGetAccount:
    """get_account() should map account and prior-close equity fields."""

    async def test_get_account(
        self, broker: object, mock_alpaca_account: MagicMock
    ) -> None:
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)
        broker._client.get_account.return_value = mock_alpaca_account

        info: AccountInfo = await broker.get_account()

        assert isinstance(info, AccountInfo)
        assert info.account_id == "PA1234567"
        assert info.buying_power == pytest.approx(250_000.00)
        assert info.net_liquidation == pytest.approx(500_000.00)
        assert info.cash_balance == pytest.approx(300_000.00)
        assert info.unrealized_pnl == 0.0
        assert info.realized_pnl == pytest.approx(3_200.00)
        assert info.last_equity == pytest.approx(495_000.00)


class TestGetPositions:
    """get_positions() should map position data correctly."""

    @pytest.mark.parametrize("failure", [TimeoutError("timeout"), RuntimeError("offline")])
    async def test_get_positions_failure_raises(self, broker, failure: Exception) -> None:
        broker._client.get_all_positions.side_effect = failure

        with pytest.raises(BrokerUnavailableError) as exc_info:
            await broker.get_positions()

        assert exc_info.value.__cause__ is failure

    async def test_get_positions_empty(self, broker: object) -> None:
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)
        broker._client.get_all_positions.return_value = []

        positions = await broker.get_positions()

        assert positions == []

    async def test_get_positions_multiple(self, broker: object) -> None:
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)

        pos1 = MagicMock()
        pos1.symbol = "AAPL"
        pos1.qty = "10"
        pos1.avg_entry_price = "175.50"
        pos1.market_value = "1800.00"
        pos1.unrealized_pl = "45.00"

        pos2 = MagicMock()
        pos2.symbol = "MSFT"
        pos2.qty = "5"
        pos2.avg_entry_price = "310.00"
        pos2.market_value = "1600.00"
        pos2.unrealized_pl = "50.00"

        broker._client.get_all_positions.return_value = [pos1, pos2]

        positions = await broker.get_positions()

        assert len(positions) == 2

        aapl = next(p for p in positions if p.symbol == "AAPL")
        assert isinstance(aapl, PositionInfo)
        assert aapl.quantity == pytest.approx(10.0)
        assert aapl.avg_cost == pytest.approx(175.50)
        assert aapl.market_value == pytest.approx(1800.00)
        assert aapl.unrealized_pnl == pytest.approx(45.00)

        msft = next(p for p in positions if p.symbol == "MSFT")
        assert msft.quantity == pytest.approx(5.0)
        assert msft.market_value == pytest.approx(1600.00)


class TestFractionable:
    async def test_raw_assets_accept_unknown_exchange(self) -> None:
        from alpaca.trading.enums import AssetClass, AssetStatus

        from mrmrktkt.execution.alpaca import AlpacaBroker

        client = MagicMock()
        raw_client = MagicMock()
        raw_client.get_all_assets.return_value = [
            {"symbol": "TXST", "exchange": "TXSE", "fractionable": True},
            {"symbol": "AAPL", "exchange": "NASDAQ", "fractionable": False},
        ]
        with (
            patch("alpaca.trading.client.TradingClient", side_effect=[client, raw_client]) as sdk,
            patch("mrmrktkt.execution.alpaca._alpaca_available", return_value=True),
        ):
            broker = AlpacaBroker(api_key="test-key", api_secret="test-secret", paper=True)

        assert await broker.fractionable(["TXST", "AAPL"]) == {"TXST": True, "AAPL": False}
        assert sdk.call_args_list == [
            call(api_key="test-key", secret_key="test-secret", paper=True),
            call(api_key="test-key", secret_key="test-secret", paper=True, raw_data=True),
        ]
        assert broker._client is client
        client.get_all_assets.assert_not_called()
        request = raw_client.get_all_assets.call_args.kwargs["filter"]
        assert request.status == AssetStatus.ACTIVE
        assert request.asset_class == AssetClass.US_EQUITY


class TestPlaceOrder:
    """place_order() covers market, bracket, sell, and rejection paths."""

    @pytest.mark.parametrize(
        ("quantity", "expected"),
        [(1.987654, 1.987654), (1.9876549, 1.987654), (1.000001, 1.000001)],
    )
    async def test_fractional_market_order_quantity_and_day(
        self, broker: object, mock_alpaca_order: MagicMock,
        quantity: float, expected: float,
    ) -> None:
        from alpaca.trading.enums import TimeInForce

        from mrmrktkt.execution.alpaca import AlpacaBroker

        assert isinstance(broker, AlpacaBroker)
        broker._client.submit_order.return_value = mock_alpaca_order
        order = Order(
            symbol="AAPL", action=Action.BUY, instrument=Instrument.STOCK,
            order_type=OrderType.MARKET, quantity=quantity,
        )

        result = await broker.place_order(order)

        assert result.status == OrderStatus.FILLED
        request = broker._client.submit_order.call_args.args[0]
        assert request.qty == expected
        assert request.time_in_force == TimeInForce.DAY
        assert request.notional is None
        assert request.stop_loss is None
        assert request.take_profit is None

    async def test_whole_market_order_quantity_unchanged(
        self, broker: object, sample_buy_order: Order,
        mock_alpaca_order: MagicMock,
    ) -> None:
        from alpaca.trading.enums import TimeInForce

        from mrmrktkt.execution.alpaca import AlpacaBroker

        assert isinstance(broker, AlpacaBroker)
        broker._client.submit_order.return_value = mock_alpaca_order

        result = await broker.place_order(sample_buy_order)

        assert result.status == OrderStatus.FILLED
        request = broker._client.submit_order.call_args.args[0]
        assert request.qty == sample_buy_order.quantity
        assert request.time_in_force == TimeInForce.DAY

    async def test_fractional_bracket_order_preserves_rounding(
        self, broker: object, sample_bracket_order: Order,
        mock_alpaca_order: MagicMock,
    ) -> None:
        from alpaca.trading.enums import OrderClass, TimeInForce

        from mrmrktkt.execution.alpaca import AlpacaBroker

        assert isinstance(broker, AlpacaBroker)
        broker._client.submit_order.return_value = mock_alpaca_order
        sample_bracket_order.quantity = 1.9876549

        result = await broker.place_order(sample_bracket_order)

        assert result.status == OrderStatus.FILLED
        request = broker._client.submit_order.call_args.args[0]
        assert request.qty == round(sample_bracket_order.quantity, 6) == 1.987655
        assert request.time_in_force == TimeInForce.GTC
        assert request.order_class == OrderClass.BRACKET
        assert request.stop_loss is not None
        assert request.take_profit is not None

    async def test_client_order_id_is_passed_to_every_request(
        self, broker: object, mock_alpaca_order: MagicMock,
    ) -> None:
        from alpaca.trading.enums import OrderClass, TimeInForce

        from mrmrktkt.execution.alpaca import AlpacaBroker

        assert isinstance(broker, AlpacaBroker)
        broker._client.submit_order.return_value = mock_alpaca_order
        for order_type, bracket in (
            (OrderType.MARKET, False), (OrderType.LIMIT, False),
            (OrderType.STOP, False), (OrderType.STOP_LIMIT, False),
            (OrderType.MARKET, True), (OrderType.LIMIT, True),
        ):
            order = Order(
                symbol="AAPL", action=Action.BUY, instrument=Instrument.STOCK,
                order_type=order_type, quantity=10, limit_price=180, stop_price=175,
                stop_loss=170 if bracket else None,
                take_profit=190 if bracket else None,
                client_order_id="v2-hold-run1-1-AAPL",
            )
            result = await broker.place_order(order)
            assert result.status == OrderStatus.FILLED
            request = broker._client.submit_order.call_args.args[0]
            assert request.client_order_id == order.client_order_id
            assert request.time_in_force == (TimeInForce.GTC if bracket else TimeInForce.DAY)
            if bracket:
                assert request.order_class == OrderClass.BRACKET

    async def test_place_market_order(
        self,
        broker: object,
        sample_buy_order: Order,
        mock_alpaca_order: MagicMock,
    ) -> None:
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)
        broker._client.submit_order.return_value = mock_alpaca_order

        result: OrderResult = await broker.place_order(sample_buy_order)

        assert isinstance(result, OrderResult)
        assert result.status == OrderStatus.FILLED
        assert result.filled_quantity == pytest.approx(10.0)
        assert result.filled_price == pytest.approx(176.25)
        broker._client.submit_order.assert_called_once()

    async def test_place_bracket_order(
        self,
        broker: object,
        sample_bracket_order: Order,
        mock_alpaca_order: MagicMock,
    ) -> None:
        """Bracket orders with SL/TP must pass order_class=BRACKET to MarketOrderRequest."""
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415
        from alpaca.trading.enums import OrderClass  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)
        broker._client.submit_order.return_value = mock_alpaca_order

        # MarketOrderRequest is imported inside _build_order_request, so patch
        # it at its source module (alpaca.trading.requests).
        with patch("alpaca.trading.requests.MarketOrderRequest", autospec=False) as MockMarket:
            mock_req = MagicMock()
            MockMarket.return_value = mock_req

            await broker.place_order(sample_bracket_order)

            MockMarket.assert_called_once()
            _, kwargs = MockMarket.call_args
            # The implementation passes order_class=BRACKET into MarketOrderRequest.
            assert kwargs.get("order_class") == OrderClass.BRACKET
            # stop_loss and take_profit are StopLossRequest / TakeProfitRequest objects.
            assert kwargs.get("stop_loss") is not None
            assert kwargs.get("take_profit") is not None

    async def test_place_order_rejected(
        self, broker: object, sample_buy_order: Order
    ) -> None:
        """An APIError from Alpaca must produce a REJECTED OrderResult."""
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415
        from alpaca.common.exceptions import APIError  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)
        broker._client.submit_order.side_effect = APIError(
            MagicMock(status_code=403, text="insufficient funds")
        )

        result: OrderResult = await broker.place_order(sample_buy_order)

        assert result.status == OrderStatus.REJECTED
        assert result.message != ""

    async def test_place_sell_order(
        self,
        broker: object,
        sample_sell_order: Order,
        mock_alpaca_order: MagicMock,
    ) -> None:
        """SELL action must be passed as OrderSide.SELL to MarketOrderRequest."""
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415
        from alpaca.trading.enums import OrderSide  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)
        mock_alpaca_order.status.value = "new"
        broker._client.submit_order.return_value = mock_alpaca_order

        # MarketOrderRequest is imported locally inside _build_order_request;
        # patch it at the source module.
        with patch("alpaca.trading.requests.MarketOrderRequest", autospec=False) as MockMarket:
            MockMarket.return_value = MagicMock()
            await broker.place_order(sample_sell_order)

            MockMarket.assert_called_once()
            _, kwargs = MockMarket.call_args
            assert kwargs.get("side") == OrderSide.SELL


class TestCancelOrder:
    """cancel_order() should call the SDK with the bare Alpaca UUID."""

    async def test_cancel_order(self, broker: object) -> None:
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)

        alpaca_uuid = "b0b6dd9d-8b9b-48a7-8988-1c7ba7bce7c0"
        order_id = f"ALPACA-{alpaca_uuid}"

        # Seed the internal ID map so cancel_order finds the UUID.
        broker._order_id_map[order_id] = alpaca_uuid

        await broker.cancel_order(order_id)

        broker._client.cancel_order_by_id.assert_called_once_with(alpaca_uuid)


class TestModifyOrder:
    """modify_order() should call replace_order_by_id with ReplaceOrderRequest."""

    async def test_modify_order(
        self, broker: object, mock_alpaca_order: MagicMock
    ) -> None:
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)

        alpaca_uuid = "b0b6dd9d-8b9b-48a7-8988-1c7ba7bce7c0"
        order_id = f"ALPACA-{alpaca_uuid}"
        broker._order_id_map[order_id] = alpaca_uuid

        mock_alpaca_order.status.value = "new"
        broker._client.replace_order_by_id.return_value = mock_alpaca_order

        result: OrderResult = await broker.modify_order(order_id, {"limit_price": 180.00})

        broker._client.replace_order_by_id.assert_called_once()
        call_args = broker._client.replace_order_by_id.call_args
        # First positional arg should be the alpaca UUID.
        assert call_args.args[0] == alpaca_uuid
        # Second positional arg should be a ReplaceOrderRequest.
        from alpaca.trading.requests import ReplaceOrderRequest  # noqa: PLC0415
        assert isinstance(call_args.args[1], ReplaceOrderRequest)
        assert isinstance(result, OrderResult)


class TestOrderIdFormat:
    """Order IDs returned by place_order() must use the ALPACA- prefix."""

    async def test_order_id_format(
        self,
        broker: object,
        sample_buy_order: Order,
        mock_alpaca_order: MagicMock,
    ) -> None:
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)
        broker._client.submit_order.return_value = mock_alpaca_order

        result: OrderResult = await broker.place_order(sample_buy_order)

        assert result.order_id.startswith("ALPACA-")
        # "ALPACA-" (7) + 12 hex chars = 19 chars minimum
        assert len(result.order_id) >= 18


class TestStreamPrices:
    """stream_prices() yields nothing (stub implementation)."""

    async def test_stream_prices_empty(self, broker: object) -> None:
        items = []
        async for quote in broker.stream_prices(["AAPL"]):  # type: ignore[union-attr]
            items.append(quote)
        assert items == []


class TestMapAlpacaStatus:
    """_map_alpaca_status() must cover every known Alpaca status string."""

    def test_map_alpaca_status(self) -> None:
        from mrmrktkt.execution.alpaca import _map_alpaca_status  # noqa: PLC0415

        assert _map_alpaca_status("filled") == OrderStatus.FILLED
        assert _map_alpaca_status("done_for_day") == OrderStatus.FILLED
        assert _map_alpaca_status("partially_filled") == OrderStatus.PARTIALLY_FILLED
        assert _map_alpaca_status("new") == OrderStatus.SUBMITTED
        assert _map_alpaca_status("accepted") == OrderStatus.SUBMITTED
        assert _map_alpaca_status("pending_new") == OrderStatus.PENDING
        assert _map_alpaca_status("canceled") == OrderStatus.CANCELLED
        assert _map_alpaca_status("expired") == OrderStatus.CANCELLED
        assert _map_alpaca_status("replaced") == OrderStatus.CANCELLED
        assert _map_alpaca_status("rejected") == OrderStatus.REJECTED
        assert _map_alpaca_status("suspended") == OrderStatus.REJECTED
        # Unknown values fall back to SUBMITTED (not raise).
        fallback = _map_alpaca_status("held")
        assert isinstance(fallback, OrderStatus)
        assert fallback == OrderStatus.SUBMITTED


class TestGetPendingOrders:
    """get_pending_orders() (non-protocol helper) returns open orders."""

    async def test_get_pending_orders(
        self, broker: object
    ) -> None:
        from mrmrktkt.execution.alpaca import AlpacaBroker  # noqa: PLC0415
        from alpaca.trading.requests import GetOrdersRequest  # noqa: PLC0415

        assert isinstance(broker, AlpacaBroker)

        # Build a mock open order.
        ao = MagicMock()
        ao.symbol = "AAPL"
        ao.qty = "10"
        ao.limit_price = None
        ao.stop_price = None
        ao.created_at = datetime.now(timezone.utc)

        side_mock = MagicMock()
        side_mock.value = "buy"
        ao.side = side_mock

        type_mock = MagicMock()
        type_mock.value = "market"
        ao.type = type_mock

        broker._client.get_orders.return_value = [ao]

        pending = broker.get_pending_orders()

        assert len(pending) == 1
        order = pending[0]
        assert isinstance(order, Order)
        assert order.symbol == "AAPL"
        assert order.action == Action.BUY
        assert order.order_type == OrderType.MARKET
