"""Tests for AlpacaOptionsData — options chain fetching and OCC parsing."""
import pytest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from mrmrktkt.data.alpaca_options import AlpacaOptionsData


class TestOCCParsing:
    """Test OCC symbol parsing."""

    def test_standard_occ_symbol(self):
        result = AlpacaOptionsData._parse_occ_symbol("AAPL240119C00100000")
        assert result is not None
        assert result["underlying"] == "AAPL"
        assert result["type"] == "C"
        assert result["strike"] == 100.0
        assert result["expiration"].year == 2024

    def test_put_symbol(self):
        result = AlpacaOptionsData._parse_occ_symbol("SPY250127P00608000")
        assert result is not None
        assert result["type"] == "P"
        assert result["strike"] == 608.0

    def test_short_underlying(self):
        result = AlpacaOptionsData._parse_occ_symbol("F260417C00012500")
        assert result is not None
        assert result["underlying"] == "F"
        assert result["strike"] == 12.5

    def test_invalid_symbol_too_short(self):
        assert AlpacaOptionsData._parse_occ_symbol("AAPL") is None

    def test_invalid_type_char(self):
        assert AlpacaOptionsData._parse_occ_symbol("AAPL240119X00100000") is None

    def test_fractional_strike(self):
        result = AlpacaOptionsData._parse_occ_symbol("TSLA260320C00175500")
        assert result is not None
        assert result["strike"] == 175.5


class TestGetAtmIV:
    """Test ATM IV extraction."""

    @pytest.mark.asyncio
    async def test_atm_iv_from_calls(self):
        """Should return IV of nearest-strike call."""
        with patch.object(AlpacaOptionsData, "__init__", lambda self, *a, **k: None):
            source = AlpacaOptionsData.__new__(AlpacaOptionsData)
            source._client = MagicMock()
            source._connected = True

            from mrmrktkt.data.base import OptionsChain
            mock_chain = OptionsChain(
                symbol="AAPL",
                expiration=datetime(2026, 4, 17, tzinfo=timezone.utc),
                calls=[
                    {"strike": 195.0, "implied_volatility": 0.30},
                    {"strike": 200.0, "implied_volatility": 0.28},
                    {"strike": 205.0, "implied_volatility": 0.32},
                ],
                puts=[],
            )
            with patch.object(source, "get_option_chain", return_value=mock_chain):
                iv = await source.get_atm_iv("AAPL", current_price=199.5)
                assert iv == 0.28  # 200 strike is closest to 199.5

    @pytest.mark.asyncio
    async def test_atm_iv_none_when_no_chain(self):
        with patch.object(AlpacaOptionsData, "__init__", lambda self, *a, **k: None):
            source = AlpacaOptionsData.__new__(AlpacaOptionsData)
            with patch.object(source, "get_option_chain", return_value=None):
                iv = await source.get_atm_iv("AAPL", current_price=200.0)
                assert iv is None
