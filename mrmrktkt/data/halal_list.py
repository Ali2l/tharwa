"""Certified stock allowlist from SPUS holdings, with a bounded CSV cache."""

import csv
import logging
import math
import re
import tempfile
import time
from io import StringIO
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

DEFAULT_HALAL_LIST_URL = (
    "https://www.sp-funds.com/wp-content/uploads/data/TidalFG_Holdings_SPUS.csv"
)
_CACHE_FILENAME = ".halal_list_spus.csv"
_TICKER = re.compile(r"[A-Z]{1,5}(?:[.-][A-Z]{1,2})?")
_CUSIP = re.compile(r"[A-Z0-9]{9}")
_NON_EQUITY_NAME = re.compile(r"\b(?:cash|money\s*market|cvr)\b", re.IGNORECASE)


def _parse_holdings(contents: str) -> list[tuple[str, float]]:
    """Extract weighted equities, excluding cash, money markets and placeholders.

    Require a 1–5 letter ticker (optional 1–2 letter share-class suffix), a
    nine-character alphanumeric CUSIP, positive finite price and weight, and no
    cash/money-market/CVR label or five-letter money-market ticker ending XX.
    Normalize share-class dots to Yahoo's dashes.
    """
    holdings: dict[str, float] = {}
    for row in csv.DictReader(StringIO(contents.lstrip("\ufeff"))):
        ticker = (row.get("StockTicker") or "").strip().upper()
        cusip = (row.get("CUSIP") or "").strip().upper()
        name = row.get("SecurityName") or ""
        if not _TICKER.fullmatch(ticker) or not _CUSIP.fullmatch(cusip):
            continue
        if (
            _NON_EQUITY_NAME.search(name)
            or ticker in {"CASH", "USD"}
            or (len(ticker) == 5 and ticker.endswith("XX"))
        ):
            continue
        try:
            weight = float((row.get("Weightings") or "").strip().removesuffix("%"))
            price = float(row.get("Price") or "")
        except ValueError:
            continue
        if not all(math.isfinite(value) and value > 0 for value in (weight, price)):
            continue
        ticker = ticker.replace(".", "-")
        if ticker in holdings:
            raise ValueError(f"Duplicate SPUS holding: {ticker}")
        holdings[ticker] = weight
    return sorted(holdings.items(), key=lambda item: item[1], reverse=True)


def _validated_holdings(contents: str) -> list[tuple[str, float]]:
    holdings = _parse_holdings(contents)
    total_weight = sum(weight for _, weight in holdings)
    if len(holdings) < 100 or not 90 <= total_weight <= 101:
        raise ValueError(
            f"Invalid SPUS holdings: {len(holdings)} equities, {total_weight:.2f}% weight"
        )
    return holdings


def _save_cache(cache_file: Path, contents: str) -> None:
    """Replace the CSV only after a complete, validated download."""
    temporary_file = None
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=cache_file.parent, delete=False,
        ) as stream:
            temporary_file = Path(stream.name)
            stream.write(contents)
        temporary_file.replace(cache_file)
    except OSError:
        logger.warning("Failed to save certified SPUS holdings cache", exc_info=True)
    finally:
        if temporary_file is not None:
            try:
                temporary_file.unlink(missing_ok=True)
            except OSError:
                logger.warning("Failed to remove temporary SPUS cache file", exc_info=True)


def fetch_halal_list(
    cache_dir: Path | str,
    url: str = DEFAULT_HALAL_LIST_URL,
    max_age_days: int = 7,
    hard_max_age_days: int = 30,
) -> list[tuple[str, float]]:
    """Return SPUS equities by descending weight; fail closed without usable data.

    Fresh, validated CSVs avoid network access. Failed downloads may reuse a
    validated cache through the hard age limit without extending its lifetime.
    """
    cache_file = Path(cache_dir) / _CACHE_FILENAME
    cached: list[tuple[str, float]] = []
    cache_age_days = float("inf")
    try:
        cache_age_days = (time.time() - cache_file.stat().st_mtime) / 86400
        if cache_age_days <= hard_max_age_days:
            cached = _validated_holdings(cache_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError, ValueError, csv.Error):
        logger.warning("Unable to use certified SPUS holdings cache", exc_info=True)
    if cached and cache_age_days < max_age_days:
        return cached

    try:
        response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        response.raise_for_status()
        holdings = _validated_holdings(response.text)
    except (requests.RequestException, ValueError, csv.Error):
        logger.warning("Failed to refresh certified SPUS holdings", exc_info=True)
    else:
        _save_cache(cache_file, response.text)
        return holdings

    if cached:
        logger.warning("Using certified SPUS holdings cache aged %.1f days", cache_age_days)
        return cached
    logger.error("No usable certified SPUS holdings; all stock buys are blocked")
    return []
