import pytest
from unittest.mock import patch, MagicMock

from mrmrktkt.data.base import NewsEvent
from mrmrktkt.analysis.sentiment import (
    SentimentAnalyzer,
    SentimentScore,
    SourceSentiment,
)


def _bullish_news() -> list[NewsEvent]:
    return [
        NewsEvent(
            source="reuters",
            headline="Apple reports record quarterly revenue, beats estimates",
            symbols=["AAPL"],
            content_snippet="Apple Inc reported quarterly revenue that beat estimates.",
            event_type="news",
        ),
        NewsEvent(
            source="reuters",
            headline="Apple raises dividend by 10%, announces $90B buyback",
            symbols=["AAPL"],
            content_snippet="Apple increased its dividend and buyback program.",
            event_type="news",
        ),
    ]


def _bearish_news() -> list[NewsEvent]:
    return [
        NewsEvent(
            source="reuters",
            headline="Company faces massive fraud lawsuit, stock plunges",
            symbols=["FAIL"],
            content_snippet="The company is accused of widespread accounting fraud.",
            event_type="news",
        ),
    ]


def _social_posts() -> list[NewsEvent]:
    return [
        NewsEvent(
            source="stocktwits",
            headline="$AAPL to the moon! buying more calls",
            symbols=["AAPL"],
            event_type="social",
        ),
        NewsEvent(
            source="reddit",
            headline="AAPL is going down hard, selling everything",
            symbols=["AAPL"],
            event_type="social",
        ),
    ]


def test_sentiment_score_dataclass():
    score = SentimentScore(
        news_score=0.5,
        social_score=0.3,
        score=0.4,
        source_scores=[
            SourceSentiment(source="reuters", score=0.5, count=2),
        ],
    )
    assert -1.0 <= score.score <= 1.0


@pytest.mark.asyncio
async def test_vader_bullish_social():
    """VADER should detect positive social media sentiment."""
    analyzer = SentimentAnalyzer(use_finbert=False)
    events = [
        NewsEvent(
            source="stocktwits",
            headline="$AAPL amazing earnings!! stock going to 250! love it",
            symbols=["AAPL"],
            event_type="social",
        ),
    ]
    result = await analyzer.analyze(events)
    assert result.social_score > 0.0


@pytest.mark.asyncio
async def test_vader_bearish_social():
    """VADER should detect negative social media sentiment."""
    analyzer = SentimentAnalyzer(use_finbert=False)
    events = [
        NewsEvent(
            source="stocktwits",
            headline="terrible earnings, company is doomed, selling all shares",
            symbols=["FAIL"],
            event_type="social",
        ),
    ]
    result = await analyzer.analyze(events)
    assert result.social_score < 0.0


@pytest.mark.asyncio
async def test_finbert_bullish_news():
    """FinBERT should detect positive financial news sentiment."""
    analyzer = SentimentAnalyzer(use_finbert=True)
    result = await analyzer.analyze(_bullish_news())
    assert isinstance(result, SentimentScore)
    assert result.news_score > 0.0


@pytest.mark.asyncio
async def test_finbert_bearish_news():
    """FinBERT should detect negative financial news sentiment."""
    analyzer = SentimentAnalyzer(use_finbert=True)
    result = await analyzer.analyze(_bearish_news())
    assert result.news_score < 0.0


@pytest.mark.asyncio
async def test_mixed_sources():
    """Mix of news and social produces both scores."""
    analyzer = SentimentAnalyzer(use_finbert=False)
    events = _bullish_news() + _social_posts()
    result = await analyzer.analyze(events)
    assert isinstance(result, SentimentScore)
    assert result.news_score is not None
    assert result.social_score is not None


@pytest.mark.asyncio
async def test_empty_events():
    analyzer = SentimentAnalyzer(use_finbert=False)
    result = await analyzer.analyze([])
    assert result.score == 0.0
    assert result.news_score == 0.0
    assert result.social_score == 0.0


@pytest.mark.asyncio
async def test_source_scores_tracked():
    analyzer = SentimentAnalyzer(use_finbert=False)
    events = _bullish_news() + _social_posts()
    result = await analyzer.analyze(events)
    sources = {s.source for s in result.source_scores}
    assert len(sources) > 0


@pytest.mark.asyncio
async def test_score_clamped():
    analyzer = SentimentAnalyzer(use_finbert=False)
    events = _bullish_news()
    result = await analyzer.analyze(events)
    assert -1.0 <= result.score <= 1.0
    assert -1.0 <= result.news_score <= 1.0
