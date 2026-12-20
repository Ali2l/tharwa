"""Cached SEC company facts for point-in-time ROE and Hunting company numbers."""
from __future__ import annotations

import asyncio
import base64
import gzip
import json
import logging
import math
import os
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path

import requests

_REVENUE = (
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "SalesRevenueNet",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
)
_DILUTED_SHARES = ("WeightedAverageNumberOfDilutedSharesOutstanding",)
_NET_INCOME = ("NetIncomeLoss", "ProfitLoss")
_EQUITY = (
    "StockholdersEquity",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
)
_HTTP_LOCK = threading.Lock()
_LAST_REQUEST = 0.0
_DAY = timedelta(days=1)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RoeResult:
    symbol: str
    roe: float | None
    period_end: date | None
    filed: date | None
    reason: str


@dataclass(frozen=True)
class CompanyNumbers:
    symbol: str
    sales_ttm: float | None
    sales_growth: float | None
    profit_ttm: float | None
    profit_margin: float | None
    diluted_shares: float | None
    shares_filed: date | None
    period_end: date | None
    filed: date | None
    reason: str


@dataclass(frozen=True)
class _Fact:
    start: date | None
    end: date
    value: float
    filed: date


def _first_filed(
    facts: dict, concepts: tuple[str, ...], as_of: date, *, instant: bool = False, unit: str = "USD",
) -> list[_Fact]:
    """First filing per concept/period, then concept priority for each period."""
    selected = {}
    taxonomy = facts.get("facts", {}).get("us-gaap", {})
    for concept in concepts:
        first = {}
        for row in taxonomy.get(concept, {}).get("units", {}).get(unit, []):
            try:
                end = date.fromisoformat(row["end"])
                filed = date.fromisoformat(row["filed"])
                start = None if instant else date.fromisoformat(row["start"])
                value = float(row["val"])
            except (KeyError, TypeError, ValueError):
                continue
            if filed >= as_of or end >= as_of or not math.isfinite(value):
                continue
            if instant and "start" in row:
                continue
            key = (start, end)
            if key not in first or filed < first[key].filed:
                first[key] = _Fact(start, end, value, filed)
        for key, fact in first.items():
            selected.setdefault(key, fact)
    return list(selected.values())


def _kind(fact: _Fact) -> str | None:
    days = (fact.end - fact.start).days + 1
    for kind, low, high in (("Q", 80, 100), ("H", 170, 195),
                            ("9M", 260, 285), ("FY", 350, 380)):
        if low <= days <= high:
            return kind
    return None


def _ttm(facts: list[_Fact]) -> list[_Fact]:
    """Port the research fiscal windows, YTD differences and quarter chaining."""
    by_kind = defaultdict(list)
    by_start = defaultdict(list)
    for fact in facts:
        kind = _kind(fact)
        if kind:
            by_kind[kind].append(fact)
            by_start[fact.start].append(fact)
    quarters: dict[date, tuple[_Fact, bool]] = {}

    def put(fact: _Fact, direct: bool) -> None:
        for end, (previous, was_direct) in list(quarters.items()):
            if abs((end - fact.end).days) <= 3:
                if (fact.filed, not direct) < (previous.filed, not was_direct):
                    del quarters[end]
                    break
                return
        quarters[fact.end] = (fact, direct)

    for fact in by_kind["Q"]:
        put(fact, True)
    for fact in by_kind["H"] + by_kind["9M"] + by_kind["FY"]:
        previous = [
            row for start, rows in by_start.items()
            if abs((start - fact.start).days) <= 3
            for row in rows if 80 <= (fact.end - row.end).days <= 100
        ]
        if previous:
            prior = min(previous, key=lambda row: row.filed)
            put(_Fact(prior.end + _DAY, fact.end, fact.value - prior.value,
                      max(fact.filed, prior.filed)), False)

    annual = {fact.end: fact for fact in by_kind["FY"]}
    result = dict(annual)
    discrete = sorted((row for row, _ in quarters.values()), key=lambda row: row.end)
    for fact in discrete:
        # At a fiscal year end the annual fact is authoritative.
        if any(abs((end - fact.end).days) <= 6 for end in annual):
            continue
        chain = [fact]
        for _ in range(3):
            target = chain[-1].start - _DAY
            prior = min(discrete, key=lambda row: abs((row.end - target).days))
            if abs((prior.end - target).days) > 6:
                break
            chain.append(prior)
        if len(chain) == 4:
            result[fact.end] = _Fact(
                chain[-1].start, fact.end,
                sum(row.value for row in chain), max(row.filed for row in chain),
            )
    return list(result.values())


def roe_from_companyfacts(facts: dict, as_of: date, max_age_days: int) -> RoeResult:
    """ROE known strictly before ``as_of``, without later restatements.

    ``period_end`` is the TTM income end; ``filed`` is the latest filing needed
    for both income and equity. SEC payloads have no ticker, so ``symbol`` is
    empty unless supplied in the dict; the fetching wrapper sets it explicitly.
    """
    symbol = facts.get("symbol", "")
    incomes = _ttm(_first_filed(facts, _NET_INCOME, as_of))
    equities = _first_filed(facts, _EQUITY, as_of, instant=True)
    if not incomes or not equities:
        return RoeResult(symbol, None, None, None, "no_facts")
    income = max(incomes, key=lambda row: row.end)
    equity = max(equities, key=lambda row: row.end)
    filed = max(income.filed, equity.filed)
    reason = "ok"
    value = None
    if any((as_of - row.end).days > max_age_days for row in (income, equity)):
        reason = "stale"
    elif equity.value <= 0:
        reason = "nonpositive_equity"
    else:
        value = income.value / equity.value
    return RoeResult(symbol, value, income.end, filed, reason)


def company_numbers_from_companyfacts(
    facts: dict, as_of: date, max_age_days: int = 200,
) -> CompanyNumbers:
    """Trailing sales and net income in USD, fractional changes and diluted shares."""
    sales_history = _ttm(_first_filed(facts, _REVENUE, as_of))
    profit_history = _ttm(_first_filed(facts, _NET_INCOME, as_of))

    def latest_fresh(history: list[_Fact]) -> _Fact | None:
        latest = max(history, key=lambda row: row.end, default=None)
        if (latest is not None and (as_of - latest.end).days <= max_age_days
                and math.isfinite(latest.value)):
            return latest
        return None

    sales = latest_fresh(sales_history)
    profit = latest_fresh(profit_history)
    used = [row for row in (sales, profit) if row is not None]
    period_end = max((row.end for row in used), default=None)
    reason = "ok" if used else ("stale" if sales_history or profit_history else "no_facts")

    growth = margin = None
    if sales is not None:
        target = sales.end - timedelta(days=365)
        prior = min(sales_history, key=lambda row: abs((row.end - target).days))
        if abs((prior.end - target).days) <= 10 and prior.value > 0 and math.isfinite(prior.value):
            change = sales.value / prior.value - 1
            if math.isfinite(change):
                growth = change
                used.append(prior)
        if profit is not None and abs((profit.end - sales.end).days) <= 6 and sales.value > 0:
            ratio = profit.value / sales.value
            if math.isfinite(ratio):
                margin = ratio

    share_facts = _first_filed(facts, _DILUTED_SHARES, as_of, unit="shares")
    # At the same end date the latest start gives the shortest reported period.
    shares = max((row for row in share_facts if row.value > 0 and _kind(row) is not None),
                 key=lambda row: (row.end, row.start), default=None)
    if shares is not None and (as_of - shares.end).days <= max_age_days:
        used.append(shares)
    else:
        shares = None

    return CompanyNumbers(
        symbol=facts.get("symbol", ""),
        sales_ttm=sales.value if sales else None, sales_growth=growth,
        profit_ttm=profit.value if profit else None, profit_margin=margin,
        diluted_shares=shares.value if shares else None, shares_filed=shares.filed if shares else None,
        period_end=period_end,
        filed=max((row.filed for row in used), default=None), reason=reason,
    )


class _FetchError(Exception):
    pass


class SecFundamentals:
    def __init__(
        self, cache_dir: Path, user_agent: str, max_age_days: int = 460, *,
        cik_fallbacks: dict[str, int] | None = None,
    ) -> None:
        self._cache_dir = Path(cache_dir)
        self._user_agent = user_agent
        self._max_age_days = max_age_days
        self._cik_fallbacks = {
            symbol.upper().replace(".", "-"): cik
            for symbol, cik in (cik_fallbacks or {}).items()
        }

    def _fetch(self, url: str) -> tuple[int, bytes]:
        global _LAST_REQUEST
        # Shared across instances; serialize request starts at <= 4 per second.
        with _HTTP_LOCK:
            delay = _LAST_REQUEST + 0.25 - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            _LAST_REQUEST = time.monotonic()
            response = requests.get(
                url,
                headers={"User-Agent": self._user_agent, "Accept-Encoding": "gzip, deflate"},
                timeout=30,
            )
            return response.status_code, response.content

    def _cached_json(self, url: str, relative: str, ttl_days: int) -> dict | None:
        path = self._cache_dir / (relative + ".gz")
        cached = None
        try:
            if time.time() - path.stat().st_mtime < ttl_days * 86400:
                with gzip.open(path, "rt", encoding="utf-8") as stream:
                    cached = json.load(stream)
                status = int(cached["status"])
                body = base64.b64decode(cached["body"], validate=True)
        except (OSError, ValueError, KeyError, TypeError, EOFError):
            cached = None
        if cached is None:
            status, body = self._fetch(url)
            path.parent.mkdir(parents=True, exist_ok=True)
            cached = {"status": status, "body": base64.b64encode(body).decode("ascii")}
            # Atomic replacement prevents concurrent readers seeing half a gzip.
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                    temporary = Path(stream.name)
                    with gzip.GzipFile(fileobj=stream, mode="wb") as compressed:
                        compressed.write(json.dumps(cached).encode("utf-8"))
                os.replace(temporary, path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        if status == 404:
            return None
        if status != 200:
            raise _FetchError(f"SEC returned HTTP {status}")
        data = json.loads(body)
        if not isinstance(data, dict):
            raise _FetchError("SEC response is not a JSON object")
        return data

    async def roe(self, symbols: list[str], as_of: date) -> dict[str, RoeResult]:
        # Includes disk access, blocking HTTP and throttling in the worker thread.
        return await asyncio.to_thread(self._roe, symbols, as_of)

    def _roe(self, symbols: list[str], as_of: date) -> dict[str, RoeResult]:
        def missing(symbol: str, reason: str) -> RoeResult:
            return RoeResult(symbol, None, None, None, reason)

        return self._by_symbol(
            symbols, lambda facts: roe_from_companyfacts(facts, as_of, self._max_age_days), missing,
        )

    async def company_numbers(self, symbols: list[str], as_of: date) -> dict[str, CompanyNumbers]:
        return await asyncio.to_thread(self._company_numbers, symbols, as_of)

    def _company_numbers(self, symbols: list[str], as_of: date) -> dict[str, CompanyNumbers]:
        def missing(symbol: str, reason: str) -> CompanyNumbers:
            return CompanyNumbers(symbol, None, None, None, None, None, None, None, None, reason)

        return self._by_symbol(
            symbols, lambda facts: company_numbers_from_companyfacts(facts, as_of), missing,
        )

    def _by_symbol[Result: (RoeResult, CompanyNumbers)](
        self, symbols: list[str], compute: Callable[[dict], Result],
        missing: Callable[[str, str], Result],
    ) -> dict[str, Result]:
        """Read one company at a time, sharing the cache and CIK fallback rules."""
        if not symbols:
            return {}

        def for_cik(symbol: str, cik: int) -> Result:
            facts = self._cached_json(
                f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json",
                f"companyfacts/CIK{cik:010d}.json", 1,
            )
            return replace(compute(facts), symbol=symbol) if facts else missing(symbol, "no_facts")

        try:
            tickers = self._cached_json(
                "https://www.sec.gov/files/company_tickers.json", "company_tickers.json", 7
            )
            if tickers is None:
                raise _FetchError("SEC ticker lookup unavailable")
            lookup = {row["ticker"].upper().replace(".", "-"): int(row["cik_str"])
                      for row in tickers.values()}
        except Exception:
            logger.exception("SEC ticker lookup failed")
            return {symbol: missing(symbol, "fetch_error") for symbol in symbols}
        results = {}
        for symbol in symbols:
            cik = lookup.get(symbol.upper().replace(".", "-"))
            if cik is None:
                results[symbol] = missing(symbol, "no_cik")
                continue
            try:
                results[symbol] = for_cik(symbol, cik)
            except Exception:
                logger.exception("SEC fundamentals fetch failed for %s", symbol)
                results[symbol] = missing(symbol, "fetch_error")
            fallback_cik = self._cik_fallbacks.get(symbol.upper().replace(".", "-"))
            if (
                fallback_cik is not None and fallback_cik != cik
                and results[symbol].reason in {"no_facts", "stale"}
            ):
                try:
                    fallback = for_cik(symbol, fallback_cik)
                    if fallback.reason == "ok":
                        results[symbol] = fallback
                except Exception:
                    # A fallback failure must preserve the primary reason/result.
                    logger.exception("SEC fallback fundamentals fetch failed for %s", symbol)
        return results
