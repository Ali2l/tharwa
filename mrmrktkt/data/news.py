"""Google News RSS data source."""
import asyncio
import logging
import re
from calendar import timegm
from datetime import datetime, timezone

import feedparser

from mrmrktkt.core.circuit_breaker import CircuitBreaker
from mrmrktkt.data.base import NewsEvent

logger = logging.getLogger(__name__)

# Common US stock tickers (3-4 uppercase letters) - used for extraction
_TICKER_PATTERN = re.compile(r'\b([A-Z]{2,5})\b')

# Words that look like tickers but aren't — includes common English words,
# financial jargon, and action verbs that appear in headlines
_TICKER_BLACKLIST = {
    # Titles & acronyms
    "CEO", "CFO", "CTO", "COO", "IPO", "SEC", "FDA", "GDP", "CPI", "ETF",
    "NYSE", "ATH", "EPS", "RSS", "API", "USA", "FED", "VIX", "IMF", "DOJ",
    "FBI", "IRS", "DOE", "EPA", "FTC", "OCC", "DOD",
    # Common English words (2-letter)
    # Common English words (3-letter)
    "THE", "AND", "FOR", "ARE", "NOT", "HAS", "NEW", "ANY", "MAY",
    "OLD", "OUR", "OUT", "OWN", "SAY", "SHE", "TOO", "USE", "WAY",
    "WHO", "BOY", "DID", "GET", "HIM", "HIS", "HOW", "MAN", "PUT", "RAN",
    "TOP", "CAN", "HER", "WAS", "ONE", "HAD", "BUT", "ITS", "LET", "BIG",
    "END", "FAR", "FEW", "GOT", "SET", "TRY", "ASK", "OWN", "WHY", "RUN",
    "TWO", "ADD", "AGO", "AID", "AIM", "BAN", "BAR", "BET",
    "BIT", "CUT", "DUE", "ERA", "FIT", "GAP", "HIT", "JOB", "LAW",
    "LED", "MAP", "MIX", "ODD", "RAW", "RED", "SAT",
    "TAX", "TIE", "WON", "YET",
    # Common English words (4-letter)
    "NEXT", "REAL", "BEST", "CASH", "LONG", "LOSS", "FUND", "DEAL", "RISK",
    "GAIN", "DEBT", "BOND", "CALL", "PUTS", "HOLD", "SELL", "BEAR", "BULL",
    "HIGH", "OPEN", "LAST", "NEWS", "CORP", "TECH", "BANK", "AUTO",
    "HOME", "LIFE", "CARE", "DATA", "PLAN", "MOVE", "RISE", "DROP", "FALL",
    "JUMP", "PUSH", "PULL", "MOST", "MUCH", "MANY", "MORE", "SOME", "THIS",
    "THAT", "WHAT", "WHEN", "FROM", "JUST", "INTO", "OVER", "WITH", "YEAR",
    "WEEK", "THAN", "ALSO", "BACK", "BEEN", "WILL", "SAYS", "SAID", "MAKE",
    "TAKE", "COME", "LOOK", "WANT", "GIVE", "KEEP", "RATE", "FREE", "FULL",
    "HALF", "EACH", "ONLY", "THEY", "WERE", "HAVE", "MADE", "LIKE", "EVEN",
    "VERY", "GOOD", "WELL", "DOES", "GOES", "LATE", "HUGE", "SEES", "SAVE",
    "BOOM", "BUST", "COST", "DIPS", "EARN", "FEAR", "FLAT", "GROW", "HIKE",
    "HOPE", "LEAD", "MISS", "MUST", "NEED", "PEAK", "POLL", "PUMP", "SAFE",
    "SHOW", "SIGN", "SLOW", "SOAR", "SOLD", "TALK", "TERM", "TOLD", "TURN",
    "VOTE", "WARN", "WINS", "WORK", "ZERO",
    # Common English words (5-letter)
    "COULD", "WOULD", "THEIR", "ABOUT", "AFTER", "BEING", "CLOSE", "EVERY",
    "FIRST", "GOING", "LARGE", "MAJOR", "MONEY", "OTHER", "PRICE", "RIGHT",
    "SHALL", "SHARE", "SINCE", "SMALL", "STOCK", "THINK", "THOSE", "THREE",
    "TODAY", "TRADE", "UNDER", "WATCH", "WHILE", "WORLD", "WORST", "WORTH",
    "ABOVE", "BEGIN", "BOOST", "BREAK", "BROAD", "BUILD", "CHINA", "CLAIM",
    "CRUDE", "EARLY", "ENTRY", "EVENT", "EXTRA", "FINAL", "FLASH", "FOCUS",
    "FORCE", "FRAUD", "FRESH", "GIVEN", "GREAT", "GREEN", "GROUP", "HEDGE",
    "INDEX", "ISSUE", "KNOWN", "LAPSE", "LATER", "LEVEL", "LIMIT", "LOWER",
    "MIDST", "MONTH", "NEVER", "OFFER", "ORDER", "PANEL", "PHASE", "POINT",
    "POWER", "RALLY", "RATES", "REACH", "READY", "RESET", "ROUND", "RULES",
    "SALES", "SCALE", "SHORT", "SPIKE", "SPLIT", "START", "STATE", "STILL",
    "SURGE", "SWISS", "TAKEN", "TALKS", "TOTAL", "TRACK", "TREND", "TRUMP",
    "VALUE", "WORST", "YIELD",
}


class GoogleNewsSource:
    """Google News RSS feed source. Implements NewsSource protocol."""

    FEED_URL = "https://news.google.com/rss/search?q=stock+market&hl=en-US&gl=US&ceid=US:en"

    def __init__(self) -> None:
        self._circuit_breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=60.0)
        self._known_symbols: set[str] | None = None

    def set_known_symbols(self, symbols: set[str]) -> None:
        """Set the known universe symbols for validated ticker extraction.

        When set, extract_symbols() will only return tickers present in
        this set, eliminating false positives from common English words.
        Call this after the stock/crypto universe is loaded.
        """
        self._known_symbols = symbols

    async def connect(self) -> None:
        logger.info("GoogleNewsSource ready")

    async def disconnect(self) -> None:
        pass

    async def poll(self) -> list[NewsEvent]:
        """Poll the general stock market news feed."""
        if not self._circuit_breaker.is_available():
            logger.warning("Google News circuit breaker OPEN, skipping poll")
            return []
        try:
            feed = await asyncio.to_thread(feedparser.parse, self.FEED_URL)
            self._circuit_breaker.record_success()
            return [self._entry_to_event(e) for e in feed.entries]
        except Exception:
            self._circuit_breaker.record_failure()
            logger.exception("Failed to poll Google News RSS")
            return []

    async def search(self, query: str) -> list[NewsEvent]:
        """Search for news about a specific query (symbol, topic, etc.)."""
        if not self._circuit_breaker.is_available():
            logger.warning("Google News circuit breaker OPEN, skipping search for %s", query)
            return []
        from urllib.parse import quote
        url = f"https://news.google.com/rss/search?q={quote(query)}+stock&hl=en-US&gl=US&ceid=US:en"
        try:
            feed = await asyncio.to_thread(feedparser.parse, url)
            self._circuit_breaker.record_success()
            return [self._entry_to_event(e) for e in feed.entries]
        except Exception:
            self._circuit_breaker.record_failure()
            logger.exception("Failed to search Google News for %s", query)
            return []

    def _entry_to_event(self, entry) -> NewsEvent:
        headline = getattr(entry, "title", "")
        published = getattr(entry, "published_parsed", None)

        ts = datetime.now(timezone.utc)
        if published:
            try:
                ts = datetime.fromtimestamp(timegm(published), tz=timezone.utc)
            except (ValueError, OverflowError):
                pass

        return NewsEvent(
            source="google_news",
            headline=headline,
            symbols=self.extract_symbols(headline, self._known_symbols),
            content_snippet="",
            impact_level="low",
            event_type="news",
            timestamp=ts,
        )

    def extract_symbols(
        self, text: str, known_symbols: set[str] | None = None,
    ) -> list[str]:
        """Extract potential stock ticker symbols from text.

        If *known_symbols* is provided, only symbols present in that set are
        returned (universe-validated mode — eliminates false positives from
        common English words like "FED", "GDP", etc.).  Otherwise falls back
        to the blacklist-based filtering for backward compatibility.
        """
        matches = _TICKER_PATTERN.findall(text)
        if known_symbols is not None:
            return [m for m in matches if m in known_symbols]
        return [m for m in matches if m not in _TICKER_BLACKLIST]
