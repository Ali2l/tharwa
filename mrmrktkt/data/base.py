"""Base protocols and data classes for all data sources."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import AsyncIterator, Protocol, runtime_checkable


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class MarketData:
    """OHLCV market data for a symbol."""
    symbol: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    timeframe: str = "1d"
    timestamp: datetime = field(default_factory=_utcnow)


@dataclass
class Quote:
    """Real-time quote data."""
    symbol: str
    bid: float
    ask: float
    last: float
    volume: int
    timestamp: datetime = field(default_factory=_utcnow)


@dataclass
class NewsEvent:
    """A news or social media event."""
    source: str
    headline: str
    symbols: list[str] = field(default_factory=list)
    content_snippet: str = ""
    sentiment_score: float | None = None
    impact_level: str = "low"  # low, medium, high
    event_type: str = "news"  # news, social, filing, high_impact
    timestamp: datetime = field(default_factory=_utcnow)
    url: str = ""


@dataclass
class FundamentalData:
    """Fundamental financial data for a stock."""
    symbol: str
    pe_ratio: float | None = None
    eps: float | None = None
    revenue_growth: float | None = None
    profit_margin: float | None = None
    debt_to_equity: float | None = None
    free_cash_flow: float | None = None
    market_cap: float | None = None
    total_debt: float | None = None
    total_revenue: float | None = None
    interest_income: float | None = None
    accounts_receivable: float | None = None
    cash_and_securities: float | None = None
    sector: str = ""
    sub_industry: str = ""
    timestamp: datetime = field(default_factory=_utcnow)


@dataclass
class EarningsInfo:
    """Earnings calendar and surprise data."""
    symbol: str
    next_earnings_date: datetime | None = None
    days_to_earnings: int | None = None
    last_eps_surprise: float | None = None
    last_eps_actual: float | None = None
    last_eps_estimate: float | None = None


@dataclass
class OptionsChain:
    """Options chain data for a symbol."""
    symbol: str
    expiration: datetime
    calls: list[dict] = field(default_factory=list)
    puts: list[dict] = field(default_factory=list)
    timestamp: datetime = field(default_factory=_utcnow)


@runtime_checkable
class DataSource(Protocol):
    """Protocol for market data sources (Yahoo Finance, IBKR, etc.)."""

    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    async def fetch(self, symbols: list[str]) -> list[MarketData]: ...


@runtime_checkable
class NewsSource(Protocol):
    """Protocol for news and social media sources."""

    async def poll(self) -> list[NewsEvent]: ...
    async def search(self, query: str) -> list[NewsEvent]: ...
