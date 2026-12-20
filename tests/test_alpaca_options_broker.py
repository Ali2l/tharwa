"""Tests for AlpacaOptionsBroker — options order execution."""
import pytest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch, PropertyMock

from mrmrktkt.execution.alpaca_options import AlpacaOptionsBroker, _map_alpaca_status, OPTIONS_INSTRUMENTS
from mrmrktkt.execution.base import OrderStatus, OrderType, Order
from mrmrktkt.strategy.signals import Action, Instrument


class TestStatusMapping:
    def test_filled(self):
        assert _map_alpaca_status("filled") == OrderStatus.FILLED

    def test_rejected(self):
        assert _map_alpaca_status("rejected") == OrderStatus.REJECTED

    def test_new(self):
        assert _map_alpaca_status("new") == OrderStatus.SUBMITTED

    def test_cancelled(self):
        assert _map_alpaca_status("canceled") == OrderStatus.CANCELLED

    def test_unknown_defaults_submitted(self):
        assert _map_alpaca_status("unknown_status") == OrderStatus.SUBMITTED


class TestInstrumentFromOCC:
    def test_call(self):
        assert AlpacaOptionsBroker._instrument_from_occ("AAPL260417C00200000") == Instrument.CALL

    def test_put(self):
        assert AlpacaOptionsBroker._instrument_from_occ("SPY260127P00608000") == Instrument.PUT

    def test_short_symbol(self):
        # Too short to parse, defaults to CALL
        assert AlpacaOptionsBroker._instrument_from_occ("SHORT") == Instrument.CALL


class TestOptionsInstruments:
    def test_call_is_option(self):
        assert Instrument.CALL in OPTIONS_INSTRUMENTS

    def test_put_is_option(self):
        assert Instrument.PUT in OPTIONS_INSTRUMENTS

    def test_stock_is_not_option(self):
        assert Instrument.STOCK not in OPTIONS_INSTRUMENTS

    def test_covered_call_is_option(self):
        assert Instrument.COVERED_CALL in OPTIONS_INSTRUMENTS


class TestPlaceOrder:
    @pytest.mark.asyncio
    async def test_rejects_zero_quantity(self):
        """Options orders must have qty >= 1."""
        with patch("mrmrktkt.execution.alpaca_options.AlpacaOptionsBroker.__init__", lambda self, *a, **k: None):
            broker = AlpacaOptionsBroker.__new__(AlpacaOptionsBroker)
            broker._client = MagicMock()
            broker._order_id_map = {}
            broker._alpaca_to_str = {}

            order = Order(
                symbol="AAPL260417C00200000",
                action=Action.BUY,
                instrument=Instrument.CALL,
                order_type=OrderType.MARKET,
                quantity=0.5,  # fractional — should be rejected
            )
            result = await broker.place_order(order)
            assert result.status == OrderStatus.REJECTED
            assert ">= 1" in result.message

    @pytest.mark.asyncio
    async def test_market_order_success(self):
        """Successful market order returns SUBMITTED with ID mapping."""
        with patch("mrmrktkt.execution.alpaca_options.AlpacaOptionsBroker.__init__", lambda self, *a, **k: None):
            broker = AlpacaOptionsBroker.__new__(AlpacaOptionsBroker)
            broker._order_id_map = {}
            broker._alpaca_to_str = {}

            mock_order = MagicMock()
            mock_order.id = "alpaca-uuid-123"
            mock_order.status = "new"
            mock_order.filled_qty = 0
            mock_order.filled_avg_price = 0

            mock_client = MagicMock()
            mock_client.submit_order = MagicMock(return_value=mock_order)
            broker._client = mock_client

            order = Order(
                symbol="AAPL260417C00200000",
                action=Action.BUY,
                instrument=Instrument.CALL,
                order_type=OrderType.MARKET,
                quantity=2,
            )

            result = await broker.place_order(order)
            assert result.status == OrderStatus.SUBMITTED
            assert result.order_id.startswith("OPTS-")
            assert result.order_id in broker._order_id_map


class TestFindContract:
    @pytest.mark.asyncio
    async def test_finds_nearest_strike(self):
        """Should return contract with strike nearest to target."""
        with patch("mrmrktkt.execution.alpaca_options.AlpacaOptionsBroker.__init__", lambda self, *a, **k: None):
            broker = AlpacaOptionsBroker.__new__(AlpacaOptionsBroker)

            mock_contract1 = MagicMock()
            mock_contract1.strike_price = "195.00"
            mock_contract1.symbol = "AAPL260417C00195000"
            mock_contract1.expiration_date = "2026-04-17"

            mock_contract2 = MagicMock()
            mock_contract2.strike_price = "200.00"
            mock_contract2.symbol = "AAPL260417C00200000"
            mock_contract2.expiration_date = "2026-04-17"

            mock_contracts = MagicMock()
            mock_contracts.option_contracts = [mock_contract1, mock_contract2]

            mock_client = MagicMock()
            mock_client.get_option_contracts = MagicMock(return_value=mock_contracts)
            broker._client = mock_client

            result = await broker.find_contract("AAPL", "call", target_dte=14, strike=199.0)
            assert result == "AAPL260417C00200000"

    @pytest.mark.asyncio
    async def test_returns_none_no_contracts(self):
        with patch("mrmrktkt.execution.alpaca_options.AlpacaOptionsBroker.__init__", lambda self, *a, **k: None):
            broker = AlpacaOptionsBroker.__new__(AlpacaOptionsBroker)

            mock_contracts = MagicMock()
            mock_contracts.option_contracts = []

            mock_client = MagicMock()
            mock_client.get_option_contracts = MagicMock(return_value=mock_contracts)
            broker._client = mock_client

            result = await broker.find_contract("AAPL", "call", target_dte=14, strike=200.0)
            assert result is None
