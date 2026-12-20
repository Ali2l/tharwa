import pytest
from dataclasses import dataclass
from datetime import datetime, timezone

from mrmrktkt.data.base import (
    DataSource, NewsSource, MarketData, NewsEvent, Quote
)


def test_market_data_creation():
    md = MarketData(
        symbol="AAPL",
        open=190.0, high=196.0, low=189.5, close=195.2,
        volume=50_000_000,
    )
    assert md.symbol == "AAPL"
    assert md.close == 195.2
    assert md.timestamp is not None


def test_news_event_creation():
    ne = NewsEvent(
        source="google_news",
        headline="Apple beats earnings expectations",
        symbols=["AAPL"],
        impact_level="medium",
    )
    assert ne.source == "google_news"
    assert "AAPL" in ne.symbols


def test_quote_creation():
    q = Quote(symbol="AAPL", bid=195.0, ask=195.05, last=195.02, volume=1000)
    assert q.symbol == "AAPL"
    assert q.bid == 195.0


def test_data_source_is_protocol():
    """DataSource should be a Protocol that can be checked with isinstance-style."""
    # Just verify it's importable and has the right methods
    assert hasattr(DataSource, 'connect')
    assert hasattr(DataSource, 'disconnect')
    assert hasattr(DataSource, 'fetch')


def test_news_source_is_protocol():
    assert hasattr(NewsSource, 'poll')
    assert hasattr(NewsSource, 'search')
