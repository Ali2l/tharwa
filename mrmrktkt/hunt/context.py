"""Read-only market context for the hunt judge; only unavailable prices abort.

Average daily traded value ranks the 100 largest stock-list members. Daily returns are fractions,
sector returns are equal-weight over available members, and up/down lists contain
strictly positive/negative returns. Cache lifetimes are per symbol, in UTC.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from html.parser import HTMLParser
from itertools import zip_longest
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd
from sqlalchemy import select

from mrmrktkt.core.config import HuntSleeveConfig
from mrmrktkt.core.scheduler import ET, is_trading_day
from mrmrktkt.data.alpaca_bars import AlpacaDailyBars, DailyBarFrames
from mrmrktkt.data.stock_list import BROKER_ASSET_NOTES, STOCK_LIST_UNAVAILABLE_NOTES
from mrmrktkt.data.universes import STOCK_INDEX_NOTES
from mrmrktkt.hunt.charts import _period_return, _rounded, _valid_tail
from mrmrktkt.hunt.store import ThesisRecord, ThesisStore, thesis_gain_state
from mrmrktkt.sleeves.ledger import SLEEVE_HOLD, SLEEVE_HUNT, SleeveLedger
from mrmrktkt.storage.models import Sleeve, SleevePosition

_SECTORS = frozenset({
    "Basic Materials", "Communication Services", "Consumer Cyclical", "Consumer Defensive",
    "Energy", "Financial Services", "Healthcare", "Industrials", "Real Estate", "Technology",
    "Utilities", "Other",
})
_CLOSED_UNAVAILABLE = "Thesis store unavailable; closed idea record omitted."
_TODAY_UNAVAILABLE = "Today's intraday prices unavailable; 1-day figures are the last completed day."
_TODAY_SOURCE = "IEX latest trades"
_TRUSTED_NOTES = frozenset({
    *STOCK_INDEX_NOTES,
    *BROKER_ASSET_NOTES,
    *STOCK_LIST_UNAVAILABLE_NOTES,
    "Stock list unavailable or empty; no eligible symbols.",
    "Stock list unavailable; no eligible symbols.",
    "Chart UT Bot uses close-only candles (O=H=L=C).",
    "Sectors unavailable; sector moves omitted.",
    "Some sectors unavailable or unspecified; labelled Other.",
    "Earnings source unavailable; upcoming earnings omitted.",
    "Some earnings dates unavailable or unpublished.",
    "News unavailable or empty; no headlines returned.",
    "News source unavailable; headlines omitted.",
    "Alpaca news source unavailable; available headlines retained.",
    "Target-reached ideas require renew with a written reason and a higher expected gain, or a closing verdict. Keep or trigger_not_yet sells only stocks that reached the target after a successful analyst run.",
    "Sleeve ledger unavailable; capital context omitted.",
    "Thesis store unavailable; open thesis context omitted.",
    _CLOSED_UNAVAILABLE,
    _TODAY_UNAVAILABLE,
    "Free slots use the default maximum of 8 open theses; configured limits are enforced by execution.",
    *(f"{kind} cache {message}." for kind in ("Sectors", "Earnings")
      for message in ("unavailable or corrupt; refreshing", "could not be saved")),
})


def valid_symbol(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9]{0,9}(?:[.-][A-Z0-9]{1,4})?", value) is not None


def _sector(value: object) -> str:
    return value if isinstance(value, str) and value in _SECTORS else "Other"


def _number(value: object) -> int | float | None:
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _minute(value: datetime | str) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return _utc(value).isoformat(timespec="minutes")


def _iso_date(value: str) -> str | None:
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


def _short(value: str, words: int) -> str:
    parts = value.split()
    return " ".join(parts[:words]) + (" …" if len(parts) > words else "")


class _SummaryText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"br", "p", "div", "li"}:
            self.parts.append(" ")

    def handle_data(self, data):
        self.parts.append(data)


def _summary(snippet: str, title_key: str) -> str:
    if not snippet:
        return ""
    parser = _SummaryText()
    try:
        parser.feed(snippet)
        parser.close()
    except (AssertionError, ValueError):
        return ""
    text = " ".join("".join(parser.parts).split())
    return "" if unicodedata.normalize("NFKC", text).casefold() == title_key else text


def _article_url(url: str) -> str:
    if not url or len(url) > 250 or re.search(r"[\s\x00-\x1f\x7f]", url):
        return ""
    try:
        parsed = urlsplit(url)
        return url if parsed.scheme in {"http", "https"} and parsed.hostname else ""
    except ValueError:
        return ""


def prompt_json(value: object) -> str:
    """Encode data without allowing embedded text to create prompt delimiters."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).replace("&", "\\u0026").replace("<", "\\u003c").replace(
                          ">", "\\u003e")


def _trusted_closed_thesis(item: dict) -> dict:
    entry = {"id": item["id"]}
    for key, allowed in (("kind", ("enter_now", "wait_for_trigger")),
                         ("conviction", ("low", "medium", "high"))):
        if item.get(key) in allowed:
            entry[key] = item[key]
    for key in ("expected_gain_pct", "days_held", "return_pct", "benchmark_return_pct", "excess_pts"):
        if (value := _number(item.get(key))) is not None:
            entry[key] = value
    if type(item.get("bought")) is bool:
        entry["bought"] = item["bought"]
    if closed_on := _iso_date(item.get("closed_on")):
        entry["closed_on"] = closed_on
    if "scenario_happened" in item:
        happened = item["scenario_happened"]
        entry["scenario_happened"] = happened if type(happened) is bool else None
    if isinstance(item.get("picks"), list):
        picks = []
        for pick in item["picks"]:
            if not isinstance(pick, dict) or not valid_symbol(pick.get("symbol")):
                continue
            gain = {"symbol": pick["symbol"]}
            for key in ("highest_gain_pct", "close_gain_pct"):
                value = _number(pick.get(key))
                gain[key] = round(value, 2) if value is not None else None
            picks.append(gain)
        entry["picks"] = sorted(picks, key=lambda pick: pick["symbol"])
    return entry


def _closed_thesis(record: ThesisRecord) -> dict:
    proposal, score = record.proposal, record.score
    item = {"id": record.id, "kind": proposal.get("kind"), "conviction": proposal.get("conviction"),
            "expected_gain_pct": proposal.get("expected_gain_pct"), "bought": record.opened_at is not None}
    if record.closed_at is not None:
        item["closed_on"] = _utc(record.closed_at).astimezone(ET).date().isoformat()
    if isinstance(score, dict):
        item.update(days_held=score.get("days_held"), scenario_happened=score.get("scenario_happened"),
                    picks=score.get("position_gains") or [])
        for source, key in (("return", "return_pct"), ("benchmark_return", "benchmark_return_pct"),
                            ("excess", "excess_pts")):
            if (value := _number(score.get(source))) is not None:
                item[key] = round(value * 100, 2)
    return {**_trusted_closed_thesis(item), "title": proposal.get("title")}


def _track_record(records: list[ThesisRecord]) -> dict:
    returns, excesses = [], []
    reached = 0
    for record in records:
        score = record.score
        if not isinstance(score, dict):
            continue
        actual, excess = _number(score.get("return")), _number(score.get("excess"))
        if actual is None or excess is None:
            continue
        returns.append(actual)
        excesses.append(excess)
        target = _number(record.proposal.get("expected_gain_pct"))
        if target is not None and any(
            isinstance(pick, dict) and (peak := _number(pick.get("highest_gain_pct"))) is not None
            and peak >= target for pick in score.get("position_gains") or []
        ):
            reached += 1
    result = {"closed": len(records), "never_bought": sum(row.opened_at is None for row in records),
              "scored": len(returns)}
    if returns:
        result.update(mean_return_pct=round(math.fsum(returns) / len(returns) * 100, 2),
                      mean_excess_pts=round(math.fsum(excesses) / len(excesses) * 100, 2),
                      beat_benchmark=sum(value > 0 for value in excesses), reached_expected_gain=reached)
    return result


def _movers(available: list[tuple[str, float]], sectors: dict, period: str) -> dict:
    movers = {}
    for direction, sign in (("up", 1), ("down", -1)):
        ordered = sorted(((symbol, ret) for symbol, ret in available if ret * sign > 0),
                         key=lambda item: (-sign * item[1], item[0]))[:10]
        movers[f"{direction}_{period}"] = [
            {"symbol": symbol, "ret": _rounded(ret), "sector": sectors.get(symbol, "Unknown")}
            for symbol, ret in ordered
        ]
    return movers


def _trusted_movers(movers: dict, allowed: set[str]) -> dict:
    return {key: sorted(({
        "symbol": item["symbol"], "ret": _number(item.get("ret")),
        "sector": _sector(item.get("sector")),
    } for item in movers[key] if isinstance(item, dict) and valid_symbol(item.get("symbol"))
        and _number(item.get("ret")) is not None), key=lambda item: (
        -item["ret"] if key.startswith("up_") else item["ret"], item["symbol"],
    )) for key in sorted(allowed) if isinstance(movers.get(key), list)}


def _trusted_today(today: dict) -> dict:
    result = {}
    if isinstance(today.get("as_of"), (str, datetime)):
        try:
            result["as_of"] = _minute(today["as_of"])
        except (ValueError, OverflowError):
            pass
    if today.get("source") == _TODAY_SOURCE:
        result["source"] = _TODAY_SOURCE
    for key in ("priced", "of"):
        if (value := _number(today.get(key))) is not None:
            result[key] = value
    for key in ("index_moves", "open_thesis_picks"):
        if isinstance(today.get(key), dict):
            result[key] = {symbol: _number(value) for symbol, value in today[key].items()
                           if valid_symbol(symbol) and _number(value) is not None}
    if isinstance(today.get("sector_moves"), list):
        result["sector_moves"] = sorted(({
            "sector": _sector(item.get("sector")), "n": _number(item.get("n")),
            "ret_today": _number(item.get("ret_today")),
        } for item in today["sector_moves"] if isinstance(item, dict)), key=lambda item: item["sector"])
    if isinstance(today.get("movers"), dict):
        result["movers"] = _trusted_movers(today["movers"], {"up_today", "down_today"})
    return result


@dataclass
class MarketContext:
    as_of: datetime
    stock_symbols: list[str]
    index_moves: dict[str, dict]
    sector_moves: list[dict]
    movers: dict[str, list[dict]]
    earnings_soon: list[dict]
    headlines: list[dict]
    open_theses: list[dict]
    sleeve: dict
    notes: list[str] = field(default_factory=list)
    closed_theses: list[dict] = field(default_factory=list)
    track_record: dict = field(default_factory=dict)
    last_close_date: str = ""
    today: dict = field(default_factory=dict)

    def stored_thesis_text_for_prompt(self) -> dict[str, dict]:
        """Earlier model writing remains evidence, even when read back from our DB."""
        fields = ("title", "story", "scenario", "scenarios", "trigger", "proven_wrong_if")
        return {str(item["id"]): {key: item[key] for key in fields if key in item}
                for item in sorted(self.open_theses, key=lambda item: item["id"])
                if type(item.get("id")) is int}

    def closed_thesis_titles_for_prompt(self) -> dict[str, str]:
        titles = {item["id"]: _short(item["title"], 20) for item in self.closed_theses
                  if type(item.get("id")) is int and isinstance(item.get("title"), str)}
        return {str(key): titles[key] for key in sorted(titles)}

    def headlines_for_prompt(self) -> list[dict]:
        """Return bounded, deterministic news data separately from computed context."""
        headlines = []
        for item in self.headlines:
            headline = {"published": _minute(item["published"]), "title": _short(item["title"], 45),
                        "source": _short(item["source"], 10), "symbols": sorted(set(item["symbols"]))}
            if item.get("summary"):
                headline["summary"] = _short(item["summary"], 60)
            if item.get("url"):
                headline["url"] = item["url"]
            headlines.append(headline)
        headlines.sort(key=lambda item: (
            item["published"], item["title"], item["source"], item["symbols"],
        ))
        headlines.sort(key=lambda item: item["published"], reverse=True)
        return headlines[:60]

    def to_trusted_prompt(self, *, include_account: bool = True) -> str:
        """Project only typed computed state and fixed enumerations into trusted data."""
        returns = ("ret_1d", "ret_5d", "ret_21d")
        gain_fields = ("highest_gain_pct", "current_gain_pct", "close_gain_pct")
        if include_account:
            gain_fields += ("quantity",)
        theses = []
        for item in self.open_theses:
            if type(item.get("id")) is not int:
                continue
            entry = {"id": item["id"], "picks": sorted(
                ({"symbol": pick["symbol"]} for pick in item.get("picks", [])
                 if valid_symbol(pick.get("symbol"))), key=lambda pick: pick["symbol"],
            )}
            for key, allowed in (("kind", {"enter_now", "wait_for_trigger"}),
                                 ("status", {"waiting", "pending_entry", "open", "closing"})):
                if item.get(key) in allowed:
                    entry[key] = item[key]
            for key in ("days_held", "return_so_far", "expected_gain_pct", "max_loss_pct"):
                if key in item:
                    entry[key] = _number(item[key])
            entry["target_reached"] = item.get("target_reached") is True
            entry["target_reached_symbols"] = sorted({
                symbol for symbol in item.get("target_reached_symbols", []) if valid_symbol(symbol)
            })
            entry["position_gains"] = [
                {"symbol": gain["symbol"], **{key: _number(gain.get(key)) for key in gain_fields}}
                for gain in item.get("position_gains", []) if valid_symbol(gain.get("symbol"))
            ]
            theses.append(entry)
        earnings = []
        for item in self.earnings_soon:
            if not valid_symbol(item.get("symbol")):
                continue
            try:
                day = date.fromisoformat(item["date"]).isoformat()
            except (KeyError, TypeError, ValueError):
                continue
            earnings.append({"symbol": item["symbol"], "date": day, "days": _number(item.get("days"))})
        last_close_date = _iso_date(self.last_close_date)
        values = {
            "as_of": _minute(self.as_of),
            **({"last_close_date": last_close_date} if last_close_date else {}),
            "stock_symbols": sorted({symbol for symbol in self.stock_symbols if valid_symbol(symbol)}),
            "index_moves": {symbol: {key: _number(value.get(key)) for key in returns}
                            for symbol, value in self.index_moves.items() if valid_symbol(symbol)},
            **({"today": _trusted_today(self.today)} if self.today else {}),
            "sector_moves": sorted(({
                "sector": _sector(item.get("sector")), "n": _number(item.get("n")),
                **{key: _number(item.get(key)) for key in returns},
            } for item in self.sector_moves), key=lambda item: item["sector"]),
            "movers": _trusted_movers(self.movers, {"up_1d", "down_1d", "up_5d", "down_5d"}),
            "earnings_soon": sorted(earnings, key=lambda item: (item["date"], item["symbol"])),
            "open_theses": sorted(theses, key=lambda item: item["id"]),
            "closed_theses": [_trusted_closed_thesis(item) for item in self.closed_theses
                              if type(item.get("id")) is int],
            "track_record": {key: _number(self.track_record[key]) for key in (
                "closed", "never_bought", "scored", "mean_return_pct", "mean_excess_pts",
                "beat_benchmark", "reached_expected_gain",
            ) if key in self.track_record},
        }
        if include_account:
            values["sleeve"] = {key: _number(self.sleeve[key]) for key in (
                "cash", "value", "total_capital", "open_thesis_count", "free_slots",
            ) if key in self.sleeve}
        values["notes"] = sorted(set(self.notes) & _TRUSTED_NOTES)
        return "\n".join(f"{name}: {prompt_json(value)}" for name, value in values.items())

    def to_prompt(self) -> str:
        """Legacy complete rendering for diagnostics; the judge uses separate sources."""
        return (self.to_trusted_prompt() + "\nheadlines: " + prompt_json(self.headlines_for_prompt())
                + "\nstored_thesis_text: " + prompt_json(self.stored_thesis_text_for_prompt())
                + "\nclosed_thesis_titles: " + prompt_json(self.closed_thesis_titles_for_prompt()))


def research_shortlist(context: MarketContext) -> list[str]:
    """Prioritize existing ideas, near earnings, alternating movers and recent news."""
    listed = {symbol for symbol in context.stock_symbols if valid_symbol(symbol)}
    picks = [pick["symbol"] for thesis in context.open_theses for pick in thesis.get("picks", [])
             if valid_symbol(pick.get("symbol"))]
    candidates = [item.get("symbol") for item in context.earnings_soon
                  if (days := _number(item.get("days"))) is not None and days <= 5]
    groups = [context.movers.get(key, []) for key in ("up_1d", "down_1d", "up_5d", "down_5d")]
    for row in zip_longest(*groups):
        candidates.extend(item.get("symbol") for item in row if item is not None)
    for item in sorted(context.headlines, key=lambda item: _minute(item["published"]), reverse=True):
        candidates.extend(item["symbols"])
    picks.extend(symbol for symbol in candidates if valid_symbol(symbol) and symbol in listed)
    return list(dict.fromkeys(picks))[:30]


class ContextBuilder:
    def __init__(
        self, bars: AlpacaDailyBars, yahoo, news, store: ThesisStore,
        ledger: SleeveLedger, stock_list_provider, cache_dir: Path, *,
        cfg: HuntSleeveConfig | None = None, alpaca_news=None, crypto_value_fn=None,
    ) -> None:
        self.bars, self.yahoo, self.news = bars, yahoo, news
        self.store, self.ledger = store, ledger
        self.stock_list_provider, self.cache_dir = stock_list_provider, Path(cache_dir)
        self.cfg, self.alpaca_news = cfg or HuntSleeveConfig(), alpaca_news
        self.crypto_value_fn = crypto_value_fn
        self.last_bars: DailyBarFrames | None = None
        self._prepared_at, self._prepared = None, None

    async def _prepare_market(self, now: datetime):
        if self._prepared_at == now and self._prepared is not None:
            return self._prepared
        notes = []
        snapshot = await self._ledger_snapshot(notes)
        held = {row.symbol for row in snapshot or []
                if row.name in (SLEEVE_HOLD, SLEEVE_HUNT) and valid_symbol(row.symbol)}
        indexes = {"SPY", "QQQ", self.cfg.benchmark_symbol}
        ranked, bars = await self.stock_list_provider.prepare_with_bars(
            now, extra_symbols=sorted(held | indexes), lookback_days=274,
        )
        if self.stock_list_provider.source_note:
            notes.append(self.stock_list_provider.source_note)
        if broker_asset_note := getattr(self.stock_list_provider, "broker_asset_note", None):
            notes.append(broker_asset_note)
        if unavailable_reason := getattr(self.stock_list_provider, "unavailable_reason", None):
            notes.append(unavailable_reason)
        if not ranked:
            notes.append("Stock list unavailable or empty; no eligible symbols.")
        self._prepared_at = now
        self._prepared = ranked, bars, snapshot, notes, held | indexes
        return self._prepared

    async def stock_list(self, now: datetime | None = None) -> list[tuple[str, float]]:
        """Share this run's filtered list and daily bars with execution/reporting."""
        return (await self._prepare_market(_utc(now or datetime.now(UTC))))[0]

    async def stock_closes(self, now: datetime) -> pd.DataFrame:
        """Reuse the list preparation's completed daily bars for weekly reports."""
        return (await self._prepare_market(_utc(now)))[1].closes

    async def build(self, now: datetime) -> tuple[MarketContext, pd.DataFrame]:
        now = _utc(now)
        weighted, bars, snapshot, prepared_notes, required = await self._prepare_market(now)
        closes = bars.closes
        notes = list(prepared_notes)
        ranked = [symbol for symbol, _ in weighted]
        symbols = sorted(ranked)
        records = await self._open_theses(now, notes)
        closed_theses, track_record = await self._closed_theses(notes)
        indexes = {"SPY", "QQQ", self.cfg.benchmark_symbol}
        requested = sorted(set(symbols) | required)
        if not isinstance(closes, pd.DataFrame) or closes.empty:
            raise ValueError("Market context requires daily prices")
        closes = closes.sort_index()
        last_close_date = closes.index[-1].date()
        prices = {}
        for symbol in requested:
            if symbol not in closes or _valid_tail(closes[symbol]).empty:
                raise ValueError(f"Market context missing latest price for {symbol}")
            prices[symbol] = float(closes[symbol].iloc[-1])
        returns = {
            symbol: {f"ret_{days}d": _period_return(_valid_tail(closes[symbol]), days)
                     for days in (1, 5, 21)}
            for symbol in requested
        }
        sectors = await self._sectors(symbols, now, notes)
        sector_moves = []
        for sector in sorted(set(sectors.values())):
            members = [symbol for symbol in symbols if sectors.get(symbol) == sector]
            entry = {"sector": sector, "n": len(members)}
            for key in ("ret_1d", "ret_5d", "ret_21d"):
                available = [returns[symbol][key] for symbol in members if returns[symbol][key] is not None]
                entry[key] = _rounded(math.fsum(available) / len(available)) if available else None
            sector_moves.append(entry)
        movers = {}
        for days in (1, 5):
            available = [(symbol, returns[symbol][f"ret_{days}d"]) for symbol in symbols
                         if returns[symbol][f"ret_{days}d"] is not None]
            movers.update(_movers(available, sectors, f"{days}d"))
        biggest = sorted((symbol for symbol in symbols if returns[symbol]["ret_1d"] is not None),
                         key=lambda symbol: (-abs(returns[symbol]["ret_1d"]), symbol))[:10]
        earnings = await self._earnings(ranked[:100], now, notes)
        hunting_held = [row.symbol for row in snapshot or []
                        if row.name == SLEEVE_HUNT and valid_symbol(row.symbol) and row.quantity > 0]
        stock_held = {row.symbol for row in snapshot or []
                      if row.name in (SLEEVE_HOLD, SLEEVE_HUNT)
                      and valid_symbol(row.symbol) and row.quantity > 0}
        headlines, today = await asyncio.gather(
            self._headlines(biggest, hunting_held, now, notes,
                            general_symbols=sorted(set(symbols) | stock_held)),
            self._today(now, last_close_date, closes.iloc[-1], symbols, indexes, sectors, records or [], notes),
        )
        crypto_value = None
        if self.crypto_value_fn is not None:
            try:
                crypto_value = await self.crypto_value_fn()
            except Exception:  # noqa: BLE001 - unavailable crypto marks omit only capital context
                crypto_value = None
        sleeve = self._sleeve_context(snapshot, prices, records, notes, crypto_value)
        notes.append("Chart UT Bot uses close-only candles (O=H=L=C).")
        self.last_bars = bars
        return MarketContext(
            as_of=now, last_close_date=last_close_date.isoformat(), stock_symbols=symbols,
            index_moves={symbol: {key: _rounded(value) for key, value in returns[symbol].items()}
                         for symbol in sorted(indexes)},
            today=today, sector_moves=sector_moves, movers=movers, earnings_soon=earnings,
            headlines=headlines, open_theses=records or [], closed_theses=closed_theses,
            track_record=track_record, sleeve=sleeve, notes=sorted(set(notes)),
        ), closes

    async def _today(
        self, now: datetime, last_close_date: date, last_closes: pd.Series, symbols: list[str],
        indexes: set[str], sectors: dict, records: list[dict], notes: list[str],
    ) -> dict:
        eastern = now.astimezone(ET)
        today_et = eastern.date()
        if (not is_trading_day(now) or today_et <= last_close_date or eastern.time() < time(9, 35)
                or not hasattr(self.bars, "latest_trades")):
            return {}
        picks = {pick["symbol"] for record in records for pick in record["picks"]
                 if valid_symbol(pick.get("symbol"))}
        moves = {}
        try:
            trades = await self.bars.latest_trades(sorted(set(symbols) | indexes | picks))
            for symbol, (price, timestamp) in trades.items():
                at = _utc(timestamp).astimezone(ET)
                if at.date() != today_et or at.time() < time(9, 30) or symbol not in last_closes:
                    continue
                close = float(last_closes[symbol])
                if not math.isfinite(close) or close <= 0 or _number(price) is None or price <= 0:
                    continue
                move = price / close - 1
                if math.isfinite(move):
                    moves[symbol] = move
        except Exception:  # noqa: BLE001 - intraday failures leave completed daily data usable
            notes.append(_TODAY_UNAVAILABLE)
            return {}
        available = [(symbol, moves[symbol]) for symbol in symbols if symbol in moves]
        if len(available) * 2 < len(symbols):
            notes.append(_TODAY_UNAVAILABLE)
            return {}
        sector_moves = []
        for sector in sorted(set(sectors.values())):
            values = [move for symbol, move in available if sectors.get(symbol) == sector]
            if values:
                sector_moves.append({"sector": sector, "n": len(values),
                                     "ret_today": _rounded(math.fsum(values) / len(values))})
        return {
            "as_of": _minute(now), "source": _TODAY_SOURCE, "priced": len(available), "of": len(symbols),
            "index_moves": {symbol: _rounded(moves[symbol]) for symbol in sorted(indexes & moves.keys())},
            "sector_moves": sector_moves, "movers": _movers(available, sectors, "today"),
            "open_thesis_picks": {symbol: _rounded(moves[symbol]) for symbol in sorted(picks & moves.keys())},
        }

    def _read_cache(self, kind: str, now: datetime, days: int, notes: list[str]) -> dict:
        try:
            raw = json.loads((self.cache_dir / f"{kind}.json").read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise TypeError("Cache must be an object")
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError, ValueError, TypeError):
            notes.append(f"{kind.capitalize()} cache unavailable or corrupt; refreshing.")
            return {}
        result = {}
        for symbol, item in raw.items():
            try:
                age = now - _utc(datetime.fromisoformat(item["fetched_at"]))
                value = item["value"]
                if kind == "sectors" and not isinstance(value, str):
                    continue
                if kind == "earnings" and value is not None:
                    date.fromisoformat(value)
                if timedelta(0) <= age < timedelta(days=days):
                    result[symbol] = item
            except (TypeError, KeyError, ValueError):
                continue
        return result

    def _write_cache(self, kind: str, cache: dict, notes: list[str]) -> None:
        temporary = None
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.cache_dir,
                                             delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(cache, stream, sort_keys=True, allow_nan=False)
            temporary.replace(self.cache_dir / f"{kind}.json")
        except OSError:
            notes.append(f"{kind.capitalize()} cache could not be saved.")
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    async def _fetch_missing(self, symbols: list[str], cache: dict, fetch) -> list:
        semaphore = asyncio.Semaphore(5)

        async def one(symbol):
            async with semaphore:
                return await fetch(symbol)

        return await asyncio.gather(*(one(symbol) for symbol in symbols if symbol not in cache),
                                    return_exceptions=True)

    async def _sectors(self, symbols: list[str], now: datetime, notes: list[str]) -> dict[str, str]:
        cache = self._read_cache("sectors", now, 30, notes)
        missing = [symbol for symbol in symbols if symbol not in cache]
        results = await self._fetch_missing(symbols, cache, self.yahoo.get_fundamentals)
        failed = False
        for symbol, result in zip(missing, results, strict=True):
            if isinstance(result, BaseException):
                failed = True
                continue
            sector = getattr(result, "sector", None) or "Unknown"
            if not isinstance(sector, str):
                failed = True
                continue
            cache[symbol] = {"fetched_at": now.isoformat(), "value": _sector(sector.strip())}
        if missing:
            self._write_cache("sectors", cache, notes)
        if failed:
            notes.append("Sectors unavailable; sector moves omitted.")
            return {}
        sectors = {symbol: _sector(cache[symbol]["value"]) for symbol in symbols}
        if "Other" in sectors.values():
            notes.append("Some sectors unavailable or unspecified; labelled Other.")
        return sectors

    async def _earnings(self, symbols: list[str], now: datetime, notes: list[str]) -> list[dict]:
        cache = self._read_cache("earnings", now, 1, notes)
        missing = [symbol for symbol in symbols if symbol not in cache]
        results = await self._fetch_missing(symbols, cache, self.yahoo.get_earnings)
        failed = False
        for symbol, result in zip(missing, results, strict=True):
            if isinstance(result, BaseException):
                failed = True
                continue
            value = getattr(result, "next_earnings_date", None)
            try:
                if isinstance(value, str):
                    value = datetime.fromisoformat(value)
                if isinstance(value, datetime):
                    value = value.astimezone(ET).date() if value.tzinfo else value.date()
                if value is not None and not isinstance(value, date):
                    raise ValueError("Unsupported earnings date")
                cache[symbol] = {"fetched_at": now.isoformat(),
                                 "value": value.isoformat() if value else None}
            except (ValueError, TypeError):
                failed = True
        if missing:
            self._write_cache("earnings", cache, notes)
        if failed:
            notes.append("Earnings source unavailable; upcoming earnings omitted.")
            return []
        entries = []
        for symbol in symbols:
            value = cache[symbol]["value"]
            if value is None:
                continue
            days = (date.fromisoformat(value) - now.astimezone(ET).date()).days
            if 0 <= days <= 10:
                entries.append({"symbol": symbol, "date": value, "days": days})
        if any(cache[symbol]["value"] is None for symbol in symbols):
            notes.append("Some earnings dates unavailable or unpublished.")
        return sorted(entries, key=lambda item: (item["date"], item["symbol"]))

    async def _headlines(self, biggest: list[str], held: list[str], now: datetime,
                         notes: list[str], *, general_symbols: list[str]) -> list[dict]:
        events = []
        try:
            google = list(await self.news.poll())
            for query in [*biggest, "stock market today"]:
                google.extend(await self.news.search(query))
            events.extend((event, False) for event in google)
        except Exception:  # noqa: BLE001 - the second source remains available
            notes.append("News source unavailable; headlines omitted.")
        if self.alpaca_news is not None:
            try:
                alpaca = await self.alpaca_news.fetch(
                    sorted(set(biggest) | set(held)), now, general_symbols=general_symbols,
                )
                events.extend((event, True) for event in alpaca)
                if getattr(self.alpaca_news, "failed", False):
                    notes.append("Alpaca news source unavailable; available headlines retained.")
            except Exception:  # noqa: BLE001 - keep the first source working
                notes.append("Alpaca news source unavailable; available headlines retained.")
        headlines = {}
        for event, is_alpaca in events:
            title = " ".join(event.headline.split())
            if not title:
                continue
            key = unicodedata.normalize("NFKC", title).casefold()
            item = {"title": title, "source": event.source,
                    "published": _minute(event.timestamp), "symbols": sorted(set(event.symbols)),
                    "summary": _summary(event.content_snippet, key) if is_alpaca else "",
                    "url": _article_url(event.url) if is_alpaca else ""}
            previous = headlines.get(key)
            if previous is not None:
                if previous["published"] >= item["published"]:
                    item, previous = previous, item
                item["symbols"] = sorted(set(item["symbols"]) | set(previous["symbols"]))
                item["summary"] = item["summary"] or previous["summary"]
                item["url"] = item["url"] or previous["url"]
            headlines[key] = item
        result = sorted(headlines.values(), key=lambda item: (item["title"], item["source"]))
        result.sort(key=lambda item: item["published"], reverse=True)
        if not result:
            notes.append("News unavailable or empty; no headlines returned.")
        return result[:60]

    async def _ledger_snapshot(self, notes: list[str]) -> list | None:
        try:
            # The ledger has no public sleeve enumeration API. Read its existing
            # tables in one statement to keep cash and quantities consistent.
            async with self.ledger._db.session() as session:
                rows = (await session.execute(select(
                    Sleeve.name, Sleeve.cash, SleevePosition.symbol, SleevePosition.quantity,
                ).outerjoin(SleevePosition, SleevePosition.sleeve == Sleeve.name)
                  .order_by(Sleeve.name, SleevePosition.symbol))).all()
            if not rows:
                raise ValueError("Uninitialised ledger")
            return rows
        except Exception:  # noqa: BLE001 - unavailable accounting is never fabricated as zero
            notes.append("Sleeve ledger unavailable; capital context omitted.")
            return None

    async def _closed_theses(self, notes: list[str]) -> tuple[list[dict], dict]:
        try:
            records = [row for row in await self.store.all() if row.status == "closed"]
            records.sort(key=lambda row: (_utc(row.closed_at) if row.closed_at else datetime.min.replace(tzinfo=UTC),
                                          row.id), reverse=True)
            return [_closed_thesis(row) for row in records[:12]], _track_record(records)
        except Exception:  # noqa: BLE001 - unavailable history must not look like zero closed ideas
            notes.append(_CLOSED_UNAVAILABLE)
            return [], {}

    async def _open_theses(self, now: datetime, notes: list[str]) -> list[dict] | None:
        try:
            records = await self.store.open_and_waiting()
            result = []
            for record in sorted(records, key=lambda row: row.id):
                proposal = record.proposal
                scenarios = [scenario for scenario in proposal["scenarios"]
                             if record.status == "waiting" or scenario["name"] == record.active_scenario]
                picks = sorted(({
                    "scenario": scenario["name"], "symbol": pick["symbol"],
                } for scenario in scenarios for pick in scenario["picks"]),
                    key=lambda item: (item["scenario"], item["symbol"]))
                days_held = 0
                if record.opened_at is not None:
                    day = _utc(record.opened_at).astimezone(ET).date() + timedelta(days=1)
                    while day <= now.astimezone(ET).date():
                        days_held += is_trading_day(datetime.combine(day, time(12), ET))
                        day += timedelta(days=1)
                result.append({"id": record.id, "title": proposal["title"],
                               "story": proposal["story"], "scenarios": proposal["scenarios"],
                               "trigger": proposal["trigger"], "proven_wrong_if": proposal["proven_wrong_if"],
                               "kind": proposal["kind"], "status": record.status,
                               "scenario": record.active_scenario, "picks": picks,
                               "days_held": days_held, "return_so_far": None,
                               "max_loss_pct": proposal.get("max_loss_pct"),
                               **thesis_gain_state(proposal, await self.store.events(record.id))})
            if any(item.get("target_reached") for item in result):
                notes.append("Target-reached ideas require renew with a written reason and a higher expected gain, or a closing verdict. Keep or trigger_not_yet sells only stocks that reached the target after a successful analyst run.")
            return result
        except Exception:  # noqa: BLE001 - the judge still receives other available sections
            notes.append("Thesis store unavailable; open thesis context omitted.")
            return None

    @staticmethod
    def _sleeve_context(snapshot, prices, records, notes: list[str], crypto_value=None) -> dict:
        if snapshot is None:
            return {}
        try:
            values, cash = {}, {}
            for row in snapshot:
                cash[row.name] = row.cash
                values.setdefault(row.name, [row.cash])
                if row.name == "crypto" and crypto_value is not None:
                    values[row.name] = [crypto_value]
                elif row.symbol is not None:
                    if row.name not in (SLEEVE_HOLD, SLEEVE_HUNT):
                        raise ValueError("Non-stock valuation unavailable")
                    values[row.name].append(row.quantity * prices[row.symbol])
            values = {name: math.fsum(parts) for name, parts in values.items()}
            total = math.fsum(values.values())
            if not all(math.isfinite(value) for value in [*cash.values(), *values.values(), total]):
                raise ValueError("Invalid capital")
            count = len(records) if records is not None else None
            notes.append("Free slots use the default maximum of 8 open theses; configured limits are enforced by execution.")
            return {"cash": _rounded(cash[SLEEVE_HUNT]), "value": _rounded(values[SLEEVE_HUNT]),
                    "total_capital": _rounded(total), "open_thesis_count": count,
                    "free_slots": max(0, HuntSleeveConfig().max_open_theses - count) if count is not None else None}
        except (KeyError, TypeError, ValueError, OverflowError):
            notes.append("Sleeve ledger unavailable; capital context omitted.")
            return {}
