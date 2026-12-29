"""Bounded Alpaca headlines for Hunting, using the stock data credentials."""

import asyncio
from datetime import UTC, datetime, timedelta

from alpaca.data.historical.news import NewsClient
from alpaca.data.requests import NewsRequest
from requests import Session

from mrmrktkt.data.alpaca_bars import _DefaultTimeoutAdapter
from mrmrktkt.data.base import NewsEvent


def _symbol(value: str) -> str:
    return value.strip().upper().replace(".", "-")


class AlpacaNewsSource:
    def __init__(self, api_key: str, api_secret: str, *, client=None) -> None:
        self.client = client if client is not None else NewsClient(api_key, api_secret)
        session = getattr(self.client, "_session", None)
        if isinstance(session, Session):
            session.mount("https://", _DefaultTimeoutAdapter())

    async def fetch(self, symbols: list[str], now: datetime, *,
                    general_symbols: list[str]) -> list[NewsEvent]:
        """Fetch targeted news and relevant general news, each requesting 50 items."""
        now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
        targeted = ",".join(sorted({_symbol(symbol).replace("-", ".") for symbol in symbols}))
        allowed = {_symbol(symbol) for symbol in general_symbols}
        requests = [targeted, None] if targeted else [None]
        events = []
        self.failed = False
        for query in requests:
            request = NewsRequest(symbols=query, start=now - timedelta(hours=24), end=now,
                                  limit=50, include_content=False, sort="desc")
            try:
                response = await asyncio.wait_for(
                    asyncio.to_thread(self.client.get_news, request), timeout=30,
                )
            except Exception:  # noqa: BLE001 - each news request degrades independently
                self.failed = True
                continue
            for article in response.data.get("news", []):
                article_symbols = [_symbol(symbol) for symbol in article.symbols]
                if query is None and not allowed.intersection(article_symbols):
                    continue
                created = article.created_at
                created = created.replace(tzinfo=UTC) if created.tzinfo is None else created.astimezone(UTC)
                if not now - timedelta(hours=24) <= created <= now:
                    continue
                events.append(NewsEvent(
                    source=article.source, headline=article.headline,
                    symbols=article_symbols,
                    content_snippet=article.summary or "", timestamp=created,
                    url=getattr(article, "url", "") or "",
                ))
        return events
