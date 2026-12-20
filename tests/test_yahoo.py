import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone

from mrmrktkt.data.yahoo import YahooFinanceSource
from mrmrktkt.data.base import MarketData, FundamentalData, EarningsInfo


@pytest.fixture
def yahoo():
    return YahooFinanceSource()


def _mock_ticker(symbol="AAPL", close=195.0, pe=28.5, market_cap=3e12):
    """Create a mock yfinance Ticker."""
    ticker = MagicMock()
    ticker.info = {
        "symbol": symbol,
        "currentPrice": close,
        "open": 193.0,
        "dayHigh": 196.0,
        "dayLow": 192.0,
        "volume": 50_000_000,
        "trailingPE": pe,
        "trailingEps": 6.5,
        "revenueGrowth": 0.08,
        "profitMargins": 0.26,
        "debtToEquity": 180.0,
        "freeCashflow": 100_000_000_000,
        "marketCap": market_cap,
        "totalDebt": 110_000_000_000,
        "totalRevenue": 380_000_000_000,
        "interestExpense": 3_900_000_000,
        "receivablesShort": 60_000_000_000,
        "cashAndCashEquivalentsAndShortTermInvestments": 65_000_000_000,
        "sector": "Technology",
        "industry": "Consumer Electronics",
    }
    return ticker


async def test_fetch_returns_market_data(yahoo):
    with patch("mrmrktkt.data.yahoo.yf.Ticker", return_value=_mock_ticker()):
        result = await yahoo.fetch(["AAPL"])
    assert len(result) == 1
    assert result[0].symbol == "AAPL"
    assert result[0].close == 195.0
    assert result[0].volume == 50_000_000


async def test_fetch_multiple_symbols(yahoo):
    def side_effect(sym):
        return _mock_ticker(symbol=sym, close=195.0 if sym == "AAPL" else 410.0)

    with patch("mrmrktkt.data.yahoo.yf.Ticker", side_effect=side_effect):
        result = await yahoo.fetch(["AAPL", "MSFT"])
    assert len(result) == 2
    symbols = {r.symbol for r in result}
    assert symbols == {"AAPL", "MSFT"}


async def test_get_fundamentals(yahoo):
    with patch("mrmrktkt.data.yahoo.yf.Ticker", return_value=_mock_ticker()):
        result = await yahoo.get_fundamentals("AAPL")
    assert result.symbol == "AAPL"
    assert result.pe_ratio == 28.5
    assert result.debt_to_equity == 1.80  # Yahoo returns 180.0%, normalized to ratio
    assert result.sector == "Technology"
    assert result.market_cap == 3e12


async def test_get_fundamentals_missing_fields(yahoo):
    """Handles missing fields gracefully."""
    ticker = MagicMock()
    ticker.info = {"symbol": "XYZ"}  # minimal info
    with patch("mrmrktkt.data.yahoo.yf.Ticker", return_value=ticker):
        result = await yahoo.get_fundamentals("XYZ")
    assert result.symbol == "XYZ"
    assert result.pe_ratio is None


async def test_fetch_handles_error_gracefully(yahoo):
    with patch("mrmrktkt.data.yahoo.yf.Ticker", side_effect=Exception("API error")):
        result = await yahoo.fetch(["INVALID"])
    assert len(result) == 0  # returns empty, does not crash
