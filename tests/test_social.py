import pytest
from unittest.mock import patch, MagicMock, AsyncMock

from mrmrktkt.data.social import StockTwitsSource
from mrmrktkt.data.base import NewsEvent


@pytest.fixture
def stocktwits():
    return StockTwitsSource()


async def test_poll_returns_trending(stocktwits):
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value={
        "messages": [
            {
                "body": "AAPL looking bullish today!",
                "created_at": "2026-03-25T10:00:00Z",
                "symbols": [{"symbol": "AAPL"}],
                "entities": {"sentiment": {"basic": "Bullish"}},
            },
        ]
    })
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=False)

    mock_session = MagicMock()
    mock_session.get = MagicMock(return_value=mock_response)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    with patch("mrmrktkt.data.social.aiohttp.ClientSession", return_value=mock_session):
        result = await stocktwits.poll()
    assert len(result) == 1
    assert result[0].source == "stocktwits"
    assert "AAPL" in result[0].symbols


async def test_poll_handles_api_error(stocktwits):
    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(side_effect=Exception("Connection error"))
    mock_session.__aexit__ = AsyncMock(return_value=False)

    with patch("mrmrktkt.data.social.aiohttp.ClientSession", return_value=mock_session):
        result = await stocktwits.poll()
    assert len(result) == 0


async def test_search_by_symbol(stocktwits):
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value={
        "messages": [
            {
                "body": "MSFT breaking out",
                "created_at": "2026-03-25T10:00:00Z",
                "symbols": [{"symbol": "MSFT"}],
                "entities": {"sentiment": {"basic": "Bullish"}},
            }
        ]
    })
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=False)

    mock_session = MagicMock()
    mock_session.get = MagicMock(return_value=mock_response)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)

    with patch("mrmrktkt.data.social.aiohttp.ClientSession", return_value=mock_session):
        result = await stocktwits.search("MSFT")
    assert len(result) == 1
    assert "MSFT" in result[0].symbols
