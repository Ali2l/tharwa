"""On-demand display estimates, isolated from all trading and official accounting."""
from __future__ import annotations

import asyncio
import copy
import logging
import time
from datetime import UTC, date, datetime
from threading import Thread

from requests import Session

from mrmrktkt.core.scheduler import (
    ET,
    MarketPhase,
    get_market_phase,
    is_trading_day,
)
from mrmrktkt.dashboard import v2_data, v2_views
from mrmrktkt.dashboard.today import _launch, _start_value

logger = logging.getLogger(__name__)
PRICE_TIMEOUT = 3.0
MAX_TRADE_AGE = 900.0  # IEX is one exchange; many stocks do not trade every minute.
NAMES = ("hold", "hunt", "crypto")


def _utc(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value.astimezone(UTC)


def _stock_fetch(provider):
    """Clone the existing Alpaca data wrapper's SDK configuration and IEX feed."""
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockLatestTradeRequest

    from mrmrktkt.data.alpaca_bars import _DefaultTimeoutAdapter

    def fetch(symbols):
        client = copy.copy(provider._client)
        client._retry, client._retry_wait, client._retry_codes = 0, 0, ()
        request = StockLatestTradeRequest(
            symbol_or_symbols=[symbol.replace("-", ".") for symbol in symbols],
            feed=DataFeed.IEX,
        )
        with Session() as session:
            session.mount("https://", _DefaultTimeoutAdapter(max_retries=0))
            session.mount("http://", _DefaultTimeoutAdapter(max_retries=0))
            client._session = session
            trades = client.get_stock_latest_trade(request)
        return {symbol.replace(".", "-"): {"price": float(trade.price), "at": trade.timestamp}
                for symbol, trade in trades.items()}

    return fetch


def _crypto_fetch(provider):
    from mrmrktkt.crypto_swing.market import BinancePublic

    class DisplayMarket(BinancePublic):
        # These methods run only on our dedicated daemon, never on the bot loop.
        async def _get(self, endpoint, params):
            response = self.session.get(
                "https://data-api.binance.vision/api/v3/" + endpoint,
                params=params, headers={"User-Agent": "Mozilla/5.0 (compatible; market-data/1.0)"},
                timeout=(3, 3),
            )
            response.raise_for_status()
            return response.json()

        def _write(self, name, value):
            pass  # Display reads must not overwrite the trading audit snapshot.

    def fetch(symbols):
        with Session() as session:
            market = DisplayMarket(provider.cache_dir, session=session)
            prices = asyncio.run(market.last_prices(symbols))
        completed = datetime.now(UTC)
        return {symbol: {"price": price, "at": completed} for symbol, price in prices.items()}

    return fetch


class _Worker:
    """Retain ownership after a timeout; never overlap a still-running read."""

    def __init__(self, fetch):
        self.fetch = fetch
        self.thread = None

    def start(self, symbols):
        if not symbols or self.fetch is None or (self.thread and self.thread.is_alive()):
            return None
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def deliver(result, error):
            if future.done():
                return
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(result)

        def run():
            result, error = None, None
            try:
                result = self.fetch(symbols)
            except Exception as exc:  # noqa: BLE001 -- report only the class on the event loop
                error = exc
            try:
                loop.call_soon_threadsafe(deliver, result, error)
            except RuntimeError:
                pass  # Process/event-loop shutdown never waits for a hung data read.

        self.thread = Thread(target=run, daemon=True, name="dashboard-live-prices")
        self.thread.start()
        return future


def _market(now):
    return {MarketPhase.MARKET_OPEN: "open", MarketPhase.PRE_MARKET: "pre",
            MarketPhase.AFTER_HOURS: "after", MarketPhase.OVERNIGHT: "closed"}[get_market_phase(now)]


def _locked(rows, now):
    if _market(now) == "open":
        return set()
    today = now.astimezone(ET).date().isoformat()
    grouped = v2_views._daily_rows(rows["daily"])
    return {name for name in ("hold", "hunt")
            if grouped.get(name) and grouped[name][-1]["date"] == today}


def _delta(official, live):
    change = v2_views._number(live - official) if live is not None and official is not None else None
    return {"official_value": official, "live_value": live, "change_usd": change,
            "change_pct": change / official * 100 if change is not None and official > 0 else None}


def _difference(value, start):
    value, start = v2_views._number(value), v2_views._number(start)
    return v2_views._number(value - start) if value is not None and start is not None else None


def _day_value(day, start, value_now, recorded, live_priced):
    """One accounting identity, before choosing any display wording."""
    change = _difference(value_now, start)
    return {"day": day, "start_value": start, "change_usd": change,
            "change_pct": v2_views._number(change / start * 100)
            if change is not None and start is not None and start > 0 else None,
            "recorded_usd": recorded, "since_record_usd": _difference(change, recorded),
            "live_priced": live_priced, "basis": "none", "estimate": live_priced > 0}


def _moved(value):
    return value is not None and abs(value) >= 0.005


def _today(rows, strategies, now):
    """Keep stock closing rows and Crypto's UTC opening rows in their own days."""
    grouped = v2_views._daily_rows(rows["daily"])
    accounts = {account["name"]: account for account in rows["accounts"]}
    launch = _launch(rows)
    stock_day = now.astimezone(ET).date().isoformat()
    trading_day = is_trading_day(now)
    result, enabled, closes = {}, [], set()
    for name in NAMES:
        account = accounts.get(name)
        config = rows["config"].get("crypto_swing" if name == "crypto" else name) or {}
        if config.get("enabled", False) and (not account or account.get("state") != "off"):
            enabled.append(name)
        if not account or name not in enabled:
            result[name] = _day_value(None, None, None, None, 0)
            continue
        zone = UTC if name == "crypto" else ET
        day = now.astimezone(zone).date().isoformat()
        history = [row for row in grouped.get(name, ()) if row["date"] <= day
                   and v2_views._number(row.get("value")) is not None]
        live = strategies[name]
        latest_movement = _difference(live["live_value"], history[-1]["value"]) if history else None
        last_trading_day = (name != "crypto" and not trading_day and history
                            and latest_movement is not None and not _moved(latest_movement))
        if last_trading_day:
            day = history[-1]["date"]
        exact = next((row for row in history if row["date"] == day), None)
        start, _, _ = _start_value(rows, name, date.fromisoformat(day), now=now, zone=zone, launch=launch)
        if start is None and name == "crypto" and not exact and history:
            start = v2_views._number(history[-1]["value"])
        if (start is None and not grouped.get(name) and launch[0] is None
                and live["positions"] == 0):
            start = v2_views._number(live["official_value"])
        recorded = _difference(exact["value"], start) if name != "crypto" and exact else 0
        value = _day_value(day, start, live["live_value"], recorded, live["priced"])
        active = value["estimate"] or _moved(value["change_usd"])
        if name == "crypto":
            value["basis"] = ("live" if exact else "live_from_previous") if active else "none"
        elif last_trading_day:
            value["basis"] = "last_trading_day"
        elif exact:
            closes.add(name)
            if value["since_record_usd"] is not None:
                value["basis"] = "close_plus_live" if _moved(value["since_record_usd"]) else "close"
        elif active:
            value["basis"] = "live"
        result[name] = value

    values = [result[name] for name in enabled]
    sums = {field: v2_views._sum(value[field] for value in values)
            for field in ("start_value", "change_usd", "recorded_usd", "since_record_usd")}
    if sums["start_value"] is None or sums["change_usd"] is None:
        sums["start_value"] = sums["change_usd"] = None
    stocks = [result[name] for name in enabled if name != "crypto"]
    basis = ("close_plus_live" if closes and any(_moved(value["since_record_usd"]) for value in values)
             else "close" if closes
             else "last_trading_day" if stocks
             and all(value["basis"] == "last_trading_day" for value in stocks)
             and result["crypto"]["basis"] == "none"
             else "live" if any(_moved(value["change_usd"]) or value["live_priced"] > 0 for value in values)
             else "none")
    total = {"day": stock_day, **sums,
             "change_pct": v2_views._number(sums["change_usd"] / sums["start_value"] * 100)
             if sums["change_usd"] is not None and sums["start_value"] > 0 else None,
             "live_priced": sum(value["live_priced"] for value in values),
             "basis": basis, "estimate": any(value["estimate"] for value in values)}
    return {"total": total, "strategies": result}


def _overview_fallback(state):
    """Read existing overview cache entries without fetching or mutating them."""
    monitor, result = getattr(state, "sleeve_monitor", None), {}
    for name in NAMES:
        provider = getattr(monitor, "crypto_market" if name == "crypto" else "bars", None)
        cache = getattr(provider, "_valuation_price_cache", None)
        if cache is not None:
            now = cache._clock()
            result[name] = {symbol: price for symbol, (at, price) in cache._prices.items()
                            if now - at < cache._ttl}
    return result


def estimate(rows, prices, *, now, as_of, saved=False, raw_prices=None, official_prices=None):
    """Project the current ledger using separate recorded and display-only prices."""
    recorded = v2_data.recorded_prices(rows)
    # Before the first daily record, overview itself uses available price fallbacks.
    baseline = {name: dict(values) for name, values in recorded.items()}
    raw_prices, official_prices = raw_prices or {}, official_prices or {}
    for name in NAMES:
        for position in rows["positions"]:
            symbol = position["symbol"]
            if position["sleeve"] == name:
                if symbol in official_prices.get(name, {}):
                    baseline[name].setdefault(symbol, official_prices[name][symbol])
                elif symbol in raw_prices:
                    baseline[name].setdefault(symbol, raw_prices[symbol])
    overview = v2_views.overview(
        rows["accounts"], rows["daily"], rows["positions"], baseline, rows["config"],
        as_of=now, events=rows["events"], transactions=rows.get("transactions", ()),
    )
    official = {sleeve["name"]: sleeve["value"] for sleeve in overview["sleeves"]}
    accounts = {account["name"]: account for account in rows["accounts"]}
    locked = set(NAMES) if saved else _locked(rows, now)
    strategies, movers, prices_at, positions = {}, [], {}, []
    for name in NAMES:
        held = [position for position in rows["positions"]
                if position["sleeve"] == name and v2_views._positive(position["quantity"])]
        chosen, stale, priced = dict(baseline[name]), [], 0
        for position in held:
            symbol, quantity = position["symbol"], position["quantity"]
            previous = baseline[name].get(symbol)
            quote = prices.get(symbol) if name not in locked else None
            live_price = quote["price"] if quote is not None else previous
            change = v2_views._number((live_price - previous) * quantity) \
                if live_price is not None and previous is not None else None
            pct = v2_views._return(live_price, previous)
            positions.append({"strategy": name, "symbol": symbol,
                              "official_price": previous, "live_price": live_price,
                              "change_pct": pct, "change_usd": change,
                              "price_at": quote["at"] if quote is not None else None,
                              "stale": quote is None})
            if name in locked:
                continue
            if quote is None:
                stale.append(symbol)
                continue
            chosen[symbol] = quote["price"]
            priced += 1
            prices_at[symbol] = quote["at"]
            if previous and change is not None and pct is not None:
                movers.append({"symbol": symbol, "strategy": name,
                               "change_pct": pct, "change_usd": change})
        value = v2_views._valuation(held, chosen, accounts.get(name, {}).get("cash"))
        strategies[name] = {**_delta(official.get(name), value), "priced": priced,
                            "positions": len(held), "stale_symbols": sorted(stale)}
    best = sorted((row for row in movers if row["change_pct"] > 0),
                  key=lambda row: (-row["change_pct"], -row["change_usd"], row["symbol"], row["strategy"]))[:5]
    worst = sorted((row for row in movers if row["change_pct"] < 0),
                   key=lambda row: (row["change_pct"], row["change_usd"], row["symbol"], row["strategy"]))[:5]
    total_live = v2_views._sum(strategies[name]["live_value"] for name in accounts if name in strategies)
    return v2_views._clean({
        "as_of": as_of, "market": "closed" if saved else _market(now),
        "total": _delta(overview["total"]["value"], total_live), "strategies": strategies,
        "today": _today(rows, strategies, now),
        "movers": {"best": best, "worst": worst}, "prices_at": prices_at,
        "positions": positions,
        "note": "saved copy" if saved else (
            "Display-only live estimate. Official figures change only at the daily close. "
            "Missing or stale prices keep their recorded close; crypto trades around the clock."
            + (" Stocks with today's recorded close use official prices." if locked else "")),
    })


class LiveEstimate:
    """An app-owned, demand-driven, single-flight cache with a shared deadline."""

    def __init__(self, stock_fetch=None, crypto_fetch=None, *, ttl=60, clock=time.monotonic):
        self.workers = {"stock": _Worker(stock_fetch), "crypto": _Worker(crypto_fetch)}
        self.ttl, self.clock = ttl, clock
        self.prices, self.raw_prices, self.as_of = {}, {}, None
        self.expires = 0.0
        self.inflight = None

    async def get(self, rows, *, now=None, official_prices=None):
        now = now or datetime.now(UTC)
        if self.inflight is not None and not self.inflight.done():
            return estimate(rows, self.prices, now=now, as_of=self.as_of,
                            raw_prices=self.raw_prices, official_prices=official_prices)
        if self.clock() >= self.expires:
            self.inflight = asyncio.create_task(self._refresh(rows, now))
            await asyncio.shield(self.inflight)
        return estimate(rows, self.prices, now=now, as_of=self.as_of,
                        raw_prices=self.raw_prices, official_prices=official_prices)

    async def _refresh(self, rows, now):
        locked = _locked(rows, now)
        symbols = {"stock": set(), "crypto": set()}
        for position in rows["positions"]:
            name = position["sleeve"]
            if name not in locked and v2_views._positive(position["quantity"]):
                symbols["crypto" if name == "crypto" else "stock"].add(position["symbol"])
        futures = {}
        for kind, worker in self.workers.items():
            try:
                future = worker.start(sorted(symbols[kind]))
                if future is not None:
                    futures[future] = kind
            except Exception as exc:  # noqa: BLE001 -- never log provider messages or tracebacks
                logger.warning("Live estimate prices unavailable: %s", type(exc).__name__)
        try:
            done, pending = await asyncio.wait(futures, timeout=PRICE_TIMEOUT) if futures else (set(), set())
        except BaseException:
            # Cancellation of the app-owned refresh must also silence late SDK
            # delivery; otherwise asyncio can log an unobserved raw exception.
            for future in futures:
                if future.done() and not future.cancelled():
                    future.exception()
                else:
                    future.cancel()
            raise
        completed, prices, raw_prices = datetime.now(UTC), {}, {}
        for future in pending:
            future.cancel()  # Cancels delivery only; _Worker still owns the live daemon.
            logger.warning("Live estimate prices unavailable: %s", "TimeoutError")
        for future in done:
            try:
                result = future.result()
                if not isinstance(result, dict):
                    raise TypeError
                for symbol in symbols[futures[future]]:
                    quote = result.get(symbol)
                    if not isinstance(quote, dict):
                        continue
                    at, price = _utc(quote.get("at")), v2_views._positive(quote.get("price"))
                    if price:
                        raw_prices[symbol] = price
                    if (price and at and 0 <= (completed - at).total_seconds() <= MAX_TRADE_AGE
                            and (futures[future] != "stock"
                                 or (get_market_phase(at) == MarketPhase.MARKET_OPEN
                                     and at.astimezone(ET).date() == completed.astimezone(ET).date()))):
                        prices[symbol] = {"price": price, "at": at.isoformat()}
            except Exception as exc:  # noqa: BLE001 -- raw SDK errors can contain credentials
                logger.warning("Live estimate prices unavailable: %s", type(exc).__name__)
        self.prices, self.raw_prices, self.as_of = prices, raw_prices, completed.isoformat()
        self.expires = self.clock() + self.ttl


async def live_estimate(state):
    # Guards and snapshot reads apply to cached responses too.
    rows = await v2_data.load_rows(state, transactions=True, snapshot=True)
    system = getattr(state, "system_state", None) or {}
    if system.get("saved_copy"):
        copied = _utc(system.get("copy_at"))
        return estimate(rows, {}, now=copied or datetime.now(UTC), as_of=system.get("copy_at"), saved=True)
    cache = getattr(state, "dashboard_live_estimate", None)
    if cache is None:
        monitor = getattr(state, "sleeve_monitor", None)
        bars, crypto = getattr(monitor, "bars", None), getattr(monitor, "crypto_market", None)
        cache = state.dashboard_live_estimate = LiveEstimate(
            _stock_fetch(bars) if bars is not None else None,
            _crypto_fetch(crypto) if crypto is not None else None,
            ttl=state.config.dashboard.live_refresh_seconds,
        )
    return await cache.get(rows, official_prices=_overview_fallback(state))
