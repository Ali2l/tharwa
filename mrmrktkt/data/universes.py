"""SPUS-weighted stock universe, plus legacy Wikipedia and Alpaca providers."""
import json
import logging
import math
import os
import time
from datetime import UTC, datetime
from html.parser import HTMLParser
from io import StringIO
from itertools import product
from pathlib import Path

import pandas as pd
import requests

from mrmrktkt.data.halal_list import DEFAULT_HALAL_LIST_URL, fetch_halal_list

logger = logging.getLogger(__name__)

_CACHE_TTL = 86400  # 24 hours in seconds
_INDEX_RETRY_TTL = 3600
_INDEX_NAMES = {"sp500": "S&P 500", "nasdaq100": "Nasdaq-100", "sp400": "S&P MidCap 400"}


def format_stock_index_status(status: dict[str, str]) -> str:
    """Render only known source names and states, safe for analyst source notes."""
    parts = [f"{name} {status.get(key) if status.get(key) in ('fresh', 'stale', 'missing') else 'missing'}"
             for key, name in _INDEX_NAMES.items()]
    return "Stock indexes: " + "; ".join(parts) + "."


STOCK_INDEX_NOTES = frozenset(
    format_stock_index_status(dict(zip(_INDEX_NAMES, states)))
    for states in product(("fresh", "stale", "missing"), repeat=3)
)


def _data_dir() -> Path:
    """Resolve data directory from MRMRKTKT_DATA env var or default."""
    return Path(os.environ.get("MRMRKTKT_DATA", str(Path.home() / ".mrmrktkt")))


def _cache_file() -> Path:
    return _data_dir() / ".universe_cache.json"


def _alpaca_cache_file() -> Path:
    return _data_dir() / ".alpaca_universe_cache.json"
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# Exchanges to include by default (exclude OTC penny stocks)
_DEFAULT_EXCHANGES = ["NASDAQ"]

# Minimum fallback if Wikipedia is down
_FALLBACK_SYMBOLS = [
    "AAPL", "ABBV", "ABT", "ACN", "ADBE", "AIG", "AMD", "AMGN", "AMZN", "AVGO",
    "AXP", "BA", "BAC", "BK", "BKNG", "BLK", "BMY", "BRK-B", "C", "CAT",
    "CHTR", "CL", "CMCSA", "COF", "COP", "COST", "CRM", "CSCO", "CVS", "CVX",
    "DE", "DHR", "DIS", "DOW", "DUK", "EMR", "EXC", "F", "FDX", "GD",
    "GE", "GILD", "GM", "GOOGL", "GS", "HD", "HON", "IBM", "INTC",
    "JNJ", "JPM", "KHC", "KO", "LIN", "LLY", "LMT", "LOW", "MA", "MCD",
    "MDLZ", "MDT", "MET", "META", "MMM", "MO", "MRK", "MS", "MSFT", "NEE",
    "NFLX", "NKE", "NOC", "NVDA", "ORCL", "PEP", "PFE", "PG", "PM", "PYPL",
    "QCOM", "RTX", "SBUX", "SCHW", "SO", "SPG", "T", "TGT", "TMO", "TMUS",
    "TSLA", "TXN", "UNH", "UNP", "UPS", "USB", "V", "VZ", "WFC", "WMT", "XOM",
]


def _symbol_column(column: object) -> bool:
    labels = column if isinstance(column, tuple) else (column,)
    return any(str(label).strip().casefold() in ("ticker", "symbol") for label in labels)


def _normalise_symbols(symbols) -> list[str]:
    return sorted({symbol.strip().upper().replace(".", "-") for symbol in symbols
                   if isinstance(symbol, str) and symbol.strip()
                   and not _symbol_column(symbol)})


def _index_tables(html: str) -> list[pd.DataFrame]:
    """Read constituent tables without requiring pandas' optional HTML parsers."""
    try:
        return pd.read_html(StringIO(html))
    except (ImportError, ValueError):
        pass

    class Table:
        def __init__(self):
            self.rows = []
            self.row = None
            self.cell = None
            self.spans = {}
            self.column = 0
            self.colspan = self.rowspan = 1

        def start_row(self):
            self.row = {column: value for column, (value, _) in self.spans.items()}
            self.spans = {column: (value, remaining - 1)
                          for column, (value, remaining) in self.spans.items() if remaining > 1}
            self.column = 0

        def end_cell(self):
            if self.cell is None or self.row is None:
                return
            while self.column in self.row:
                self.column += 1
            value = " ".join("".join(self.cell).split())
            for column in range(self.column, self.column + self.colspan):
                self.row[column] = value
                if self.rowspan > 1:
                    self.spans[column] = (value, self.rowspan - 1)
            self.column += self.colspan
            self.cell = None

        def end_row(self):
            self.end_cell()
            if self.row:
                self.rows.append([self.row.get(column, "") for column in range(max(self.row) + 1)])
            self.row = None

    class Tables(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.tables, self.stack = [], []
            self.footnote = 0

        def handle_starttag(self, tag, attrs):
            if tag == "sup":
                self.footnote += 1
            if tag == "table":
                self.stack.append(Table())
            elif self.stack:
                table = self.stack[-1]
                if tag == "tr":
                    table.end_row()
                    table.start_row()
                elif tag in ("td", "th") and table.row is not None:
                    table.end_cell()
                    table.cell = []
                    attributes = dict(attrs)
                    for name in ("colspan", "rowspan"):
                        try:
                            span = max(1, min(1000, int(attributes.get(name, 1))))
                        except (TypeError, ValueError):
                            span = 1
                        setattr(table, name, span)
                elif tag == "br" and table.cell is not None:
                    table.cell.append(" ")

        def handle_data(self, value):
            if self.stack and self.stack[-1].cell is not None and not self.footnote:
                self.stack[-1].cell.append(value)

        def handle_endtag(self, tag):
            if tag == "sup":
                self.footnote = max(0, self.footnote - 1)
            if not self.stack:
                return
            table = self.stack[-1]
            if tag in ("td", "th"):
                table.end_cell()
            elif tag == "tr":
                table.end_row()
            elif tag == "table":
                table.end_row()
                self.stack.pop()
                for index, row in enumerate(table.rows):
                    if any(_symbol_column(value) for value in row):
                        data = [values for values in table.rows[index + 1:] if len(values) == len(row)]
                        self.tables.append(pd.DataFrame(data, columns=row))
                        break

    parser = Tables()
    parser.feed(html)
    parser.close()
    return parser.tables


def _parse_index_symbols(html: str) -> list[str]:
    for table in _index_tables(html):
        columns = [position for position, column in enumerate(table.columns) if _symbol_column(column)]
        # Change-history tables contain separate added/removed ticker columns.
        if len(columns) != 1:
            continue
        symbols = _normalise_symbols(table.iloc[:, columns[0]].tolist())
        if symbols:
            return symbols
    return []


def _parse_sp500(html: str) -> list[str]:
    """Extract S&P 500 members from a saved or fetched constituents page."""
    return _parse_index_symbols(html)


def _parse_nasdaq100(html: str) -> list[str]:
    """Extract Nasdaq-100 members by the actual ticker/symbol column label."""
    return _parse_index_symbols(html)


def _parse_sp400(html: str) -> list[str]:
    """Extract S&P MidCap 400 members from a constituents page."""
    return _parse_index_symbols(html)


def _fetch_sp500() -> list[str]:
    """Fetch S&P 500 components from Wikipedia."""
    response = requests.get(
        "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
        headers={"User-Agent": _USER_AGENT}, timeout=15,
    )
    response.raise_for_status()
    return _parse_sp500(response.text)


def _fetch_nasdaq100() -> list[str]:
    """Try the dedicated list first, then the original index article."""
    for url in (
        "https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies",
        "https://en.wikipedia.org/wiki/Nasdaq-100",
    ):
        try:
            response = requests.get(url, headers={"User-Agent": _USER_AGENT}, timeout=15)
            response.raise_for_status()
        except requests.RequestException:
            continue
        symbols = _parse_nasdaq100(response.text)
        if symbols:
            return symbols
    return []


def _fetch_sp400() -> list[str]:
    """Fetch S&P MidCap 400 components in the same format as the other indexes."""
    response = requests.get(
        "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
        headers={"User-Agent": _USER_AGENT}, timeout=15,
    )
    response.raise_for_status()
    return _parse_sp400(response.text)


def _cache_age(value, at: float) -> float | None:
    try:
        age = at - float(value)
        return age if math.isfinite(age) and age >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def fetch_stock_universe(
    data_dir: Path, now: datetime | None = None, *, status: dict[str, str] | None = None,
) -> list[str]:
    """Combine independently cached indexes; S&P 500 is required for availability.

    Successful refreshes last 24 hours. Failed refreshes retry after one hour and
    retain only that index's previous members for at most 30 days.
    """
    at = (now or datetime.now(UTC)).timestamp()
    path = Path(data_dir) / "stock_universe.json"
    cached = {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and document.get("version") == 2:
            cached = document.get("indexes", {})
            if not isinstance(cached, dict):
                cached = {}
    except (OSError, ValueError, TypeError):
        pass

    updated, groups, states = {}, {}, {}
    changed = False
    fetchers = {"sp500": _fetch_sp500, "nasdaq100": _fetch_nasdaq100, "sp400": _fetch_sp400}
    for key, fetch in fetchers.items():
        entry = cached.get(key, {})
        if not isinstance(entry, dict):
            entry = {}
        age = _cache_age(entry.get("fetched_at"), at)
        previous = entry.get("symbols", [])
        usable = (age is not None and age <= 30 * _CACHE_TTL and isinstance(previous, list)
                  and bool(previous) and all(isinstance(value, str) and value.strip() for value in previous))
        symbols = _normalise_symbols(previous) if usable else []
        attempt_age = _cache_age(entry.get("attempted_at"), at)
        failed_recently = (entry.get("refresh_failed") is True and attempt_age is not None
                           and attempt_age < _INDEX_RETRY_TTL)
        fresh = bool(symbols) and age < _CACHE_TTL
        saved = {}
        if symbols:
            saved.update(symbols=symbols, fetched_at=float(entry["fetched_at"]))
        if attempt_age is not None:
            saved.update(attempted_at=float(entry["attempted_at"]),
                         refresh_failed=entry.get("refresh_failed") is True)
        if not fresh and not failed_recently:
            changed = True
            saved.update(attempted_at=at, refresh_failed=True)
            try:
                refreshed = _normalise_symbols(fetch())
                if not refreshed:
                    raise ValueError("Index returned no members")
                symbols, fresh = refreshed, True
                saved.update(symbols=symbols, fetched_at=at, refresh_failed=False)
            except Exception:  # a source cannot discard another index's cache
                logger.debug("%s refresh unavailable", _INDEX_NAMES[key], exc_info=True)
        updated[key], groups[key] = saved, symbols
        states[key] = "fresh" if fresh else "stale" if symbols else "missing"

    if changed:
        temporary = path.with_suffix(".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps({"version": 2, "indexes": updated}, allow_nan=False), encoding="utf-8")
            temporary.replace(path)
        except (OSError, TypeError, ValueError):
            logger.warning("Stock index list cache could not be saved")
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    if status is not None:
        status.clear()
        status.update(states)
    logger.info(format_stock_index_status(states))
    return sorted({symbol for group in groups.values() for symbol in group}) if groups["sp500"] else []


def _load_cache() -> dict | None:
    """Load cached universe if fresh enough."""
    try:
        if _cache_file().exists():
            data = json.loads(_cache_file().read_text())
            if time.time() - data.get("timestamp", 0) < _CACHE_TTL:
                return data
    except Exception:
        pass
    return None


def _save_cache(sp500: list[str], nasdaq100: list[str]) -> None:
    """Save universe to cache file."""
    try:
        _cache_file().parent.mkdir(parents=True, exist_ok=True)
        _cache_file().write_text(json.dumps({
            "timestamp": time.time(),
            "sp500": sp500,
            "nasdaq100": nasdaq100,
        }))
    except Exception:
        logger.warning("Failed to save universe cache")


def _load_alpaca_cache() -> list[dict] | None:
    """Load cached Alpaca asset list if fresh enough."""
    try:
        if _alpaca_cache_file().exists():
            data = json.loads(_alpaca_cache_file().read_text())
            if time.time() - data.get("timestamp", 0) < _CACHE_TTL:
                return data.get("assets")
    except Exception:
        pass
    return None


def _save_alpaca_cache(assets: list[dict]) -> None:
    """Save Alpaca asset list to cache file."""
    try:
        _alpaca_cache_file().parent.mkdir(parents=True, exist_ok=True)
        _alpaca_cache_file().write_text(json.dumps({
            "timestamp": time.time(),
            "assets": assets,
        }))
    except Exception:
        logger.warning("Failed to save Alpaca universe cache")


def _fetch_alpaca_universe(api_key: str, api_secret: str, paper: bool = True) -> list[dict]:
    """Fetch all active, tradeable US equity assets from Alpaca.

    Returns a list of dicts with keys: symbol, exchange, name, tradable,
    shortable, fractionable.
    Raises ImportError if alpaca-py is not installed.
    """
    from alpaca.trading.client import TradingClient  # type: ignore[import]
    from alpaca.trading.enums import AssetClass, AssetStatus  # type: ignore[import]
    from alpaca.trading.requests import GetAssetsRequest  # type: ignore[import]

    # Raw assets tolerate new exchange names before alpaca-py's enum is updated.
    client = TradingClient(api_key, api_secret, paper=paper, raw_data=True)
    request = GetAssetsRequest(
        status=AssetStatus.ACTIVE,
        asset_class=AssetClass.US_EQUITY,
    )
    raw_assets = client.get_all_assets(request)
    if not isinstance(raw_assets, list):
        raise TypeError("Invalid broker asset list")

    assets = []
    for asset in raw_assets:
        if not isinstance(asset, dict):
            raise TypeError("Invalid broker asset record")
        symbol, status = asset.get("symbol"), asset.get("status")
        tradable = asset.get("tradable")
        if (not isinstance(symbol, str) or not symbol.strip()
                or not isinstance(status, str) or not status
                or not isinstance(tradable, bool)):
            raise ValueError("Invalid broker asset eligibility")
        if status != "active" or not tradable:
            continue
        exchange, name = asset.get("exchange", ""), asset.get("name")
        name = "" if name is None else name
        shortable, fractionable = asset.get("shortable", False), asset.get("fractionable", False)
        if (not isinstance(exchange, str) or not isinstance(name, str)
                or not isinstance(shortable, bool) or not isinstance(fractionable, bool)):
            raise TypeError("Invalid broker asset fields")
        assets.append({
            "symbol": symbol,
            "status": status,
            "exchange": exchange,
            "name": name,
            "tradable": True,
            "shortable": shortable,
            "fractionable": fractionable,
        })

    logger.info(
        "Alpaca universe: %d active tradeable US equities fetched",
        len(assets),
    )
    return assets


def fetch_alpaca_universe(
    api_key: str,
    api_secret: str,
    paper: bool = True,
) -> list[dict]:
    """Return full list of active Alpaca US equities (with exchange info).

    Tries 24-hour cache first, then live API. On any error returns empty list.
    Each item: {symbol, exchange, name, tradable, shortable, fractionable}.
    """
    cached = _load_alpaca_cache()
    if cached is not None:
        logger.info("Alpaca universe loaded from cache: %d assets", len(cached))
        return cached

    try:
        assets = _fetch_alpaca_universe(api_key, api_secret, paper)
        _save_alpaca_cache(assets)
        return assets
    except ImportError:
        logger.warning(
            "alpaca-py not installed — cannot fetch Alpaca universe. "
            "Install with: pip install alpaca-py"
        )
        return []
    except Exception:
        logger.warning("Failed to fetch Alpaca universe", exc_info=True)
        return []


def _filter_by_exchange(
    assets: list[dict],
    exchanges: list[str] | None,
) -> list[str]:
    """Filter Alpaca asset dicts by exchange and return symbol strings only.

    If *exchanges* is None, defaults to NASDAQ, NYSE, AMEX, ARCA (excludes OTC).
    """
    allowed = set(exchanges if exchanges is not None else _DEFAULT_EXCHANGES)
    filtered = [a["symbol"] for a in assets if a.get("exchange", "") in allowed]
    logger.info(
        "Alpaca universe: %d assets after exchange filter (%s)",
        len(filtered),
        ", ".join(sorted(allowed)),
    )
    return filtered


def fetch_universe() -> tuple[list[str], list[str]]:
    """Fetch S&P 500 + NASDAQ 100 symbols.

    Returns (sp500, nasdaq100) lists. Uses 24-hour cache.
    Falls back to hardcoded list on failure.
    """
    # Try cache first
    cached = _load_cache()
    if cached:
        sp500 = cached.get("sp500", [])
        nasdaq100 = cached.get("nasdaq100", [])
        if sp500:
            logger.info(
                "Universe loaded from cache: %d S&P 500, %d NASDAQ 100",
                len(sp500), len(nasdaq100),
            )
            return sp500, nasdaq100

    # Fetch fresh
    try:
        sp500 = _fetch_sp500()
        nasdaq100 = _fetch_nasdaq100()
        _save_cache(sp500, nasdaq100)
        logger.info(
            "Universe fetched: %d S&P 500, %d NASDAQ 100",
            len(sp500), len(nasdaq100),
        )
        return sp500, nasdaq100
    except Exception:
        logger.exception("Failed to fetch universe, using fallback")
        return _FALLBACK_SYMBOLS, []


# Duplicate share classes — keep the value (preferred ticker), drop the key.
# Same company with multiple listings should only appear once in the universe.
_DUPLICATE_CLASSES: dict[str, str] = {
    "GOOG": "GOOGL",    # Alphabet: keep GOOGL (Class A), drop GOOG (Class C)
    "BRK.A": "BRK.B",   # Berkshire: keep BRK.B (affordable), drop BRK.A
    "BRK-A": "BRK-B",   # Berkshire (Yahoo format with dash)
}


def _deduplicate(symbols: list[str]) -> list[str]:
    """Remove duplicate share classes, keeping the preferred ticker."""
    return [s for s in symbols if s not in _DUPLICATE_CLASSES]


def split_halal_universe(holdings: list[tuple[str, float]]) -> tuple[list[str], list[str]]:
    """Split certified holdings by descending weight, keeping preferred shares."""
    if not holdings:
        logger.error("Certified SPUS holdings unavailable; stock universe is empty")
        return [], []
    ranked = [symbol for symbol, _ in sorted(holdings, key=lambda item: item[1], reverse=True)]
    symbols = _deduplicate(ranked)
    return symbols[:50], symbols[50:]


def get_combined_universe(
    alpaca_api_key: str | None = None,
    alpaca_api_secret: str | None = None,
    alpaca_paper: bool = True,
) -> tuple[list[str], list[str]]:
    """Return the top 50 SPUS equities and remaining equities, ordered by weight.

    Legacy Alpaca arguments remain accepted for compatibility; this path only
    reads certified holdings and never fetches Wikipedia or Alpaca assets.
    """
    return split_halal_universe(fetch_halal_list(_data_dir(), DEFAULT_HALAL_LIST_URL))


def get_extended_universe(
    alpaca_api_key: str,
    alpaca_api_secret: str,
    alpaca_paper: bool = True,
    exchanges: list[str] | None = None,
) -> list[str]:
    """Return the full Alpaca tradeable US equity universe as a symbol list.

    This is the broad ~10 K+ stock pool suitable for pre-scan filtering.
    Exchange filter defaults to NASDAQ, NYSE, AMEX, ARCA (OTC excluded).

    Returns an empty list if alpaca-py is not installed or credentials are
    invalid — callers should treat an empty result as "not available".
    """
    assets = fetch_alpaca_universe(alpaca_api_key, alpaca_api_secret, alpaca_paper)
    if not assets:
        return []
    symbols = _filter_by_exchange(assets, exchanges)
    logger.info(
        "Alpaca universe: %d active tradeable US equities (%d after exchange filter)",
        len(assets),
        len(symbols),
    )
    return sorted(symbols)
