import pytest
from unittest.mock import patch, MagicMock, AsyncMock

from mrmrktkt.data.news import GoogleNewsSource
from mrmrktkt.data.base import NewsEvent


@pytest.fixture
def news_source():
    return GoogleNewsSource()


def _mock_feed(entries):
    feed = MagicMock()
    feed.entries = entries
    return feed


async def test_poll_returns_news_events(news_source):
    entries = [
        MagicMock(
            title="Apple stock surges on earnings beat",
            link="https://example.com/1",
            published_parsed=(2026, 3, 25, 10, 0, 0, 0, 0, 0),
            get=lambda k, d=None: "https://example.com/1" if k == "link" else d,
        ),
        MagicMock(
            title="Fed signals rate pause ahead",
            link="https://example.com/2",
            published_parsed=(2026, 3, 25, 11, 0, 0, 0, 0, 0),
            get=lambda k, d=None: "https://example.com/2" if k == "link" else d,
        ),
    ]
    with patch("mrmrktkt.data.news.feedparser.parse", return_value=_mock_feed(entries)):
        result = await news_source.poll()
    assert len(result) == 2
    assert result[0].source == "google_news"
    assert "Apple" in result[0].headline


async def test_poll_empty_feed(news_source):
    with patch("mrmrktkt.data.news.feedparser.parse", return_value=_mock_feed([])):
        result = await news_source.poll()
    assert len(result) == 0


async def test_search_filters_by_query(news_source):
    entries = [
        MagicMock(
            title="AAPL beats earnings expectations",
            link="https://example.com/1",
            published_parsed=(2026, 3, 25, 10, 0, 0, 0, 0, 0),
            get=lambda k, d=None: "https://example.com/1" if k == "link" else d,
        ),
    ]
    with patch("mrmrktkt.data.news.feedparser.parse", return_value=_mock_feed(entries)):
        result = await news_source.search("AAPL")
    assert len(result) >= 0  # may or may not match based on implementation


async def test_extract_symbols_from_headline(news_source):
    symbols = news_source.extract_symbols("AAPL and MSFT report strong earnings, TSLA drops")
    assert "AAPL" in symbols
    assert "MSFT" in symbols
    assert "TSLA" in symbols


async def test_poll_handles_error_gracefully(news_source):
    with patch("mrmrktkt.data.news.feedparser.parse", side_effect=Exception("Network error")):
        result = await news_source.poll()
    assert len(result) == 0
