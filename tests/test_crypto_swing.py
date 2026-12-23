"""Stage 3 cases and six first-run regressions; SQLite and market data are local fakes."""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import requests
from pydantic import ValidationError
from sqlalchemy import select

from mrmrktkt.analysis.ut_bot import compute_ut_bot
from mrmrktkt.core.config import CryptoSwingConfig, HuntSleeveConfig, V2Config
from mrmrktkt.crypto_swing.engine import CryptoSwingEngine
from mrmrktkt.crypto_swing.market import BinancePublic, with_cause
from mrmrktkt.crypto_swing.rules import (
    decide,
    drop_unclosed,
    flip_signal,
    slot_quantity,
)
from mrmrktkt.crypto_swing.sleeve import CryptoSwingSleeve
from mrmrktkt.dashboard import messages as m
from mrmrktkt.dashboard.v2_views import crypto_view
from mrmrktkt.data import crypto_universe
from mrmrktkt.data.base import MarketData
from mrmrktkt.execution.base import BrokerOrder, OrderStatus
from mrmrktkt.hunt.hunt_sleeve import HuntReport, HuntSleeve
from mrmrktkt.hunt.schema import Pick, Scenario, ThesisProposal
from mrmrktkt.hunt.store import ThesisStore
from mrmrktkt.sleeves.hold_sleeve import HoldSleeve
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.sleeves.monitor import format_sleeves
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import EventRecord, SleeveDaily, SleeveTransaction
from mrmrktkt.strategy.signals import Instrument

NOW = datetime(2026, 11, 25, 0, 5, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fake_market_value_providers(monkeypatch):
    original = (crypto_universe._fetch_from_coinpaprika, crypto_universe._fetch_from_coingecko)
    names = ["AAA", "BBB", "BTC", "JUP", "INVALID", "STALE", "GAP", "SHORT", "EMPTY",
             "BADDATA", "OLD", "GUARD", "LOW", "TOKENB", *[f"C{i}" for i in range(240)]]

    async def coins(tier1_count, tier2_count):
        return [f"{base}/USDT" for base in names], []

    crypto_universe._market_cap_bases_cache.clear()
    monkeypatch.setattr(crypto_universe, "_fetch_from_coinpaprika", coins)
    monkeypatch.setattr(crypto_universe, "_fetch_from_coingecko", coins)
    yield original
    crypto_universe._market_cap_bases_cache.clear()


def candles(pair="BTC/USDT", now=NOW, flip=0, count=500):
    result = []
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=count)
    for i in range(count):
        price = 100 - i * 0.1 if flip == 1 else 50 + i * 0.1
        result.append(MarketData(pair, price, price + 1, price - 1, price, 1000,
                                 timestamp=start + timedelta(days=i)))
    if flip:
        result[-1].open = result[-1].close = 120 if flip == 1 else 30
        result[-1].high = result[-1].close + 1
        result[-1].low = result[-1].close - 1
    return result


class FakeMarket:
    def __init__(self, pairs=("AAA/USDT",)):
        self.pairs = list(pairs)
        self.now = NOW
        self.fail = set()
        self.flips = dict.fromkeys(pairs, 1)
        self.prices = dict.fromkeys([*pairs, "BTC/USDT"], 100.0)
        self.outage = False
        self.untradable = set()

    async def universe(self, now, cfg, *, attempt=1):
        self.now = now
        if self.outage:
            raise OSError("public data unavailable")
        return self.pairs

    async def daily_candles(self, pair, limit=500):
        if pair in self.fail:
            raise OSError("candles failed to load")
        return candles(pair, self.now, self.flips.get(pair, 0))

    async def last_prices(self, pairs):
        return {s: self.prices[s] for s in pairs if s in self.prices}


class Notifications(list):
    """Accepted messages and problem observations from the producer interface."""
    def __init__(self):
        super().__init__()
        self.reports, self.cleared, self.lines = [], [], {}
        self.accepted = {}

    async def send(self, message):
        if message.html and message.key not in self.accepted:
            self.append(message)
            self.accepted[message.key] = message

    async def report(self, key, cause, facts):
        self.reports.append((key, cause, facts))

    async def clear(self, key):
        self.cleared.append(key)

    async def add_summary_line(self, key, message, priority=5):
        if message.html:
            self.lines[key] = message
        else:
            self.lines.pop(key, None)

    def delivery_state(self, key):
        return "sent" if key in self.accepted else None

    def sent_coin_list(self, month):
        message = self.accepted.get("crypto:coinlist:" + month)
        return tuple(message.metadata["coinlist_members"]) if message else None


@pytest.fixture
async def env(tmp_path, monkeypatch):
    original_run = CryptoSwingSleeve.run_daily

    async def run_and_drain(sleeve, now):
        report = await original_run(sleeve, now)
        await sleeve.flush_notifications()
        await sleeve.monitor.flush_notifications()
        return report

    monkeypatch.setattr(CryptoSwingSleeve, "run_daily", run_and_drain)
    db = Database(tmp_path / "swing.db")
    await db.initialize()
    ledger = SleeveLedger(db)
    await ledger.initialise({"hold": 60000, "hunt": 25000, "crypto": 15000})
    cfg = V2Config(enabled=True, crypto_swing=CryptoSwingConfig(enabled=True))
    try:
        yield SimpleNamespace(db=db, ledger=ledger, cfg=cfg)
    finally:
        await db.close()


def test_flip_signal_matches_compute_ut_bot():
    cfg = CryptoSwingConfig()
    for flip in (-1, 0, 1):
        bars = candles(flip=flip)
        expected = compute_ut_bot(bars, key_value=2.0, atr_period=10, use_heikin_ashi=True)
        assert flip_signal(bars, cfg) == expected.signal == flip
    assert flip_signal(candles(count=364), cfg) is None
    bars = candles()
    bars[-1].timestamp -= timedelta(days=1)
    assert flip_signal(bars, cfg) is None


def test_decide_fresh_flips_volume_slots_and_pause():
    cfg = CryptoSwingConfig()
    held = {f"H{i}" for i in range(10)}
    signals = {"H0": -1, "H1": -1, "LOW": 1, "HIGH": 1, "MID": 1, "BULLISH": 0}
    order = ["HIGH", "MID", "LOW", "BULLISH"]
    result = decide(signals, held, order, {}, False, cfg)
    assert result.sells == ["H0", "H1"]
    assert result.buys == ["HIGH", "MID"]
    assert decide({s: 1 for s in order}, held, order, {}, False, cfg).buys == []
    # The missed flip must never become an entry when a slot later frees.
    assert decide({"LOW": 0, "H0": -1}, held, ["LOW"], {}, False, cfg).buys == []
    paused = decide(signals, held, order, {}, True, cfg)
    assert paused.buys == [] and paused.sells == ["H0", "H1"]
    assert decide({}, {"DROPOUT"}, order, {}, False, cfg).sells == []
    assert decide({}, {"MISSING"}, [], {"MISSING": 3}, True, cfg).sells == ["MISSING"]


async def test_drop_unclosed_utc_and_public_market_cache(tmp_path):
    bars = candles(count=2)
    today = MarketData("BTC/USDT", 100, 101, 99, 100, 1,
                       timestamp=NOW.replace(hour=0, minute=0))
    assert drop_unclosed([*bars, today], NOW) == bars
    assert drop_unclosed([*bars, today], NOW.astimezone()) == bars

    class Session:
        def __init__(self):
            self.calls = []
            self.quote = {"AAA": 10, "BBB": 100, "JUP": 50}

        def get(self, url, params, headers, timeout):
            self.calls.append((url, params))
            assert url.startswith("https://data-api.binance.vision/api/v3/")
            assert set(headers) == {"User-Agent"} and timeout == 30
            if url.endswith("exchangeInfo"):
                names = ["AAA", "BBB", "JUP", "USDC", "PAX", "WBTC", "AAAUP"]
                payload = {"symbols": [{"baseAsset": s, "quoteAsset": "USDT", "status": "TRADING",
                                        "isSpotTradingAllowed": True} for s in names]}
            elif url.endswith("ticker/24hr"):
                # The 24h ranking deliberately disagrees with the trailing 30d ranking.
                payload = [{"symbol": base + "USDT", "quoteVolume": volume}
                           for base, volume in {"AAA": 300, "JUP": 200, "BBB": 100}.items()]
            elif url.endswith("klines"):
                base = params["symbol"][:-4]
                raw = [*candles(base + "/USDT"), today]
                payload = [[int(c.timestamp.timestamp() * 1000), c.open, c.high, c.low,
                            c.close, 999999 if base == "AAA" else 1, 0, self.quote[base]] for c in raw]
            else:
                payload = [{"symbol": "AAAUSDT", "price": "123.45"}]
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

    session = Session()
    market = BinancePublic(tmp_path / "public", session)
    cfg = CryptoSwingConfig(universe_size=2)
    assert await market.universe(NOW, cfg) == ["BBB/USDT", "JUP/USDT"]
    assert len(await market.daily_candles("AAA/USDT")) == 500
    before = len(session.calls)
    assert await market.universe(NOW, cfg) == ["BBB/USDT", "JUP/USDT"]
    assert len(session.calls) == before
    # Monthly members remain fixed; next-day entry order uses fresh quote volume.
    session.quote["JUP"] = 200
    assert await market.universe(NOW + timedelta(days=1), cfg) == ["JUP/USDT", "BBB/USDT"]
    assert sum(url.endswith("ticker/24hr") for url, _ in session.calls) == 1
    assert await market.last_prices(["AAA/USDT"]) == {"AAA/USDT": 123.45}


async def test_run_daily_missing_coin_skipped_then_last_known_exit(env):
    market = FakeMarket(("BAD/USDT", "GOOD/USDT"))
    market.prices["BAD/USDT"] = 10
    market.flips = {}
    await env.ledger.record_fill("crypto", "BAD/USDT", "buy", 10, 10, 0, "seed", NOW)
    notices = Notifications()
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    assert (await sleeve.run_daily(NOW)).aborted_reason is None
    market.fail.add("BAD/USDT")
    market.prices["BAD/USDT"] = 11  # Never use this incomplete coin's ticker for its forced exit.
    market.flips["GOOD/USDT"] = 1
    for day in range(1, 4):
        sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
        report = await sleeve.run_daily(NOW + timedelta(days=day))
        assert report.aborted_reason is None
        assert "failed to load" in report.skipped["BAD/USDT"]
        if day == 1:
            assert [f["symbol"] for f in report.buys] == ["GOOD/USDT"]
        if day < 3:
            assert report.sells == []
            if day == 2:
                assert any("No price data for BAD for 2 nights" in message.html
                           for message in notices.lines.values())
        else:
            assert [(f["symbol"], f["price"], f["fees"]) for f in report.sells] == [("BAD/USDT", 10, 0.1)]
            assert not any("No price data for BAD" in message.html for message in notices.lines.values())
    assert {p.symbol for p in await env.ledger.positions("crypto")} == {"GOOD/USDT"}
    rows = await sleeve.monitor.summaries()
    crypto = next(r for r in rows if r["name"] == "crypto")
    assert crypto["benchmark_complete"] is False and crypto["benchmark_return_pct"] is None
    assert "GOOD/USDT" in format_sleeves(rows)
    market.outage = True
    before = await env.ledger.cash("crypto")
    assert (await sleeve.run_daily(NOW + timedelta(days=4))).aborted_reason
    assert await env.ledger.cash("crypto") == before
    # Later complete history repairs the missing returns without resetting the start date.
    market.outage = False
    market.fail.clear()
    assert (await sleeve.run_daily(NOW + timedelta(days=5))).aborted_reason is None
    crypto = next(r for r in await sleeve.monitor.summaries() if r["name"] == "crypto")
    assert crypto["benchmark_complete"] is True and crypto["benchmark_return_pct"] is not None
    # A long unrecoverable gap cannot indefinitely postpone the 182-day assessment.
    market.fail.add("BAD/USDT")
    await sleeve.run_daily(NOW + timedelta(days=182))
    assert await env.ledger.state("crypto") == "paused"
    crypto = next(r for r in await sleeve.monitor.summaries() if r["name"] == "crypto")
    assert crypto["state_reason"] == "benchmark unavailable at required assessment"


async def test_run_daily_restart_idempotence_cash_and_slot_cost(env):
    market = FakeMarket(tuple(f"C{i}/USDT" for i in range(12)))
    first = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db)
    second = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db)
    reports = await asyncio.gather(first.run_daily(NOW), second.run_daily(NOW))
    assert sum(r.ran for r in reports) == 1
    report = next(r for r in reports if r.ran)
    assert report.aborted_reason is None and len(report.buys) == 10
    assert [f["symbol"] for f in report.buys] == market.pairs[:10]
    value = 15000.0
    for fill in report.buys:
        spent = fill["quantity"] * fill["price"] + fill["fees"]
        assert spent == pytest.approx(value * 0.10, abs=0.000002)
        assert fill["fees"] == pytest.approx(fill["quantity"] * fill["price"] * 0.001)
        value -= fill["fees"]
    cash = await env.ledger.cash("crypto")
    assert cash >= 0
    assert await first.value() == pytest.approx(value)
    assert not (await second.run_daily(NOW + timedelta(hours=12))).ran
    assert await env.ledger.cash("crypto") == cash
    assert slot_quantity(100, 0.001, 100, env.cfg.crypto_swing) * 100 * 1.001 <= 0.001
    async with env.db.session() as session:
        fills = list(await session.scalars(select(SleeveTransaction).where(SleeveTransaction.sleeve == "crypto")))
        assert len(fills) == 10 and len({f.client_order_id for f in fills}) == 10
        row = await session.get(SleeveDaily, ("crypto", NOW.date().isoformat()))
        assert row.btc_index == 100 and row.benchmark_index == 100
    # Drawdown is checked before new buys, even on weekends; pause preserves positions.
    market.prices = dict.fromkeys(market.prices, 50.0)
    next_report = await second.run_daily(NOW + timedelta(days=1))
    assert next_report.buys == [] and next_report.sells == []
    assert await env.ledger.state("crypto") == "paused"
    # Explicit resume uses only the crypto provider and resets its peak.
    assert await second.monitor.resume("crypto") == pytest.approx(await second.value())


async def test_hunt_total_capital_includes_crypto_value(env):
    now = datetime(2026, 11, 25, 16, tzinfo=UTC)
    await env.ledger.record_fill("crypto", "BTC/USDT", "buy", 1, 100, 0, "seed", now)
    store = ThesisStore(env.db)
    cfg = env.cfg.model_copy(update={"hunt": HuntSleeveConfig(enabled=True)})
    proposal = ThesisProposal(kind="enter_now", title="Demand", story="Published demand catalyst",
        scenarios=[Scenario(name="growth", description="Demand rises", picks=[Pick(symbol="AAA", reason="supplier")])],
        trigger="Published figures", deadline="2026-12-01", proven_wrong_if="Demand falls",
        conviction="medium", holding_days=20, expected_gain_pct=100, max_loss_pct=5)
    record = await store.get(await store.create(proposal, None, now))

    class Broker:
        def __init__(self):
            self.orders = []

        async def get_positions(self):
            return [SimpleNamespace(symbol=o.symbol, quantity=o.quantity, instrument=Instrument.STOCK)
                    for o in self.orders]

        async def get_open_orders(self):
            return []

        async def get_order_by_client_order_id(self, client_id):
            return None

        async def place_order(self, order):
            self.orders.append(order)
            return BrokerOrder(order_id="paper", status=OrderStatus.FILLED,
                filled_quantity=order.quantity, filled_price=100, timestamp=now,
                client_order_id=order.client_order_id, symbol=order.symbol,
                side="buy", quantity=order.quantity)

    class Bars:
        async def last_prices(self, symbols):
            assert all("/" not in s for s in symbols)
            return dict.fromkeys(symbols, 100.0)

    async def crypto_value():
        return 115000.0

    broker = Broker()
    hunt = HuntSleeve(cfg, env.ledger, broker, Bars(), store, None, None,
                      lambda: [("AAA", "Supplier")], crypto_value_fn=crypto_value)
    hunt._clock = lambda: now
    await hunt._reconcile()  # The crypto holding must never be matched against Alpaca.
    report = HuntReport()
    await hunt._enter(record, {"AAA"}, now, report)
    assert len(broker.orders) == 1 and broker.orders[0].quantity == 40  # 2% of $200,000.
    assert (await env.ledger.positions("hunt"))[0].quantity == 40
    hold = HoldSleeve(cfg, env.ledger, broker, Bars(), None, list)
    assert (await hold._reconcile(True))[0] == []
    hunt.crypto_value_fn = lambda: None
    async with env.db.session() as session:
        session.add(SleeveDaily(sleeve="crypto", date="2026-11-25", value=17000,
                                cash=14900, benchmark_index=100, btc_index=100))
        await session.commit()
    assert await hunt._crypto_value() == 17000


def test_live_mode_raises_at_construction():
    cfg = V2Config(crypto_swing=CryptoSwingConfig(mode="live"))
    with pytest.raises(NotImplementedError, match="not implemented"):
        CryptoSwingSleeve(cfg, None, None, None)


class SwingAlpacaClient:
    """SDK boundary fake; the sleeve, executor and ledger remain real."""

    def __init__(self, *, account="CRYPTO", quantity=0, assets_available=True):
        self.account, self.quantity = account, quantity
        self.assets_available, self.orders = assets_available, {}
        self.now = NOW

    @staticmethod
    def asset(symbol):
        return SimpleNamespace(symbol=symbol, asset_class="crypto", status="active",
                               tradable=True, min_order_size="0.001", min_trade_increment="0.0001")

    def get_account(self):
        return SimpleNamespace(account_number=self.account)

    def get_all_assets(self, request):
        if not self.assets_available:
            raise OSError("Asset list unavailable")
        return [self.asset(s + "/USD") for s in ("AAA", "BBB", "BTC")]

    def get_asset(self, symbol):
        return self.asset(symbol)

    def get_all_positions(self):
        return ([SimpleNamespace(symbol="AAAUSD", qty=str(self.quantity), asset_class="crypto")]
                if self.quantity else [])

    def get_orders(self, request):
        return []

    def get_order_by_client_id(self, client_id):
        if client_id not in self.orders:
            error = LookupError("Order not found")
            error.status_code = 404
            raise error
        return self.orders[client_id]

    def submit_order(self, request):
        assert request.symbol == "AAA/USD" and request.side.value == "sell"
        assert request.time_in_force.value == "gtc"
        self.quantity -= request.qty
        order = SimpleNamespace(id=str(len(self.orders) + 1), client_order_id=request.client_order_id,
                                symbol=request.symbol, side=request.side, qty=request.qty,
                                filled_qty=request.qty, filled_avg_price=99,
                                status="filled", filled_at=self.now)
        self.orders[request.client_order_id] = order
        return order


class SwingAlpacaQuotes:
    def __init__(self):
        self.available = False

    def get_crypto_latest_quote(self, request):
        pairs = request.symbol_or_symbols
        if isinstance(pairs, str):
            pairs = [pairs]
        return {pair: SimpleNamespace(ask_price=101, bid_price=99 if self.available else None)
                for pair in pairs}


@pytest.mark.parametrize("mode", ["paper", "alpaca_paper", "alpaca_no_assets"])
async def test_held_bear_retries_exit_after_flip_day(env, tmp_path, mode):
    from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker

    class BearMarket(FakeMarket):
        async def universe(self, now, cfg, *, attempt=1, offered=None):
            self.now = now
            return [pair for pair in self.pairs if offered is None or pair in offered]

        async def daily_candles(self, pair, limit=500):
            if pair != "AAA/USDT":
                return candles(pair, self.now, flip=1)
            if self.now.date() == NOW.date():
                return candles(pair, self.now, flip=-1)
            bars = candles(pair, self.now - timedelta(days=1), flip=-1)
            bars.append(MarketData(pair, 30, 31, 29, 30, 1000,
                                   timestamp=bars[-1].timestamp + timedelta(days=1)))
            indicator = compute_ut_bot(bars, key_value=2.0, atr_period=10, use_heikin_ashi=True)
            assert indicator.signal == 0 and indicator.position == -1
            return bars

        async def last_prices(self, pairs):
            if self.now.date() == NOW.date() and pairs == ["AAA/USDT"]:
                return {}  # The flip-day execution price is unavailable.
            return await super().last_prices(pairs)

    market = BearMarket(("BBB/USDT",))
    market.prices["AAA/USDT"] = 100
    await env.ledger.record_fill("crypto", "AAA/USDT", "buy", 2, 100, 0, "seed", NOW)
    client, quotes = SwingAlpacaClient(quantity=2, assets_available=mode != "alpaca_no_assets"), SwingAlpacaQuotes()
    broker = None
    if mode != "paper":
        env.cfg.crypto_swing.mode = "alpaca_paper"
        broker = AlpacaCryptoBroker(tmp_path / "alpaca", trading_client=client, quote_client=quotes)
    # A paused sleeve still exits holdings, and avoids an unrelated simulated buy.
    await env.ledger.set_state("crypto", "paused", "test pause")
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, broker=broker,
                              stock_broker=SimpleNamespace(read_account_identity=lambda: "STOCK"))
    first = await sleeve.run_daily(NOW)
    assert first.sells == [] and first.skipped["AAA/USDT"] == "Execution price unavailable"
    quotes.available = True
    client.now = NOW + timedelta(days=1)
    if mode == "alpaca_no_assets":
        await env.ledger.set_state("crypto", "active", "test resume")
    second = await sleeve.run_daily(client.now)
    assert second.aborted_reason is None
    assert [fill["symbol"] for fill in second.sells] == ["AAA/USDT"]
    assert second.buys == [] and await env.ledger.positions("crypto") == []
    if mode != "paper":
        assert len(client.orders) == 1


async def test_delisted_dust_does_not_block_safety_comparison(env, tmp_path):
    from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker
    from mrmrktkt.execution.base import BrokerUnavailableError

    class DustClient(SwingAlpacaClient):
        @staticmethod
        def asset(symbol):
            asset = SwingAlpacaClient.asset(symbol)
            if symbol == "AAA/USD":
                asset.status, asset.tradable = "inactive", False
            return asset

    class RisingMarket(FakeMarket):
        async def universe(self, now, cfg, *, attempt=1, offered=None):
            self.now = now
            return self.pairs

        async def daily_candles(self, pair, limit=500):
            if pair == "AAA/USDT":
                raise OSError("Delisted coin has no candle data")
            bars = candles(pair, self.now)
            first_close = NOW.date() - timedelta(days=1)
            for bar in bars:
                days = max(0, (bar.timestamp.date() - first_close).days)
                price = 100 * 1.1 ** (days / 182)
                bar.open = bar.close = price
                bar.high, bar.low = price + 1, price - 1
            return bars

    env.cfg.crypto_swing.mode = "alpaca_paper"
    await env.ledger.record_fill("crypto", "AAA/USDT", "buy", 0.0005, 100, 0, "dust", NOW)
    market, client, notices = RisingMarket(("BBB/USDT",)), DustClient(quantity=0.0005), Notifications()
    market.untradable.add("AAA/USDT")
    market.prices["AAA/USDT"] = 200  # Usable even without candles or a tradable asset.
    broker = AlpacaCryptoBroker(tmp_path / "alpaca", trading_client=client,
                               quote_client=SwingAlpacaQuotes())
    for day in range(183):
        if day == 1:
            market.prices.pop("AAA/USDT")
        client.now = NOW + timedelta(days=day)
        # Reconstructing the sleeve exercises the saved missing-price streak.
        sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, broker=broker,
                                  notifications=notices,
                                  stock_broker=SimpleNamespace(read_account_identity=lambda: "STOCK"))
        report = await sleeve.run_daily(client.now)
        await sleeve.monitor.flush_notifications()
        assert report.aborted_reason is None and report.sells == report.buys == []
        basis = "zero" if day >= env.cfg.crypto_swing.missing_data_exit_days else "last_price"
        assert report.dust_valuation_basis == {"AAA/USDT": basis}
        async with env.db.session() as session:
            close = await session.get(SleeveDaily, ("crypto", report.date))
            metadata = await session.scalar(select(EventRecord.content_snippet).where(
                EventRecord.event_type == "crypto_benchmark",
                EventRecord.headline == f"crypto:{report.date}",
            ).order_by(EventRecord.id.desc()).limit(1))
            saved_report = await session.scalar(select(EventRecord.content_snippet).where(
                EventRecord.event_type == "daily_report", EventRecord.headline == report.date,
            ).order_by(EventRecord.id.desc()).limit(1))
        assert json.loads(metadata)["value_complete"] is True
        assert close.value == pytest.approx(14999.95 + (0.1 if basis == "last_price" else 0))
        assert json.loads(saved_report)["dust_valuation_basis"] == report.dust_valuation_basis
        if day < 182:
            assert await env.ledger.state("crypto") == "active"

    summary = next(row for row in await sleeve.monitor.summaries() if row["name"] == "crypto")
    assert summary["state"] == "paused" and summary["state_reason"] == "underperformance"
    assert summary["benchmark_return_pct"] == pytest.approx(10)
    assert summary["return_pct"] == pytest.approx(0, abs=0.001)
    assert any(message.key == "problem:crypto:safety_pause" for message in notices)
    for day, price in ((184, None), (185, 250)):
        if price is not None:
            market.prices["AAA/USDT"] = price
        report = await sleeve.run_daily(NOW + timedelta(days=day))
        await sleeve.monitor.flush_notifications()
        # Missing a run cannot revive a zero mark; a usable ticker can, even
        # while this delisted coin still has no usable indicator history.
        assert report.dust_valuation_basis == {"AAA/USDT": "zero" if price is None else "last_price"}
        async with env.db.session() as session:
            close = await session.get(SleeveDaily, ("crypto", report.date))
            assert close.value == pytest.approx(14999.95 + (0.0005 * price if price else 0))
    assert [(p.symbol, p.quantity) for p in await env.ledger.positions("crypto")] == [("AAA/USDT", 0.0005)]
    assert client.quantity == 0.0005 and client.orders == {}
    assert not any(cause == "valuation_unavailable" for _, cause, _ in notices.reports)
    await sleeve._executor.reconcile()
    client.quantity = 0.001
    with pytest.raises(BrokerUnavailableError, match="ledger"):
        await sleeve._executor.reconcile()  # Dust is still part of account matching.


async def test_global_pause_sells_broken_trend_without_buying(env, tmp_path):
    from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker
    from mrmrktkt.dashboard.controls import TradingControl

    class PausedMarket(FakeMarket):
        async def universe(self, now, cfg, *, attempt=1, offered=None):
            return await super().universe(now, cfg, attempt=attempt)

    env.cfg.crypto_swing.mode = "alpaca_paper"
    market = PausedMarket(("AAA/USDT", "BBB/USDT"))
    market.flips = {"AAA/USDT": -1, "BBB/USDT": 1}
    await env.ledger.record_fill("crypto", "AAA/USDT", "buy", 2, 100, 0, "seed", NOW)
    client, quotes = SwingAlpacaClient(quantity=2), SwingAlpacaQuotes()
    quotes.available = True
    broker = AlpacaCryptoBroker(tmp_path / "alpaca", trading_client=client, quote_client=quotes)
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, broker=broker,
                              stock_broker=SimpleNamespace(read_account_identity=lambda: "STOCK"))
    control = TradingControl(ledger=env.ledger)
    engine = CryptoSwingEngine(SimpleNamespace(config=SimpleNamespace(v2=env.cfg),
        crypto_swing_sleeve=sleeve, sleeve_ledger=env.ledger, trading_control=control))
    await control.start()
    try:
        await control.wait(control.request("bot", True))
        assert control.paused and await env.ledger.state("crypto") == "active"
        assert engine.sleeve is sleeve and not sleeve.orders_allowed() and sleeve.running()
        report = await sleeve.run_daily(NOW)
        assert report.aborted_reason is None
        assert [fill["symbol"] for fill in report.sells] == ["AAA/USDT"]
        assert report.buys == [] and len(client.orders) == 1
        assert await env.ledger.positions("crypto") == []
    finally:
        await control.stop()


@pytest.mark.parametrize("problem", ["missing_keys", "same_account", "mismatch", "foreign_order"])
async def test_alpaca_readiness_never_falls_back_to_simulation(env, tmp_path, monkeypatch, problem):
    from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker

    monkeypatch.delenv("MRMRKTKT_ALPACA_CRYPTO_KEY", raising=False)
    monkeypatch.delenv("MRMRKTKT_ALPACA_CRYPTO_SECRET", raising=False)
    env.cfg.crypto_swing.mode = "alpaca_paper"
    market, notices = FakeMarket(), Notifications()
    market.cache_dir = tmp_path / "crypto"
    client = SwingAlpacaClient(account="STOCK" if problem == "same_account" else "CRYPTO",
                              quantity=1 if problem == "mismatch" else 0)
    if problem == "foreign_order":
        client.get_orders = lambda request: [SimpleNamespace(
            id="manual", client_order_id="manual-buy", symbol="AAA/USD", side="buy", qty=1,
            filled_qty=0, filled_avg_price=None, status="new")]
    broker = (AlpacaCryptoBroker(market.cache_dir, trading_client=client, quote_client=SwingAlpacaQuotes())
              if problem != "missing_keys" else None)
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, broker=broker, notifications=notices,
                              stock_broker=SimpleNamespace(read_account_identity=lambda: "STOCK"))
    report = await sleeve.run_daily(NOW)
    expected = {"missing_keys": "crypto_keys", "same_account": "crypto_account"}.get(problem, "mismatch")
    assert report.cause_code == expected
    assert report.buys == report.sells == [] and client.orders == {}
    assert await env.ledger.cash("crypto") == 15000 and await env.ledger.positions("crypto") == []
    assert [(key, cause) for key, cause, _ in notices.reports] == [("problem:crypto:run", expected)]
    if problem == "mismatch":
        assert notices.reports[0][2]["mismatches"] == [{"symbol": "AAA/USDT", "recorded": 0, "alpaca": 1}]
    elif problem == "foreign_order":
        assert notices.reports[0][2]["foreign_orders"] == ["AAA/USDT"]


class PublicSession:
    """Exercise the real public-data adapter without opening a network connection."""

    def __init__(self, timeout_pair=None, http400_pair=None, http400_body=b'{"code": -1120}',
                 *, bases=("AAA", "币安人生", "INVALID", "BTC"), history_faults=None, ticker_error=None):
        self.calls = []
        self.timeout_pair = timeout_pair
        self.http400_pair, self.http400_body = http400_pair, http400_body
        self.now = NOW
        self.bases = bases
        self.history_faults = history_faults or {}
        self.ticker_error = ticker_error
        self.quote24 = {base: len(bases) - i for i, base in enumerate(bases)}

    def get(self, url, params, headers, timeout):
        self.calls.append((url, params))
        if url.endswith("exchangeInfo"):
            payload = {"symbols": [{"baseAsset": base, "quoteAsset": "USDT", "status": "TRADING",
                                    "isSpotTradingAllowed": True}
                                   for base in self.bases]}
        elif url.endswith("ticker/24hr"):
            assert params == {}  # Exactly one public all-symbol request per build.
            if self.ticker_error:
                raise self.ticker_error
            payload = [{"symbol": base + "USDT", "quoteVolume": volume}
                       for base, volume in self.quote24.items()]
        elif url.endswith("klines"):
            symbol = params["symbol"]
            assert symbol.isascii()  # Unsupported pairs must be excluded before any request.
            if symbol == "INVALIDUSDT":
                response = requests.Response()
                response.status_code = 400
                response._content = b'{"code": -1121, "msg": "Invalid symbol."}'
                raise requests.HTTPError("Invalid symbol", response=response)
            if symbol == self.http400_pair:
                response = requests.Response()
                response.status_code = 400
                response._content = self.http400_body
                raise requests.HTTPError("Binance data request failed", response=response)
            if symbol == self.timeout_pair:
                raise requests.Timeout("supported candidate timed out")
            fault = self.history_faults.get(symbol[:-4])
            if isinstance(fault, Exception):
                raise fault
            if fault == "undecodable":
                def decode():
                    raise requests.exceptions.JSONDecodeError("undecodable response", "", 0)
                return SimpleNamespace(raise_for_status=lambda: None, json=decode)
            bars = candles(symbol[:-4] + "/USDT", now=self.now,
                           flip=1 if symbol == "AAAUSDT" else 0)
            if fault == "stale":
                bars = bars[:-1]
            elif fault == "gap":
                del bars[250]
            elif fault == "short":
                bars = bars[-179:]
            elif fault == "empty":
                bars = []
            payload = [[int(c.timestamp.timestamp() * 1000), c.open, c.high, c.low,
                        c.close, c.volume, 0, 1000] for c in bars]
            if fault == "invalid":
                payload[-1][4] = "not a number"
        else:
            payload = [{"symbol": base + "USDT", "price": "100"} for base in self.bases]
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)


async def test_monthly_universe_excludes_unsupported_and_invalid_symbol_and_reports(env, tmp_path):
    env.cfg.crypto_swing.universe_size = 2
    session = PublicSession()
    market = BinancePublic(tmp_path / "public", session)
    notices = Notifications()
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    report = await sleeve.run_daily(NOW)
    assert report.ran and report.aborted_reason is None
    assert set(await market.universe(NOW, env.cfg.crypto_swing)) == {"AAA/USDT", "BTC/USDT"}
    assert set(market.tradable_pairs) == {"AAA/USDT", "BTC/USDT"}
    assert set(market.universe_skipped) == {"币安人生/USDT", "INVALID/USDT"}
    assert "Unsupported" in market.universe_skipped["币安人生/USDT"]
    assert "HTTP 400" in market.universe_skipped["INVALID/USDT"]
    assert "-1121" in market.universe_skipped["INVALID/USDT"]
    assert report.universe_skipped == {"count": 2, "examples": market.universe_skipped,
                                       "categories": market.skip_counts()}
    assert [fill["symbol"] for fill in report.buys] == ["AAA/USDT"]
    requested = [params.get("symbol") for _, params in session.calls]
    assert "币安人生USDT" not in requested
    assert requested.count("INVALIDUSDT") == 1
    assert len(notices) == 2
    assert notices[0].html.startswith("✅ <b>Crypto coin list set: 2 coins for November</b>")
    assert "Biggest: AAA, BTC" in notices[0].html
    assert notices[-1].html.startswith("✅ <b>Crypto bought AAA for")
    assert all("/USDT" not in notice.html and "skipped" not in notice.html for notice in notices)
    async with env.db.session() as db_session:
        saved = json.loads(await db_session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_report")))
    assert saved["universe_skipped"] == report.universe_skipped
    view = crypto_view([], {}, {}, saved, enabled=True)
    assert view["last_run"]["attempts"] == 1
    assert view["last_run"]["universe_skipped"] == report.universe_skipped
    legacy = {key: value for key, value in saved.items() if key not in ("attempts", "universe_skipped")}
    assert crypto_view([], {}, {}, legacy, enabled=True)["last_run"]["attempts"] == 1


async def test_monthly_universe_supported_timeout_still_aborts(tmp_path):
    session = PublicSession(timeout_pair="BTCUSDT")
    cache = tmp_path / "public"
    market = BinancePublic(cache, session)
    with pytest.raises(ValueError, match="Monthly universe incomplete: BTC/USDT.*timed out"):
        await market.universe(NOW, CryptoSwingConfig())
    assert not (cache / "universe-2026-11.json").exists()
    assert set(market.universe_skipped) == {"币安人生/USDT", "INVALID/USDT"}


@pytest.mark.parametrize("body", [b'{"code": -1120}', b"undecodable error"])
async def test_monthly_universe_other_http400_aborts_without_excluding(tmp_path, body):
    session = PublicSession(http400_pair="AAAUSDT", http400_body=body)
    cache = tmp_path / "public"
    market = BinancePublic(cache, session)
    with pytest.raises(ValueError, match="Monthly universe incomplete: AAA/USDT"):
        await market.universe(NOW, CryptoSwingConfig())
    assert not (cache / "universe-2026-11.json").exists()
    assert "AAA/USDT" in market.tradable_pairs
    assert "AAA/USDT" not in market.universe_skipped


@pytest.mark.parametrize(("body", "legacy_exclusion"), [
    (b'{"code": -1120}', False), (b"undecodable error", False), (b'{"code": -1120}', True),
])
async def test_held_pair_other_http400_is_missing_day_and_rechecked(env, tmp_path, body, legacy_exclusion):
    env.cfg.crypto_swing.universe_size = 2
    session = PublicSession(http400_body=body)
    cache = tmp_path / "public"
    market = BinancePublic(cache, session)
    await market.universe(NOW, env.cfg.crypto_swing)
    month_cache = cache / "universe-2026-11.json"
    if legacy_exclusion:
        saved = json.loads(month_cache.read_text())
        saved["skipped"]["AAA/USDT"] = "Binance klines HTTP 400 (invalid symbol)"
        saved["members"].remove("AAA/USDT")
        month_cache.write_text(json.dumps(saved))
    await env.ledger.record_fill("crypto", "AAA/USDT", "buy", 10, 100, 0, "seed", NOW)
    session.now = NOW + timedelta(days=1)
    session.http400_pair = "AAAUSDT"
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db)
    report = await sleeve.run_daily(session.now)
    assert report.ran and report.sells == []
    assert "AAA/USDT" in market.tradable_pairs
    assert "AAA/USDT" not in market.universe_skipped
    assert {p.symbol for p in await env.ledger.positions("crypto")} == {"AAA/USDT"}
    async with env.db.session() as db_session:
        state = json.loads(await db_session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "state",
        ).order_by(EventRecord.id.desc()).limit(1)))
    if legacy_exclusion:
        assert "Monthly universe incomplete: AAA/USDT" in report.aborted_reason
        assert "AAA/USDT" not in state["missing"]  # No partial monthly rebuild is used.
    else:
        assert report.aborted_reason is None
        assert "AAA/USDT" in market.universe_errors
        assert "AAA/USDT" not in json.loads(month_cache.read_text())["skipped"]
        assert state["missing"]["AAA/USDT"] == {"count": 1, "date": session.now.date().isoformat()}
    before = sum(params.get("symbol") == "AAAUSDT" for _, params in session.calls)
    session.now += timedelta(days=1)
    session.http400_pair = None
    report = await sleeve.run_daily(session.now)
    assert report.ran and report.aborted_reason is None and report.sells == []
    assert "AAA/USDT" in market.tradable_pairs
    assert "AAA/USDT" not in report.skipped
    assert sum(params.get("symbol") == "AAAUSDT" for _, params in session.calls) > before
    saved = json.loads(month_cache.read_text())
    assert "AAA/USDT" not in saved["skipped"] and "AAA/USDT" in saved["members"]


@pytest.mark.parametrize("faults", [
    {"STALE": "stale", "GAP": "gap", "SHORT": "short"},
    {"STALE": "stale", "GAP": "gap", "SHORT": "short", "EMPTY": "empty",
     "BADDATA": "invalid", "OLD": "stale"},
])
async def test_monthly_universe_skips_low_ranked_bad_history_and_reports(env, tmp_path, faults):
    env.cfg.crypto_swing.universe_size = 2
    session = PublicSession(bases=("AAA", "BTC", "C1", "C2", *faults), history_faults=faults)
    cache = tmp_path / "public"
    market = BinancePublic(cache, session)
    report = await CryptoSwingSleeve(env.cfg, env.ledger, market, env.db).run_daily(NOW)
    assert report.ran and report.aborted_reason is None
    assert await market.universe(NOW, env.cfg.crypto_swing) == ["AAA/USDT", "BTC/USDT"]
    assert set(market.universe_skipped) == {base + "/USDT" for base in faults}
    assert all(market.universe_skipped.values())
    assert "stale" in market.universe_skipped["STALE/USDT"]
    assert "invalid" in market.universe_skipped["GAP/USDT"]
    assert market.universe_skipped["SHORT/USDT"] == "listed 179 days ago"
    assert report.universe_skipped == {
        "count": len(faults), "examples": dict(list(market.universe_skipped.items())[:5]),
        "categories": market.skip_counts(),
    }
    assert len(report.universe_skipped["examples"]) == min(5, len(faults))
    saved = json.loads((cache / "universe-2026-11.json").read_text())
    assert saved["skipped"] == market.universe_skipped
    assert sum(url.endswith("ticker/24hr") for url, _ in session.calls) == 1


async def test_monthly_universe_protected_bad_history_aborts(tmp_path):
    session = PublicSession(bases=("AAA", "BTC", "C1", "GUARD", "LOW"),
                            history_faults={"GUARD": "stale"})
    cache = tmp_path / "public"
    market = BinancePublic(cache, session)
    with pytest.raises(ValueError, match="Monthly universe incomplete: GUARD/USDT: protected top 4"):
        await market.universe(NOW, CryptoSwingConfig(universe_size=2))
    assert "GUARD/USDT" in market.universe_skipped
    assert "GUARD/USDT" in market.tradable_pairs
    assert not (cache / "universe-2026-11.json").exists()


@pytest.mark.parametrize("failure", ["timeout", "connection", "429", "503", "undecodable"])
async def test_monthly_universe_low_ranked_transport_failures_abort(tmp_path, failure):
    if failure == "timeout":
        fault = requests.Timeout("candidate timed out")
    elif failure == "connection":
        fault = requests.ConnectionError("connection failed")
    elif failure.isdigit():
        response = requests.Response()
        response.status_code = int(failure)
        fault = requests.HTTPError(f"HTTP {failure}", response=response)
    else:
        fault = failure
    session = PublicSession(bases=("AAA", "BTC", "C1", "C2", "LOW"),
                            history_faults={"LOW": fault})
    cache = tmp_path / "public"
    market = BinancePublic(cache, session)
    with pytest.raises(ValueError, match="Monthly universe incomplete: LOW/USDT"):
        await market.universe(NOW, CryptoSwingConfig(universe_size=2))
    assert "LOW/USDT" not in market.universe_skipped
    assert not (cache / "universe-2026-11.json").exists()


async def test_monthly_universe_failed_ticker_aborts_before_klines(tmp_path):
    session = PublicSession(ticker_error=requests.Timeout("ticker timed out"))
    cache = tmp_path / "public"
    with pytest.raises(requests.Timeout, match="ticker timed out"):
        await BinancePublic(cache, session).universe(NOW, CryptoSwingConfig(universe_size=2))
    assert not any(url.endswith("klines") for url, _ in session.calls)
    assert not (cache / "universe-2026-11.json").exists()


@pytest.mark.parametrize("bad_volume", [None, "NaN", -1])
async def test_monthly_universe_incomplete_or_invalid_ticker_aborts(tmp_path, bad_volume):
    session = PublicSession(bases=("AAA", "BTC", "LOW"))
    if bad_volume is None:
        del session.quote24["LOW"]
    else:
        session.quote24["LOW"] = bad_volume
    with pytest.raises(ValueError, match="24-hour.*LOW/USDT"):
        await BinancePublic(tmp_path / "public", session).universe(
            NOW, CryptoSwingConfig(universe_size=2))
    assert not any(url.endswith("klines") for url, _ in session.calls)


@pytest.mark.parametrize("pool", [5, 0])
async def test_monthly_universe_candidate_pool_limits_klines(tmp_path, pool):
    session = PublicSession(bases=tuple(f"C{i}" for i in range(10)))
    # Reverse listing order to prove requests follow quote volume, not exchangeInfo order.
    session.quote24 = {base: i + 1 for i, base in enumerate(session.bases)}
    cfg = CryptoSwingConfig(universe_size=2, universe_candidate_pool=pool)
    await BinancePublic(tmp_path / "public", session).universe(NOW, cfg)
    requested = [params["symbol"] for url, params in session.calls if url.endswith("klines")]
    assert requested == [f"C{i}USDT" for i in range(9, 9 - (pool or 10), -1)]
    assert sum(url.endswith("ticker/24hr") for url, _ in session.calls) == 1


async def test_monthly_universe_too_few_eligible_members_aborts(tmp_path):
    session = PublicSession(bases=("AAA", "INVALID"))
    cache = tmp_path / "public"
    with pytest.raises(ValueError, match="only 1 eligible pairs; requires 2"):
        await BinancePublic(cache, session).universe(NOW, CryptoSwingConfig(universe_size=2))
    assert not (cache / "universe-2026-11.json").exists()


async def test_held_quality_skipped_pair_preserves_missing_day_exit_across_restarts(env, tmp_path):
    env.cfg.crypto_swing.universe_size = 2
    session = PublicSession(bases=("AAA", "BTC", "C1", "C2", "STALE"),
                            history_faults={"STALE": "stale"})
    await env.ledger.record_fill("crypto", "STALE/USDT", "buy", 1, 100, 0, "seed", NOW)
    for day in range(3):
        session.now = NOW + timedelta(days=day)
        market = BinancePublic(tmp_path / "public", session)
        report = await CryptoSwingSleeve(env.cfg, env.ledger, market, env.db).run_daily(session.now)
        assert report.ran and report.aborted_reason is None
        assert "STALE/USDT" in market.tradable_pairs
        assert "STALE/USDT" in market.universe_skipped
        assert "STALE/USDT" in report.skipped
        if day < 2:
            assert report.sells == []
            async with env.db.session() as db_session:
                state = json.loads(await db_session.scalar(select(EventRecord.content_snippet).where(
                    EventRecord.source == "v2-crypto", EventRecord.event_type == "state",
                ).order_by(EventRecord.id.desc()).limit(1)))
            assert state["missing"]["STALE/USDT"]["count"] == day + 1
        else:
            assert [fill["symbol"] for fill in report.sells] == ["STALE/USDT"]
    assert sum(url.endswith("ticker/24hr") for url, _ in session.calls) == 1


async def test_aborted_run_retries_after_window_once_through_engine(env):
    market, notices = FakeMarket(), Notifications()
    market.outage = True
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    bootstrap = SimpleNamespace(config=SimpleNamespace(v2=env.cfg), sleeve_ledger=env.ledger,
                                crypto_swing_sleeve=sleeve)
    engine = CryptoSwingEngine(bootstrap)
    assert env.cfg.crypto_swing.retry_minutes == 30
    assert env.cfg.crypto_swing.max_attempts_per_day == 6
    await engine._cycle(NOW)
    assert notices == []
    assert notices.reports[-1][:2] == ("problem:crypto:run", "unknown")
    market.outage = False
    await engine._cycle(NOW + timedelta(minutes=29))
    assert await env.ledger.positions("crypto") == []
    # Restarting the sleeve still observes the durable attempt and cooldown.
    bootstrap.crypto_swing_sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    engine = CryptoSwingEngine(bootstrap)
    retried_at = NOW + timedelta(minutes=30)
    await engine._cycle(retried_at)
    await engine._cycle(NOW + timedelta(hours=2))
    assert len(notices) == 1 and "Ran late, at 3:35 am" in notices[-1].html
    assert "problem:crypto:run" in notices.cleared
    async with env.db.session() as session:
        reports = [json.loads(row) for row in await session.scalars(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_report",
        ).order_by(EventRecord.id))]
        fills = list(await session.scalars(select(SleeveTransaction).where(SleeveTransaction.sleeve == "crypto")))
        claims = list(await session.scalars(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_run")))
    assert [r["attempts"] for r in reports] == [1, 2]
    assert reports[0]["aborted_reason"] and not reports[1]["aborted_reason"]
    assert len(reports[1]["buys"]) == len(fills) == len(claims) == 1
    assert fills[0].at.replace(tzinfo=UTC) == retried_at
    assert json.loads(claims[0]) == {"attempts": 2, "last_attempt_at": retried_at.isoformat(),
                                    "status": "completed", "has_fills": True}


async def test_retry_attempts_exhausted_notifies_once_across_restart(env):
    env.cfg.crypto_swing.max_attempts_per_day = 3
    market, notices = FakeMarket(), Notifications()
    market.outage = True
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    for attempt in range(1, 4):
        report = await sleeve.run_daily(NOW + timedelta(minutes=30 * (attempt - 1)))
        assert report.ran and report.attempts == attempt and report.aborted_reason
        assert notices == [] and len(notices.reports) == attempt
    market.outage = False
    restarted = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    assert not (await restarted.run_daily(NOW + timedelta(hours=2))).ran
    assert not (await restarted.run_daily(NOW + timedelta(hours=3))).ran
    assert notices == []
    assert all(key == "problem:crypto:run" and cause == "unknown"
               and facts["raw_text"] == "public data unavailable"
               for key, cause, facts in notices.reports)
    assert await env.ledger.positions("crypto") == []
    async with env.db.session() as session:
        claim = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_run")))
    assert claim["attempts"] == 3 and claim["status"] == "aborted" and not claim["has_fills"]


async def test_committed_fill_followed_by_failure_never_retries(env, monkeypatch):
    market, notices = FakeMarket(), Notifications()
    market.outage = True
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    assert (await sleeve.run_daily(NOW)).aborted_reason == "public data unavailable"
    market.outage = False
    original_fill = env.ledger.record_fill

    async def commit_then_fail(*args, **kwargs):
        await original_fill(*args, **kwargs)
        raise OSError("failed after durable fill")

    monkeypatch.setattr(env.ledger, "record_fill", commit_then_fail)
    report = await sleeve.run_daily(NOW + timedelta(minutes=30))
    assert report.aborted_reason == "failed after durable fill"
    assert report.buys == report.sells == []
    monkeypatch.setattr(env.ledger, "record_fill", original_fill)
    restarted = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    assert not (await restarted.run_daily(NOW + timedelta(minutes=60))).ran
    assert not (await restarted.run_daily(NOW + timedelta(hours=3))).ran
    async with env.db.session() as session:
        fills = list(await session.scalars(select(SleeveTransaction).where(SleeveTransaction.sleeve == "crypto")))
        claim = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_run")))
    assert len(fills) == 1 and len(notices) == 1
    assert notices[-1].html.startswith("⚠️ <b>Crypto bought AAA for")
    assert "The check stopped: an unexpected error" in notices[-1].html
    assert "failed after durable fill" not in notices[-1].html and "/USDT" not in notices[-1].html
    assert notices.reports[-1][2]["raw_text"] == "failed after durable fill"
    assert claim["attempts"] == 2 and claim["status"] == "aborted" and claim["has_fills"]


async def test_retry_with_partial_fills_notifies_and_blocks_further_retries(env, monkeypatch):
    market, notices = FakeMarket(("AAA/USDT", "BBB/USDT")), Notifications()
    market.outage = True
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    first = await sleeve.run_daily(NOW)
    assert first.aborted_reason == "public data unavailable" and first.buys == []
    market.outage = False
    original_fill = env.ledger.record_fill

    async def fail_bbb(sleeve, symbol, *args, **kwargs):
        if symbol == "BBB/USDT":
            raise OSError("BBB/USDT fill failed")
        await original_fill(sleeve, symbol, *args, **kwargs)

    monkeypatch.setattr(env.ledger, "record_fill", fail_bbb)
    report = await sleeve.run_daily(NOW + timedelta(minutes=30))
    assert report.attempts == 2 and report.aborted_reason == "BBB/USDT fill failed"
    assert [fill["symbol"] for fill in report.buys] == ["AAA/USDT"]
    assert len(notices) == 1 and "The check stopped: an unexpected error" in notices[-1].html
    assert "/USDT" not in notices[-1].html and "fill failed" not in notices[-1].html
    restarted = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    assert not (await restarted.run_daily(NOW + timedelta(hours=1))).ran
    assert not (await restarted.run_daily(NOW + timedelta(hours=3))).ran
    assert len(notices) == 1
    assert {p.symbol for p in await env.ledger.positions("crypto")} == {"AAA/USDT"}


async def test_legacy_aborted_claim_without_fills_retries_as_attempt_two(env):
    old_report = {"date": NOW.date().isoformat(), "ran": True, "sells": [], "buys": [],
                  "skipped": {}, "aborted_reason": "Monthly universe incomplete"}
    async with env.db.session() as session:
        session.add(EventRecord(source="v2-crypto", event_type="daily_run", headline=old_report["date"],
                                content_snippet="claimed before fills", acted_on=True, created_at=NOW))
        session.add(EventRecord(source="v2-crypto", event_type="daily_report", headline=old_report["date"],
                                content_snippet=json.dumps(old_report), acted_on=True,
                                created_at=NOW + timedelta(minutes=5)))
        await session.commit()
    notices = Notifications()
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, FakeMarket(), env.db, notifications=notices)
    assert not (await sleeve.run_daily(NOW + timedelta(minutes=29))).ran
    retried_at = NOW + timedelta(minutes=30)
    report = await sleeve.run_daily(retried_at)
    assert report.ran and report.attempts == 2 and report.aborted_reason is None
    assert len(report.buys) == 1
    assert len(notices) == 1 and "Ran late, at 3:35 am" in notices[0].html
    assert not (await sleeve.run_daily(NOW + timedelta(hours=2))).ran
    async with env.db.session() as session:
        claims = list(await session.scalars(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_run")))
        saved = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_report",
        ).order_by(EventRecord.id.desc()).limit(1)))
    assert len(claims) == 1
    assert json.loads(claims[0]) == {"attempts": 2, "last_attempt_at": retried_at.isoformat(),
                                    "status": "completed", "has_fills": True}
    assert saved == asdict(report)


async def test_top_ranked_young_listing_skips_without_guard(tmp_path):
    session = PublicSession(bases=("AAA", "BTC", "SHORT", "C1"), history_faults={"SHORT": "short"})
    market = BinancePublic(tmp_path / "public", session)
    assert await market.universe(NOW, CryptoSwingConfig(universe_size=2)) == ["AAA/USDT", "BTC/USDT"]
    assert market.universe_skipped["SHORT/USDT"] == "listed 179 days ago"
    assert market.skip_counts()["young listing"] == 1
    assert market.universe_warnings == []


async def test_guard_attempts_bound_stale_history_and_keep_warning_once(env, tmp_path):
    env.cfg.crypto_swing.universe_size = 2
    session = PublicSession(bases=("AAA", "GUARD", "BTC"), history_faults={"GUARD": "stale"})
    notices = Notifications()
    for attempt in range(1, 5):
        market = BinancePublic(tmp_path / "public", session)
        sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
        report = await sleeve.run_daily(NOW + timedelta(minutes=30 * (attempt - 1)))
        assert report.attempts == attempt
        if attempt <= 3:
            assert "protected top 4" in report.aborted_reason
            assert report.universe_warnings == []
        else:
            assert report.aborted_reason is None
            assert len(report.universe_warnings) == 1
            assert "WARNING" in report.universe_warnings[0] and "GUARD/USDT" in report.universe_warnings[0]
            assert report.universe_skipped["categories"]["data quality"] == 1
    assert len(notices.lines) == 1 and "price data was broken" in next(iter(notices.lines.values())).html
    assert sum(notice.key == "crypto:coinlist:2026-11" for notice in notices) == 1
    session.now += timedelta(days=1)
    restarted = CryptoSwingSleeve(env.cfg, env.ledger, BinancePublic(tmp_path / "public", session),
                                  env.db, notifications=notices)
    next_report = await restarted.run_daily(session.now)
    assert next_report.attempts == 1 and next_report.aborted_reason is None
    assert next_report.universe_warnings == report.universe_warnings
    assert len(notices.lines) == 1 and "price data was broken" in next(iter(notices.lines.values())).html
    assert sum(notice.key == "crypto:coinlist:2026-11" for notice in notices) == 1
    async with env.db.session() as db_session:
        saved = json.loads(await db_session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_report",
        ).order_by(EventRecord.id.desc()).limit(1)))
    assert saved["universe_warnings"] == next_report.universe_warnings


async def test_relaxed_guard_warning_survives_later_build_failure_and_resets_next_day(env, tmp_path):
    env.cfg.crypto_swing.universe_size = 2
    env.cfg.crypto_swing.universe_guard_attempts = 0
    session = PublicSession(bases=("AAA", "GUARD", "BTC", "LOW"),
                            history_faults={"GUARD": "stale", "LOW": requests.Timeout("timeout")})
    notices = Notifications()
    for attempt in (1, 2):
        sleeve = CryptoSwingSleeve(env.cfg, env.ledger, BinancePublic(tmp_path / "public", session),
                                  env.db, notifications=notices)
        report = await sleeve.run_daily(NOW + timedelta(minutes=30 * (attempt - 1)))
        assert report.aborted_reason and report.universe_warnings
    assert len(notices.lines) == 1 and "price data was broken" in next(iter(notices.lines.values())).html
    assert not any(notice.key.startswith("crypto:coinlist:") for notice in notices)
    assert not (tmp_path / "public" / "universe-2026-11.json").exists()
    # A new UTC day starts a new guard budget, including after a restart.
    env.cfg.crypto_swing.universe_guard_attempts = 3
    session.now += timedelta(days=1)
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, BinancePublic(tmp_path / "public", session),
                              env.db, notifications=notices)
    report = await sleeve.run_daily(session.now)
    assert report.attempts == 1 and "protected top 4" in report.aborted_reason
    assert report.universe_warnings == []


@pytest.mark.parametrize("ticker_volume", [None, "not a number", 999999])
async def test_noncrypto_filtered_before_ranking_and_candidate_cap(tmp_path, ticker_volume):
    session = PublicSession(bases=("AAA", "STOCKB", "BTC"), history_faults={"STOCKB": "empty"})
    if ticker_volume is None:
        del session.quote24["STOCKB"]
    else:
        session.quote24["STOCKB"] = ticker_volume
    market = BinancePublic(tmp_path / "public", session)
    cfg = CryptoSwingConfig(universe_size=2, universe_candidate_pool=2)
    assert await market.universe(NOW, cfg) == ["AAA/USDT", "BTC/USDT"]
    assert market.universe_skipped["STOCKB/USDT"] == "not in the top-200 crypto list by market value"
    assert market.skip_counts()["not crypto"] == 1
    assert "STOCKBUSDT" not in [params.get("symbol") for _, params in session.calls]


@pytest.mark.parametrize("count", [None, 99])
async def test_market_value_unavailable_aborts_without_static(tmp_path, monkeypatch, count):
    async def unavailable(*args):
        return None if count is None else ([f"C{i}/USDT" for i in range(count)], [])

    monkeypatch.setattr(crypto_universe, "_fetch_from_coinpaprika", unavailable)
    monkeypatch.setattr(crypto_universe, "_fetch_from_coingecko", unavailable)
    monkeypatch.setattr(crypto_universe, "get_crypto_universe",
                        lambda: pytest.fail("strict asset gate used static fallback"))
    monkeypatch.setattr(crypto_universe, "_cached_universe", (["AAA/USDT"], ["BTC/USDT"]))
    session = PublicSession(bases=("AAA", "BTC"))
    with pytest.raises(OSError, match="market-value"):
        await BinancePublic(tmp_path / "public", session).universe(NOW, CryptoSwingConfig(universe_size=2))
    assert not any(url.endswith(("ticker/24hr", "klines")) for url, _ in session.calls)
    assert not (tmp_path / "public" / "universe-2026-11.json").exists()


async def test_config_exclusions_apply_before_ranking_and_validate_regex(tmp_path):
    with pytest.raises(ValidationError, match="exclude_base_regex"):
        CryptoSwingConfig(exclude_base_regex="[")
    cfg = CryptoSwingConfig(universe_size=2, universe_candidate_pool=2,
                            exclude_bases=[" aaa ", "AAA"], exclude_base_regex=r"B$")
    assert cfg.exclude_bases == ["AAA"]
    session = PublicSession(bases=("AAA", "TOKENB", "BTC", "C1"))
    session.quote24["AAA"] = "invalid excluded volume"
    del session.quote24["TOKENB"]
    market = BinancePublic(tmp_path / "public", session)
    assert await market.universe(NOW, cfg) == ["BTC/USDT", "C1/USDT"]
    assert market.skip_counts()["excluded"] == 2
    assert market.universe_skip_categories["TOKENB/USDT"] == "excluded"
    assert {"AAA/USDT", "TOKENB/USDT"} <= market.tradable_pairs
    defaults = CryptoSwingConfig()
    assert defaults.universe_guard_attempts == 3 and defaults.market_cap_pool == 200
    assert defaults.exclude_bases == ["XAUT", "PAXG", "SOXLB", "SOXSB", "NVDAB", "SPCXB",
                                      "MUB", "ARTYB", "USD1", "U", "RLUSD", "RWUSD"]


async def test_alpaca_universe_filters_before_ranking_and_keeps_offered_slots(tmp_path):
    session = PublicSession(bases=("AAA", "BBB", "BTC"))
    market = BinancePublic(tmp_path / "public", session)
    cfg = CryptoSwingConfig(universe_size=2, universe_candidate_pool=2)
    assert await market.universe(NOW, cfg) == ["AAA/USDT", "BBB/USDT"]
    offered = {"BBB/USDT", "BTC/USDT"}
    members = await market.universe(NOW, cfg, offered=offered)
    assert members == ["BBB/USDT", "BTC/USDT"]
    assert decide(dict.fromkeys(["AAA/USDT", *members], 1), set(), members, {}, False, cfg).buys == members
    assert market.universe_skipped["AAA/USDT"] == "Not offered by Alpaca"
    assert (tmp_path / "public" / "universe-alpaca-2026-11.json").exists()
    # A changed account asset list rebuilds its membership during the same month.
    assert await market.universe(NOW, cfg, offered={"AAA/USDT", "BTC/USDT"}) == ["AAA/USDT", "BTC/USDT"]
    assert await market.universe(NOW, cfg, offered={"BTC/USDT"}) == ["BTC/USDT"]


async def test_cached_members_rechecked_without_refill_or_false_delisting(tmp_path, monkeypatch):
    session = PublicSession(bases=("AAA", "BTC", "C1", "STOCKB"))
    cache = tmp_path / "public"
    cfg = CryptoSwingConfig(universe_size=2)
    market = BinancePublic(cache, session)
    assert await market.universe(NOW, cfg) == ["AAA/USDT", "BTC/USDT"]
    original_build = market.universe_build
    # Tightening policy cannot leave the previously selected member eligible.
    cfg.exclude_bases.append("AAA")
    restarted = BinancePublic(cache, session)
    assert await restarted.universe(NOW, cfg) == ["BTC/USDT"]
    assert "AAA/USDT" in restarted.tradable_pairs
    assert restarted.universe_build == original_build
    cfg.exclude_bases.remove("AAA")
    assert await restarted.universe(NOW, cfg) == ["BTC/USDT"]
    assert "AAA/USDT" not in restarted.universe_skipped

    async def changed_list(limit):
        return ["STOCKB", *[f"C{i}" for i in range(200)]]

    monkeypatch.setattr("mrmrktkt.crypto_swing.market.fetch_crypto_market_cap_bases", changed_list)
    assert await restarted.universe(NOW, cfg) == []
    assert "STOCKB/USDT" not in restarted.universe_skipped  # Reclassify old skips each time.
    assert "BTC/USDT" in restarted.tradable_pairs
    assert sum(url.endswith("ticker/24hr") for url, _ in session.calls) == 1


async def test_unsafe_old_monthly_cache_rebuilt_with_asset_gate(tmp_path):
    cache = tmp_path / "public"
    cache.mkdir()
    (cache / "universe-2026-11.json").write_text(json.dumps({"members": ["STOCKB/USDT"], "skipped": {}}))
    session = PublicSession(bases=("AAA", "STOCKB", "BTC"))
    market = BinancePublic(cache, session)
    assert await market.universe(NOW, CryptoSwingConfig(universe_size=2)) == ["AAA/USDT", "BTC/USDT"]
    assert market.skip_counts()["not crypto"] == 1
    assert "STOCKBUSDT" not in [params.get("symbol") for _, params in session.calls]


async def test_monthly_notice_survives_postbuild_failure_and_restart(env, tmp_path, monkeypatch):
    env.cfg.crypto_swing.universe_size = 2
    session = PublicSession(bases=("AAA", "BTC", "SHORT", "STOCKB", "SOXLB", "币安人生", "C1", "LOW"),
                            history_faults={"SHORT": "short", "LOW": "stale"})
    market = BinancePublic(tmp_path / "public", session)
    notices = Notifications()

    async def no_prices(pairs):
        raise OSError("prices unavailable after build")

    monkeypatch.setattr(market, "last_prices", no_prices)
    report = await CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices).run_daily(NOW)
    assert report.aborted_reason == "prices unavailable after build"
    expected_counts = {"not crypto": 1, "excluded": 1, "young listing": 1,
                       "data quality": 1, "unsupported symbol": 1}
    assert report.universe_skipped["categories"] == expected_counts
    monthly = [notice for notice in notices if notice.key == "crypto:coinlist:2026-11"]
    assert len(monthly) == 1 and "Biggest: AAA, BTC" in monthly[0].html
    assert "skipped" not in monthly[0].html and "/USDT" not in monthly[0].html
    assert monthly[0].metadata["coinlist_members"] == ["AAA/USDT", "BTC/USDT"]
    restarted = CryptoSwingSleeve(env.cfg, env.ledger, BinancePublic(tmp_path / "public", session),
                                  env.db, notifications=notices)
    assert (await restarted.run_daily(NOW + timedelta(minutes=30))).aborted_reason is None
    assert sum(notice.key == "crypto:coinlist:2026-11" for notice in notices) == 1


async def test_strict_market_value_fallback_deduplication_and_cache(monkeypatch):
    calls = []
    clock = [100000.0]

    async def paprika(first, second):
        calls.append(("paprika", first))
        return (["BTC/USDT"] * 200, [])  # Duplicates cannot satisfy the minimum.

    async def gecko(first, second):
        calls.append(("gecko", first))
        return ([" btc/usdt ", "BTC/USDT", *[f"C{i}/USDT" for i in range(250)]], [])

    monkeypatch.setattr(crypto_universe, "_fetch_from_coinpaprika", paprika)
    monkeypatch.setattr(crypto_universe, "_fetch_from_coingecko", gecko)
    monkeypatch.setattr(crypto_universe.time, "time", lambda: clock[0])
    result = await crypto_universe.fetch_crypto_market_cap_bases(200)
    assert result == ["BTC", *[f"C{i}" for i in range(199)]]
    result.clear()  # Caller mutations cannot poison cache contents.
    assert len(await crypto_universe.fetch_crypto_market_cap_bases(200)) == 200
    assert calls == [("paprika", 200), ("gecko", 200)]
    assert len(await crypto_universe.fetch_crypto_market_cap_bases(100)) == 100
    assert calls[-2:] == [("paprika", 100), ("gecko", 100)]
    clock[0] += 86400
    assert len(await crypto_universe.fetch_crypto_market_cap_bases(200)) == 200
    assert len(calls) == 6

    async def unavailable(*args):
        return None

    clock[0] += 86400
    monkeypatch.setattr(crypto_universe, "_fetch_from_coinpaprika", unavailable)
    monkeypatch.setattr(crypto_universe, "_fetch_from_coingecko", unavailable)
    with pytest.raises(OSError):
        await crypto_universe.fetch_crypto_market_cap_bases(200)
    assert len(calls) == 6  # Expired successful cache never becomes fallback data.


@pytest.mark.parametrize("provider", [0, 1])
async def test_market_value_providers_sort_rank_and_filter_assets(monkeypatch, fake_market_value_providers,
                                                                provider):
    names = ["USDC", "WBTC", "AAA", "BBB", "WRAPPEDCOIN", *[f"C{i}" for i in range(110)]]
    payload = [{"symbol": base, "id": "wrapped-coin" if base == "WRAPPEDCOIN" else f"coin-{base.lower()}",
                "rank": rank, "market_cap_rank": rank, "quotes": {"USD": {"price": 100}},
                "current_price": 100} for rank, base in enumerate(names, 1)]
    payload.reverse()

    class Response:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def json(self):
            return payload

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def get(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr(crypto_universe.aiohttp, "ClientSession", Session)
    result = await fake_market_value_providers[provider](100, 0)
    assert result is not None
    assert result[0] == ["AAA/USDT", "BBB/USDT", *[f"C{i}/USDT" for i in range(98)]]
    assert all(base not in result[0] + result[1] for base in
               ["USDC/USDT", "WBTC/USDT", "WRAPPEDCOIN/USDT"])


async def test_crypto_receipt_sale_cost_days_purchase_and_quiet_night(env):
    notices = Notifications()
    market = FakeMarket(("AAA/USDT", "BBB/USDT"))
    market.prices["AAA/USDT"] = 120
    market.flips = {"AAA/USDT": -1, "BBB/USDT": 1}
    await env.ledger.record_fill("crypto", "AAA/USDT", "buy", 10, 100, 1,
                                "old-buy", NOW - timedelta(days=12))
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    report = await sleeve.run_daily(NOW)
    assert report.aborted_reason is None
    assert len(report.sells) == len(report.buys) == 1
    assert len(notices) == 1 and notices[0].key == "crypto:trades:2026-11-25"
    assert notices[0].silent
    assert notices[0].html.startswith("✅ <b>Crypto sold AAA: +$198 (+19.8%) · bought BBB</b>")
    assert "AAA: sold for $1,199 after 12 days (it cost $1,001)" in notices[0].html
    assert "BBB: bought for $" in notices[0].html
    assert "1 coin held (max 10)" in notices[0].html
    market.flips = {}
    quiet = await sleeve.run_daily(NOW + timedelta(days=1))
    assert quiet.buys == quiet.sells == [] and len(notices) == 1


async def test_crypto_failed_night_explicit_cause_saved_and_success_clears(env, monkeypatch):
    market, notices = FakeMarket(), Notifications()
    original = market.last_prices

    async def failure(pairs):
        raise with_cause(OSError("private data response"), "prices")

    monkeypatch.setattr(market, "last_prices", failure)
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    report = await sleeve.run_daily(NOW)
    assert report.cause_code == "prices" and notices == []
    assert notices.reports[-1][:2] == ("problem:crypto:run", "prices")
    assert notices.reports[-1][2]["raw_text"] == "private data response"
    async with env.db.session() as session:
        saved = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_report")))
    assert saved["cause_code"] == "prices"
    monkeypatch.setattr(market, "last_prices", original)
    assert (await sleeve.run_daily(NOW + timedelta(minutes=30))).aborted_reason is None
    assert "problem:crypto:run" in notices.cleared


async def test_crypto_coin_list_only_changes_and_message_failure_never_aborts(env, monkeypatch):
    market, notices = FakeMarket(), Notifications()
    market.universe_build = {"month": "2026-11", "members": ["AAA/USDT"]}
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notifications=notices)
    first = await sleeve.run_daily(NOW)
    assert first.aborted_reason is None and len(first.buys) == 1
    assert sum(message.key.startswith("crypto:coinlist:") for message in notices) == 1
    market.universe_build = {"month": "2026-12", "members": ["AAA/USDT"]}
    assert (await sleeve.run_daily(NOW + timedelta(days=6))).aborted_reason is None
    assert sum(message.key.startswith("crypto:coinlist:") for message in notices) == 1
    market.universe_build = None
    market.flips = {"AAA/USDT": -1}

    def broken_template(facts):
        raise RuntimeError("message construction failed")

    monkeypatch.setattr(m, "crypto_daily_run", broken_template)
    final = await sleeve.run_daily(NOW + timedelta(days=7))
    assert final.aborted_reason is None and len(final.sells) == 1
    assert await env.ledger.positions("crypto") == []


@pytest.mark.parametrize("recovery", ["deadline", "price", "sold"])
async def test_unpriced_crypto_holding_reports_then_pauses_or_recovers(env, tmp_path, recovery):
    from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker
    from mrmrktkt.dashboard.controls import TradingControl
    from mrmrktkt.dashboard.notifications import NotificationCentre
    from mrmrktkt.storage.models import Sleeve

    class Market(FakeMarket):
        async def universe(self, now, cfg, *, attempt=1, offered=None):
            self.now = now
            return self.pairs

        async def daily_candles(self, pair, limit=500):
            if pair in self.fail:
                raise OSError("Delisted coin has no candles")
            bars = candles(pair, self.now)
            for bar in bars:
                price = (121. if recovery == "deadline" and bar.timestamp.date() >= NOW.date()
                         else 100.)
                bar.open = bar.close = price
                bar.high, bar.low = price + 1, price - 1
            return bars

    class Quotes(SwingAlpacaQuotes):
        def __init__(self):
            super().__init__()
            self.assessments = []

        def get_crypto_latest_quote(self, request):
            self.assessments.append(client.now.date())
            return super().get_crypto_latest_quote(request)

    env.cfg.crypto_swing.mode = "alpaca_paper"
    env.cfg.crypto_swing.underperform_after_days = 1
    await env.ledger.record_fill("crypto", "AAA/USDT", "buy", 2, 100, 0, "seed", NOW)
    market, client, quotes = Market(("BBB/USDT",)), SwingAlpacaClient(quantity=2), Quotes()
    market.prices["AAA/USDT"] = 100.
    broker = AlpacaCryptoBroker(tmp_path / "alpaca", trading_client=client, quote_client=quotes)
    now, sent = NOW, []

    async def sender(message, silent=False):
        sent.append(message)
        return True

    centre = NotificationCentre(env.db, sender, clock=lambda: now)
    writer = TradingControl(ledger=env.ledger)
    await centre.start(run_clock=False)
    await writer.start()
    try:
        for day in range(9):
            now = client.now = NOW + timedelta(days=day)
            if day == 1:
                market.prices.pop("AAA/USDT")
                market.fail.add("AAA/USDT")
                market.untradable.add("AAA/USDT")
            if day == 3 and recovery == "price":
                market.prices["AAA/USDT"] = 105.  # Still delisted and without indicator history.
            if day == 3 and recovery == "sold":
                quotes.available = True
            # A fresh sleeve and monitor exercise persisted assessment counts.
            sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, broker=broker,
                                      notifications=centre,
                                      stock_broker=SimpleNamespace(read_account_identity=lambda: "STOCK"))
            report = await sleeve.run_daily(now)
            await centre.flush()
            assert report.aborted_reason is None and report.buys == []
            problems = [p for p in centre.open_problems() if p["cause"] == "valuation_unavailable"]
            if day < 2:
                assert problems == []
            elif day == 2:
                assert len(problems) == 1
                assert problems[0]["facts"]["symbols"] == ["AAA/USDT"]
                assert problems[0]["facts"]["days"] == 2
                assert sum("no usable price for 2 days" in msg and "AAA" in msg for msg in sent) == 1
            elif recovery != "deadline":
                assert problems == []
            if recovery == "deadline" and day >= 7:
                assert await env.ledger.state("crypto") == "paused" and writer.is_paused("crypto")
                assert not await sleeve._order_allowed("buy")
                assert await sleeve._order_allowed("sell")
                assert report.skipped["AAA/USDT"] == "Execution price unavailable"
                assert now.date() in quotes.assessments  # Protective sale tried after the pause.
            else:
                assert await env.ledger.state("crypto") == "active"
            async with env.db.session() as session:
                metadata = json.loads(await session.scalar(select(EventRecord.content_snippet).where(
                    EventRecord.event_type == "crypto_benchmark",
                    EventRecord.headline == f"crypto:{now.date()}",
                ).order_by(EventRecord.id.desc()).limit(1)))
                assert metadata["market_complete"] and metadata["benchmark_complete"]
                assert metadata["value_complete"] == (day == 0 or recovery != "deadline" and day >= 3)
                if recovery == "deadline" and day >= 7:
                    account = await session.get(Sleeve, "crypto")
                    assert account.state_reason == "valuation unavailable at required assessment"
                    row = await session.get(SleeveDaily, ("crypto", now.date().isoformat()))
                    assert row.benchmark_index == pytest.approx(121.)
        if recovery == "deadline":
            assert sum("Crypto paused for buying: a holding could not be valued for 7 days" in msg
                       and "AAA" in msg for msg in sent) == 1
        else:
            assert not any("paused for buying" in msg for msg in sent)
            assert any("holding price problem is resolved" in msg for msg in sent)
        if recovery == "sold":
            assert await env.ledger.positions("crypto") == [] and len(client.orders) == 1
    finally:
        await sleeve.flush_notifications()
        await sleeve.monitor.flush_notifications()
        await writer.stop()
        await centre.stop()


class FixedListSession(PublicSession):
    """Public HTTP boundary with long uptrends and controllable daily closes."""

    def __init__(self, *, bases=("AAA", "ETH", "BTC"), flips=None, history_faults=None):
        super().__init__(bases=bases, history_faults=history_faults,
                         ticker_error=AssertionError("Fixed coins do not need volume ranking"))
        self.flips = flips or {}
        self.next_closes = {}

    def bars(self, base):
        bars = candles(base + "/USDT", self.now, flip=self.flips.get(base, 0))
        if self.next_closes:
            for bar in bars:
                if bar.timestamp.date() >= NOW.date() - timedelta(days=1):
                    price = self.next_closes[base] if bar.timestamp.date() >= NOW.date() else 100
                    bar.open = bar.close = price
                    bar.high, bar.low = price + 1, price - 1
        return bars

    def get(self, url, params, headers, timeout):
        if url.endswith("klines") and params["symbol"][:-4] not in self.history_faults:
            self.calls.append((url, params))
            bars = self.bars(params["symbol"][:-4])
            payload = [[int(c.timestamp.timestamp() * 1000), c.open, c.high, c.low,
                        c.close, c.volume, 0, 1000] for c in bars]
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)
        return super().get(url, params, headers, timeout)


class FixedListAlpacaClient(SwingAlpacaClient):
    """SDK fills preserve the account balances used by real reconciliation."""

    def __init__(self, *, offered=("BTC", "ETH"), inactive=()):
        super().__init__()
        self.offered, self.inactive = offered, set(inactive)
        self.holdings, self.submitted = {}, []

    def get_all_assets(self, request):
        assets = [self.asset(base + "/USD") for base in self.offered]
        for asset in assets:
            if asset.symbol.split("/")[0] in self.inactive:
                asset.status, asset.tradable = "inactive", False
        return assets

    def get_all_positions(self):
        return [SimpleNamespace(symbol=symbol.replace("/", ""), qty=str(quantity),
                                asset_class="crypto")
                for symbol, quantity in self.holdings.items() if quantity]

    def submit_order(self, request):
        self.submitted.append(request)
        assert request.symbol.split("/")[0] in set(self.offered) - self.inactive
        assert request.time_in_force.value == "gtc" and request.type.value == "market"
        if request.side.value == "buy":
            assert request.qty is None and request.notional is not None
            quantity = request.notional / 100
            self.holdings[request.symbol] = self.holdings.get(request.symbol, 0) + quantity
        else:
            assert request.notional is None
            quantity = request.qty
            self.holdings[request.symbol] -= quantity
        order = SimpleNamespace(id=str(len(self.orders) + 1), client_order_id=request.client_order_id,
                                symbol=request.symbol, side=request.side, qty=request.qty,
                                notional=request.notional, filled_qty=quantity,
                                filled_avg_price=100, status="filled", filled_at=self.now)
        self.orders[request.client_order_id] = order
        return order


def test_fixed_list_config_defaults_and_legacy_empty_list():
    single = CryptoSwingConfig(coins=["BTC"])
    assert (single.max_positions, single.slot_pct) == (1, 100)
    assert CryptoSwingConfig(coins=["BTC"], slot_pct=100).model_dump() == single.model_dump()
    assert CryptoSwingConfig.model_validate(single.model_dump()) == single
    cfg = CryptoSwingConfig(coins=[" btc ", "eth", "BTC"])
    assert cfg.coins == ["BTC", "ETH"]
    assert (cfg.max_positions, cfg.slot_pct) == (2, 50)
    assert CryptoSwingConfig(coins=["BTC", "ETH"], max_positions=1).slot_pct == 50
    assert CryptoSwingConfig(coins=["BTC", "ETH"], slot_pct=20).max_positions == 2
    three = CryptoSwingConfig(coins=["BTC", "ETH", "SOL"])
    assert (three.max_positions, three.slot_pct) == (3, pytest.approx(100 / 3))
    ten = CryptoSwingConfig(coins=[f"C{i}" for i in range(10)])
    assert (ten.max_positions, ten.slot_pct) == (10, 10)
    legacy = CryptoSwingConfig()
    assert CryptoSwingConfig(coins=[]).model_dump() == legacy.model_dump()
    assert (legacy.coins, legacy.max_positions, legacy.slot_pct, legacy.universe_size) == ([], 10, 10, 20)


def test_fixed_list_config_caps_and_total_allocation():
    for values in (
        {"coins": ["BTC", "ETH"], "slot_pct": 50.01},
        {"coins": [], "slot_pct": 10.01},
        {"coins": ["BTC", "ETH"], "max_positions": 3, "slot_pct": 40},
        {"coins": [f"C{i}" for i in range(11)]},
        {"coins": ["BTC", "ETH"], "max_positions": 11, "slot_pct": 1},
        {"coins": ["BTC", "ETH"], "slot_pct": 0},
        {"coins": ["BTC/USDT", "ETH"]},
        {"coins": ["BTC"], "slot_pct": 100.01},
    ):
        with pytest.raises(ValidationError):
            CryptoSwingConfig(**values)
    assert CryptoSwingConfig(coins=["BTC"], slot_pct=50).max_positions == 1
    cfg = CryptoSwingConfig(coins=["BTC", "ETH"], max_positions=4, slot_pct=25)
    assert cfg.slot_pct * cfg.max_positions == 100


async def test_fixed_list_buys_existing_uptrend_half_slots_and_exits_when_paused(env, tmp_path, monkeypatch):
    async def unavailable(*args):
        raise OSError("Market-value ranking is unavailable")

    monkeypatch.setattr(crypto_universe, "_fetch_from_coinpaprika", unavailable)
    monkeypatch.setattr(crypto_universe, "_fetch_from_coingecko", unavailable)
    env.cfg.crypto_swing = CryptoSwingConfig(enabled=True, coins=["BTC", "ETH"], universe_size=1)
    session = FixedListSession(flips={"AAA": 1})
    market = BinancePublic(tmp_path / "public", session)
    sent = []

    async def notify(message):
        sent.append(message)

    for base in ("BTC", "ETH"):
        indicator = compute_ut_bot(session.bars(base), key_value=2, atr_period=10, use_heikin_ashi=True)
        assert indicator.position == 1 and indicator.signal == 0
        assert indicator.days_since_flip is None or indicator.days_since_flip > 1
    cfg = env.cfg.crypto_swing
    direct = decide({"AAA/USDT": 1, "BTC/USDT": 0, "ETH/USDT": 0}, set(),
                    ["AAA/USDT", "BTC/USDT", "ETH/USDT"], {}, False, cfg,
                    states={"AAA/USDT": 1, "BTC/USDT": 1, "ETH/USDT": 1})
    assert direct.buys == ["BTC/USDT", "ETH/USDT"]
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, notify=notify)
    first = await sleeve.run_daily(NOW)
    assert first.aborted_reason is None
    assert [fill["symbol"] for fill in first.buys] == ["BTC/USDT", "ETH/USDT"]
    value = 15000
    for fill in first.buys:
        assert fill["quantity"] * fill["price"] + fill["fees"] == pytest.approx(value / 2, abs=0.000002)
        value -= fill["fees"]
    assert await env.ledger.cash("crypto") >= 0
    assert any("Crypto now follows 2 coins: BTC, ETH" in message.html for message in sent)
    receipt = next(message for message in sent if message.key.startswith("crypto:trades:"))
    assert "trends are up" in receipt.html and "turned up" not in receipt.html
    assert not list((tmp_path / "public").glob("universe-*.json"))
    assert not any(url.endswith("ticker/24hr") for url, _ in session.calls)

    await env.ledger.set_state("crypto", "paused", "operator pause")
    session.now, session.flips["BTC"] = NOW + timedelta(days=1), -1
    restarted = CryptoSwingSleeve(env.cfg, env.ledger, BinancePublic(tmp_path / "public", session),
                                  env.db, notify=notify)
    second = await restarted.run_daily(session.now)
    assert second.aborted_reason is None and second.buys == []
    assert [fill["symbol"] for fill in second.sells] == ["BTC/USDT"]
    assert {position.symbol for position in await env.ledger.positions("crypto")} == {"ETH/USDT"}
    assert sum("Crypto now follows" in message.html for message in sent) == 1
    env.cfg.crypto_swing = CryptoSwingConfig(enabled=True, coins=["ETH", "BTC"])
    session.now += timedelta(days=1)
    changed = CryptoSwingSleeve(env.cfg, env.ledger, BinancePublic(tmp_path / "public", session),
                               env.db, notify=notify)
    assert (await changed.run_daily(session.now)).aborted_reason is None
    assert sum("Crypto now follows" in message.html for message in sent) == 2
    assert any("Crypto now follows 2 coins: ETH, BTC" in message.html for message in sent)


async def test_fixed_list_half_slot_is_capped_by_remaining_cash(env, tmp_path):
    env.cfg.crypto_swing = CryptoSwingConfig(enabled=True, coins=["BTC", "ETH"])
    await env.ledger.record_fill("crypto", "ETH/USDT", "buy", 140, 100, 0,
                                "seed", NOW - timedelta(days=1))
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger,
                              BinancePublic(tmp_path / "public", FixedListSession()), env.db)
    before = await env.ledger.cash("crypto")
    report = await sleeve.run_daily(NOW)
    assert report.aborted_reason is None and len(report.buys) == 1
    fill = report.buys[0]
    assert fill["symbol"] == "BTC/USDT" and before == 1000
    assert fill["quantity"] * fill["price"] + fill["fees"] == pytest.approx(before, abs=0.000002)
    assert 0 <= await env.ledger.cash("crypto") < 0.000002
    assert {position.symbol for position in await env.ledger.positions("crypto")} == {"BTC/USDT", "ETH/USDT"}


@pytest.mark.parametrize("problem", ["missing_asset", "inactive_asset", "short_history", "missing_history"])
async def test_fixed_list_unusable_coin_reported_while_other_coin_trades(env, tmp_path, problem):
    from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker

    broker_mode = problem.endswith("asset")
    env.cfg.crypto_swing = CryptoSwingConfig(enabled=True, coins=["ETH", "BTC"],
                                            mode="alpaca_paper" if broker_mode else "paper")
    faults = ({"ETH": "short"} if problem == "short_history" else
              {"ETH": OSError("daily candles unavailable")} if problem == "missing_history" else {})
    session = FixedListSession(history_faults=faults)
    market = BinancePublic(tmp_path / "public", session)
    client = FixedListAlpacaClient(offered=("BTC",) if problem == "missing_asset" else ("BTC", "ETH"),
                                   inactive=("ETH",) if problem == "inactive_asset" else ())
    dust = 0.0005 if problem == "inactive_asset" else 0
    if dust:
        await env.ledger.record_fill("crypto", "BTC/USDT", "buy", dust, 100, 0,
                                    "seed-dust", NOW - timedelta(days=1))
        client.holdings["BTC/USD"] = dust
    broker = (AlpacaCryptoBroker(tmp_path / "alpaca", trading_client=client,
                                quote_client=SwingAlpacaQuotes()) if broker_mode else None)
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, market, env.db, broker=broker,
                              stock_broker=SimpleNamespace(read_account_identity=lambda: "STOCK"))
    report = await sleeve.run_daily(NOW)
    assert report.aborted_reason is None and report.sells == []
    assert [fill["symbol"] for fill in report.buys] == ["BTC/USDT"]
    assert {position.symbol for position in await env.ledger.positions("crypto")} == {"BTC/USDT"}
    reason = report.universe_skipped["examples"]["ETH/USDT"]
    assert "ETH" in reason and "ETH" in report.skipped["ETH/USDT"]
    assert report.universe_skipped["count"] == 1
    if broker_mode:
        assert "Alpaca" in reason
        assert client.holdings["BTC/USD"] == pytest.approx(report.buys[0]["quantity"] + dust)
        request = client.submitted[0]
        assert request.qty is None and request.notional == 7500
        assert request.notional * 1.001 <= 15000
    assert not list((tmp_path / "public").glob("universe-*.json"))


async def test_fixed_list_comparison_uses_configured_basket_and_preserves_bitcoin(env, tmp_path):
    from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker

    env.cfg.crypto_swing = CryptoSwingConfig(enabled=True, coins=["BTC", "ETH"], mode="alpaca_paper",
                                            underperform_after_days=1)
    session = FixedListSession()
    session.next_closes = {"AAA": 900, "BTC": 110, "ETH": 130}
    client = FixedListAlpacaClient(offered=("BTC",))
    broker = AlpacaCryptoBroker(tmp_path / "alpaca", trading_client=client, quote_client=SwingAlpacaQuotes())
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, BinancePublic(tmp_path / "public", session),
                              env.db, broker=broker,
                              stock_broker=SimpleNamespace(read_account_identity=lambda: "STOCK"))
    first = await sleeve.run_daily(NOW)
    assert first.aborted_reason is None and [fill["symbol"] for fill in first.buys] == ["BTC/USDT"]
    session.now = client.now = NOW + timedelta(days=1)
    second = await sleeve.run_daily(session.now)
    assert second.aborted_reason is None and second.buys == second.sells == []
    async with env.db.session() as db_session:
        close = await db_session.get(SleeveDaily, ("crypto", second.date))
        metadata = json.loads(await db_session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-monitor", EventRecord.event_type == "crypto_benchmark",
            EventRecord.headline == f"crypto:{second.date}",
        ).order_by(EventRecord.id.desc()).limit(1)))
        state = json.loads(await db_session.scalar(select(EventRecord.content_snippet).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "state",
        ).order_by(EventRecord.id.desc()).limit(1)))
    assert state["coin_list"] == {
        "mode": "fixed", "coins": ["BTC", "ETH"], "effective_date": first.date}
    assert metadata["universe"] == ["BTC/USDT", "ETH/USDT"]
    assert metadata["benchmark_complete"] and metadata["btc_complete"]
    assert close.benchmark_index == pytest.approx(120)
    assert close.btc_index == pytest.approx(110)
    summary = next(row for row in await sleeve.monitor.summaries() if row["name"] == "crypto")
    assert summary["benchmark_return_pct"] == pytest.approx(20)
    assert summary["btc_return_pct"] == pytest.approx(10)
    assert summary["state"] == "paused" and summary["state_reason"] == "underperformance"


async def test_fixed_list_switch_keeps_old_holding_until_down_and_never_rebuys_it(env, tmp_path):
    market = FakeMarket(("AAA/USDT",))
    initial = await CryptoSwingSleeve(env.cfg, env.ledger, market, env.db).run_daily(NOW)
    assert [fill["symbol"] for fill in initial.buys] == ["AAA/USDT"]
    env.cfg.crypto_swing = CryptoSwingConfig(enabled=True, coins=["BTC", "ETH"])
    session = FixedListSession(flips={"AAA": 1})
    session.now = NOW + timedelta(days=1)
    sleeve = CryptoSwingSleeve(env.cfg, env.ledger, BinancePublic(tmp_path / "public", session), env.db)
    switched = await sleeve.run_daily(session.now)
    assert switched.aborted_reason is None and switched.sells == []
    assert [fill["symbol"] for fill in switched.buys] == ["BTC/USDT"]
    assert switched.skipped["ETH/USDT"] == "no free slot"
    held = await env.ledger.positions("crypto")
    assert {position.symbol for position in held} == {"AAA/USDT", "BTC/USDT"}
    view = crypto_view([asdict(position) for position in held], dict.fromkeys(
        ("AAA/USDT", "BTC/USDT", "ETH/USDT"), 100), {}, asdict(switched),
        enabled=True, cfg=env.cfg.crypto_swing)
    assert {row["pair"] for row in view["positions"]} == {"AAA/USDT", "BTC/USDT"}
    assert [row["pair"] for row in view["universe"]] == ["BTC/USDT", "ETH/USDT"]

    session.now += timedelta(days=1)
    session.flips["AAA"] = -1
    sold = await sleeve.run_daily(session.now)
    assert sold.aborted_reason is None
    assert [fill["symbol"] for fill in sold.sells] == ["AAA/USDT"]
    assert sold.sells[0]["reason"] == "bear state"
    assert [fill["symbol"] for fill in sold.buys] == ["ETH/USDT"]
    session.now += timedelta(days=1)
    session.flips = {"AAA": 1, "BTC": -1}
    last = await sleeve.run_daily(session.now)
    assert last.aborted_reason is None and last.buys == []
    assert [fill["symbol"] for fill in last.sells] == ["BTC/USDT"]
    assert {position.symbol for position in await env.ledger.positions("crypto")} == {"ETH/USDT"}


@pytest.mark.parametrize("fixed", [False, True])
def test_crypto_api_rule_describes_top_coins_and_fixed_list(fixed):
    cfg = CryptoSwingConfig(coins=["ETH", "BTC"] if fixed else [])
    state = {"universe": [{"pair": pair, "state": "bull", "days_since_flip": 30, "volume_rank": rank}
                          for rank, pair in enumerate(("AAA/USDT", "BTC/USDT", "ETH/USDT"), 1)]}
    expected = {"mode": "fixed_list" if fixed else "top_coins",
                "coins": ["ETH", "BTC"] if fixed else [],
                "max_positions": 2 if fixed else 10, "slot_pct": 50 if fixed else 10,
                "entry": "whenever the trend is up" if fixed else "on the day the trend turns up"}
    view = crypto_view([], {}, state, {}, enabled=True, cfg=cfg)
    assert view["rule"] == expected
    assert crypto_view([], {}, state, {}, enabled=True, cfg=cfg.model_dump())["rule"] == expected
    assert [row["pair"] for row in view["universe"]] == (
        ["ETH/USDT", "BTC/USDT"] if fixed else ["AAA/USDT", "BTC/USDT", "ETH/USDT"])
    if not fixed:
        assert crypto_view([], {}, {}, {}, enabled=True)["rule"] == expected
