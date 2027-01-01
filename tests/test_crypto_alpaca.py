"""Real ledger accounting and durable recovery, using only fake Alpaca SDK clients."""
import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from alpaca.common.exceptions import APIError
from alpaca.trading.enums import AssetClass, AssetStatus, OrderSide
from alpaca.trading.enums import OrderStatus as AlpacaStatus
from sqlalchemy import event, select

from mrmrktkt.core.config import V2Config
from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker, CryptoAsset
from mrmrktkt.crypto_swing.amounts import compare_quantity, floor_quantity, money_difference, snap_quantity
from mrmrktkt.crypto_swing.engine import CryptoSwingEngine
from mrmrktkt.crypto_swing.execution import CryptoExecutor
from mrmrktkt.crypto_swing.positions import is_dust
from mrmrktkt.crypto_swing.rules import decide
from mrmrktkt.crypto_swing.sleeve import CryptoSwingSleeve, SwingReport
from mrmrktkt.dashboard.controls import TradingControl
from mrmrktkt.dashboard.routes import v2_crypto
from mrmrktkt.data.base import MarketData
from mrmrktkt.execution.alpaca import AlpacaBroker
from mrmrktkt.execution.base import BrokerUnavailableError
from mrmrktkt.sleeves.ledger import SleeveLedger, make_client_order_id
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import EventRecord, SleeveTransaction

NOW = datetime(2026, 11, 25, 0, 5, tzinfo=UTC)
SYMBOL = "BTC/USDT"


class MissingOrder(Exception):
    status_code = 404


class FakeTrading:
    def __init__(self, *, received_fraction=1, fill_fraction=1, minimum=0.001,
                 increment=0.001, account_number="crypto-paper", fill_price=100,
                 symbols=("BTC/USD",)):
        self.received_fraction, self.fill_fraction = received_fraction, fill_fraction
        self.minimum, self.increment, self.account_number = minimum, increment, account_number
        self.holdings, self.orders, self.submitted, self.cancelled = {}, {}, [], []
        self.raise_after_submit = False
        self.asset_calls = 0
        self.fill_price, self.symbols = fill_price, symbols
        self.notional_overrun = 0
        self.before_lookup = None

    async def get_account(self):
        if isinstance(self.account_number, Exception):
            raise self.account_number
        return SimpleNamespace(account_number=self.account_number, cash="100000", status="ACTIVE")

    async def get_all_assets(self, request):
        self.asset_calls += 1
        return [await self.get_asset(symbol) for symbol in self.symbols]

    async def get_asset(self, symbol):
        return SimpleNamespace(symbol=symbol, min_order_size=self.minimum,
                               min_trade_increment=self.increment, status=AssetStatus.ACTIVE,
                               tradable=True, asset_class=AssetClass.CRYPTO)

    async def get_all_positions(self):
        return [SimpleNamespace(symbol=s, qty=str(q), asset_class=AssetClass.CRYPTO)
                for s, q in self.holdings.items() if q]

    async def get_orders(self, request):
        return [o for o in self.orders.values()
                if o.status not in {AlpacaStatus.FILLED, AlpacaStatus.CANCELED}]

    async def get_order_by_client_id(self, coid):
        if self.before_lookup is not None:
            await self.before_lookup(coid)
        if coid not in self.orders:
            raise MissingOrder()
        return self.orders[coid]

    def order(self, coid, *, side="buy", qty=1, notional=None, filled=1,
              status=AlpacaStatus.FILLED, symbol="BTC/USD", price=100):
        result = SimpleNamespace(id="order-" + coid, client_order_id=coid, symbol=symbol,
                                 side=OrderSide(side), qty=None if qty is None else str(qty),
                                 notional=None if notional is None else str(notional),
                                 filled_qty=str(filled), filled_avg_price=str(price),
                                 status=status, filled_at=NOW)
        self.orders[coid] = result
        return result

    def _submit_order(self, request):
        self.submitted.append(request)
        assert request.symbol in self.symbols and request.time_in_force.value == "gtc"
        assert request.type.value == "market"
        if request.side == OrderSide.BUY:
            assert request.qty is None and request.notional is not None and request.notional > 0
            quantity = (request.notional + self.notional_overrun) / self.fill_price
        else:
            assert request.notional is None and request.qty is not None
            quantity = request.qty
        filled = quantity * self.fill_fraction
        old = self.holdings.get(request.symbol, 0)
        self.holdings[request.symbol] = (old + filled * self.received_fraction
                                       if request.side == OrderSide.BUY else old - filled)
        result = self.order(request.client_order_id, side=request.side.value, qty=request.qty,
                            notional=request.notional, symbol=request.symbol, price=self.fill_price,
                            filled=filled, status=(AlpacaStatus.FILLED if self.fill_fraction == 1
                                                   else AlpacaStatus.PARTIALLY_FILLED))
        if self.raise_after_submit:
            raise TimeoutError("accepted but response lost")
        return result

    async def submit_order(self, request):
        return self._submit_order(request)

    async def cancel_order_by_id(self, order_id):
        self.cancelled.append(order_id)
        next(o for o in self.orders.values() if o.id == order_id).status = AlpacaStatus.CANCELED


class FakeQuotes:
    def __init__(self, ask=100):
        self.ask = ask

    async def get_crypto_latest_quote(self, request):
        return {symbol: SimpleNamespace(ask_price=self.ask, bid_price=99)
                for symbol in ("BTC/USD", "ETH/USD", "SOL/USD")}


@pytest.fixture
async def ledger(tmp_path):
    db = Database(tmp_path / "crypto.db")
    await db.initialize()
    result = SleeveLedger(db)
    await result.initialise({"crypto": 1000})
    yield result
    await db.close()


async def broker_for(tmp_path, trading):
    broker = AlpacaCryptoBroker(tmp_path, trading_client=trading, quote_client=FakeQuotes())
    stock = SimpleNamespace(read_account_identity=lambda: "stock-paper",
                            get_account=lambda: SimpleNamespace(account_id="stock-paper"))
    await broker.ensure_account(stock)
    await broker.assets(NOW)
    return broker


async def transactions(ledger):
    async with ledger._db.session() as session:
        return list(await session.scalars(select(SleeveTransaction)))


@pytest.mark.parametrize("received,expected_cash,expected_fees", [
    (0.9975, 900, 0.25), (1, 899.75, 0.25),
])
async def test_buy_books_received_coin_or_paper_fee(tmp_path, ledger, received, expected_cash, expected_fees):
    trading = FakeTrading(received_fraction=received)
    trading.raise_after_submit = True
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25)
    await executor.prepare(NOW)
    fill = await executor.execute(SYMBOL, "buy", 1, 100, NOW, 0)
    assert fill["quantity"] == pytest.approx(received)
    assert fill["fees"] == pytest.approx(expected_fees)
    assert (await ledger.positions("crypto"))[0].quantity == pytest.approx(received)
    assert await ledger.cash("crypto") == pytest.approx(expected_cash)
    assert len(trading.submitted) == 1
    assert await broker.reference_price(SYMBOL, "buy") == 100
    assert await broker.reference_price(SYMBOL, "sell") == 99


async def test_sell_books_fees_and_dust_once_across_commit_crash(tmp_path, ledger, monkeypatch):
    await ledger.record_fill("crypto", SYMBOL, "buy", 1.005, 100, 0, "seed", NOW)
    trading = FakeTrading(minimum=0.01, increment=0.01)
    trading.holdings["BTC/USD"] = 1.005
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25)
    await executor.prepare(NOW)
    save = executor._save

    async def crash_after_ledger(row, data, *, complete=False):
        if complete:
            raise RuntimeError("simulated process death after ledger commit")
        await save(row, data, complete=complete)

    monkeypatch.setattr(executor, "_save", crash_after_ledger)
    with pytest.raises(RuntimeError):
        await executor.execute(SYMBOL, "sell", 1.005, 100, NOW, 0)
    assert (await ledger.positions("crypto"))[0].quantity == pytest.approx(0.005)
    assert await ledger.cash("crypto") == pytest.approx(999.25)
    recovered = CryptoExecutor(broker, ledger, 25)
    await recovered.prepare(NOW)
    await recovered.prepare(NOW)
    rows = await transactions(ledger)
    assert len(rows) == 2 and rows[-1].quantity == pytest.approx(1)
    assert rows[-1].fees == pytest.approx(0.25)
    assert (await ledger.positions("crypto"))[0].quantity == pytest.approx(0.005)
    assert len(trading.submitted) == 1
    assert await ledger.cash("crypto") == pytest.approx(999.25)


async def test_restart_recovers_existing_order_without_resubmitting(tmp_path, ledger):
    trading = FakeTrading()
    coid = make_client_order_id("crypto", "BTC", "20261125", 0)
    trading.order(coid, qty=None, notional=100)
    trading.holdings["BTC/USD"] = 1
    data = {"symbol": SYMBOL, "side": "buy", "quantity": 1, "notional": 100,
            "reference_price": 100, "position_before": 0,
            "cost_bps": 25, "min_order_size": 0.001, "at": NOW.isoformat(),
            "submission_attempted": True}
    async with ledger._db.session() as session:
        session.add(EventRecord(source="v2-crypto", event_type="order_intent", headline=coid,
                                content_snippet=json.dumps(data), acted_on=False))
        await session.commit()
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25)
    await executor.prepare(NOW)
    assert executor.fills[0]["quantity"] == 1
    assert await executor.execute(SYMBOL, "buy", 1, 100, NOW, 0) is None
    await CryptoExecutor(broker, ledger, 25).prepare(NOW)
    assert not trading.submitted
    assert len(await transactions(ledger)) == 1


async def test_partial_fill_cancelled_booked_and_reported(tmp_path, ledger):
    trading = FakeTrading(fill_fraction=0.4)
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25, wait_seconds=0, poll_seconds=0)
    await executor.prepare(NOW)
    fill = await executor.execute(SYMBOL, "buy", 1, 100, NOW, 0)
    assert fill["quantity"] == pytest.approx(0.4)
    assert (await ledger.positions("crypto"))[0].quantity == pytest.approx(0.4)
    assert await ledger.cash("crypto") == pytest.approx(959.9)
    assert len(trading.cancelled) == 1
    assert executor.unfilled[0]["quantity"] == pytest.approx(0.6)


@pytest.mark.parametrize("problem", ["difference", "unknown_increment", "foreign_order"])
async def test_reconciliation_blocks_difference_or_foreign_order(tmp_path, ledger, problem):
    trading = FakeTrading()
    if problem == "difference":
        await ledger.record_fill("crypto", SYMBOL, "buy", 1, 100, 0, "seed", NOW)
        trading.holdings["BTC/USD"] = 0.8
    elif problem == "unknown_increment":
        trading.holdings["BTC/USD"] = 0.001
    else:
        trading.order("v2-crypto-20261125-0-BTC", filled=0, status=AlpacaStatus.NEW)
    executor = CryptoExecutor(await broker_for(tmp_path, trading), ledger, 25)
    with pytest.raises(BrokerUnavailableError) as caught:
        await executor.prepare(NOW)
    assert caught.value.cause_code == "mismatch"
    assert caught.value.details.get("mismatches") or caught.value.details.get("foreign_orders")
    assert not trading.submitted and not trading.cancelled


async def test_account_identity_failure_blocks_until_both_live_lookups_succeed(tmp_path, ledger):
    class StockClient:
        value = "stock-paper"
        reads = 0

        def get_account(self):
            self.reads += 1
            if isinstance(self.value, Exception):
                raise self.value
            return SimpleNamespace(account_number=self.value, buying_power="100000",
                                   equity="100000", cash="100000")

    stock = AlpacaBroker("fake-key", "fake-secret")
    stock._client = StockClient()
    trading = FakeTrading()
    broker = AlpacaCryptoBroker(tmp_path, trading_client=trading, quote_client=FakeQuotes())
    cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper"})
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db,
                              stock_broker=stock, broker=broker)
    await broker.ensure_account(stock)
    assert broker._ready
    # The real stock adapter converts these failed SDK reads into nonempty placeholders.
    failures = [TimeoutError("unavailable"), RuntimeError("unavailable"), "", None,
                "ALPACA-ERROR", "PAPER-001", "IBKR", "crypto-paper"]
    for index, identity in enumerate(failures):
        stock._client.value = identity
        if isinstance(identity, Exception):
            assert (await stock.get_account()).account_id in {"ALPACA-TIMEOUT", "ALPACA-ERROR"}
        before = stock._client.reads
        report = await sleeve.run_daily(NOW + timedelta(days=index))
        assert report.cause_code == "crypto_account", (index, identity, report.aborted_reason)
        assert not broker._ready and not trading.submitted
        assert stock._client.reads > before
    stock._client.value = "stock-paper"
    for identity in ("", None, "ALPACA-TIMEOUT", "PAPER-001", RuntimeError("unavailable")):
        trading.account_number = identity
        with pytest.raises(BrokerUnavailableError) as caught:
            await broker.ensure_account(stock)
        assert caught.value.cause_code == "crypto_account" and not broker._ready
    trading.account_number = "crypto-paper"
    await broker.ensure_account(stock)
    assert broker._ready
    async with ledger._db.session() as session:
        reports = list(await session.scalars(select(EventRecord).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_report")))
    assert len(reports) == len(failures)
    assert all(json.loads(row.content_snippet)["cause_code"] == "crypto_account" for row in reports)


async def test_stale_recovery_cannot_retire_submitted_intent(tmp_path, ledger):
    trading = FakeTrading()
    broker = await broker_for(tmp_path, trading)
    first = CryptoExecutor(broker, ledger, 25)
    # A separate engine/connection pool proves ownership is shared through SQLite.
    second_db = Database(tmp_path / "crypto.db")
    second = CryptoExecutor(broker, SleeveLedger(second_db), 25)
    waiting, release = asyncio.Event(), asyncio.Event()
    coid = make_client_order_id("crypto", "BTC", "20261125", 0)

    async def before_first_lookup(client_id):
        if client_id == coid and not waiting.is_set():
            waiting.set()
            await release.wait()

    trading.before_lookup = before_first_lookup
    operation = asyncio.create_task(first.execute(SYMBOL, "buy", 1, 100, NOW, 0))
    try:
        await asyncio.wait_for(waiting.wait(), 5)
        async with second_db.session() as session:
            stale = await session.scalar(select(EventRecord).where(EventRecord.headline == coid))
        assert not json.loads(stale.content_snippet).get("submission_attempted")
        with pytest.raises(BrokerUnavailableError):
            await second.prepare(NOW)
        async with second_db.session() as session:
            current = await session.get(EventRecord, stale.id)
        assert current.content_snippet == stale.content_snippet and not current.acted_on
        release.set()
        fill = await asyncio.wait_for(operation, 5)
        assert fill["quantity"] == 1
        retired = {**json.loads(stale.content_snippet), "status": "not_submitted"}
        async with second.ownership():
            assert await second._save(stale, retired, complete=True) is False
        async with second_db.session() as session:
            current = await session.get(EventRecord, stale.id)
        stored = json.loads(current.content_snippet)
        assert current.acted_on and stored["submission_attempted"]
        assert "booking" in stored and stored.get("status") != "not_submitted"
        await second.prepare(NOW)
        assert len(trading.submitted) == len(await transactions(ledger)) == 1
    finally:
        release.set()
        if not operation.done():
            operation.cancel()
        await asyncio.gather(operation, return_exceptions=True)
        await second_db.close()


async def test_notional_buy_price_jump_books_shortfall_and_allows_other_exit(tmp_path, ledger):
    await ledger.record_fill("crypto", "ETH/USDT", "buy", 1, 100, 0, "seed", NOW)
    trading = FakeTrading(minimum=0.02, fill_price=200, symbols=("BTC/USD", "ETH/USD"))
    trading.holdings["ETH/USD"] = 0.999  # Within the permitted increment; sells must cap here.
    trading.notional_overrun = 1  # Real cost still fits; only the estimated cash fee does not.
    trading.raise_after_submit = True
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25)
    await executor.prepare(NOW)
    assert await executor.execute(SYMBOL, "buy", 0.005, 100, NOW, 0) is None
    assert await executor.execute(SYMBOL, "buy", 0.015, 100, NOW, 1) is None
    assert not trading.submitted
    cash_before = await ledger.cash("crypto")
    fill = await executor.execute(SYMBOL, "buy", 10, 100, NOW, 2)
    request = trading.submitted[0]
    assert request.qty is None and request.notional == 897.75
    assert request.notional * 1.0025 <= cash_before
    assert round(request.notional * 100) == request.notional * 100
    assert fill["quantity"] == pytest.approx(898.75 / 200)
    assert fill["fees"] == pytest.approx(1.25)
    assert fill["fee_shortfall"] == pytest.approx(898.75 * 0.0025 - 1.25)
    assert await ledger.cash("crypto") == pytest.approx(0)
    async with ledger._db.session() as session:
        row = await session.scalar(select(EventRecord).where(
            EventRecord.event_type == "order_intent", EventRecord.headline == request.client_order_id))
    intent = json.loads(row.content_snippet)
    assert intent["notional"] == request.notional and intent["booking_problem"]
    assert intent["booking"]["fee_shortfall"] == fill["fee_shortfall"]
    assert len(executor.problems) == 1
    cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper", "cost_bps": 25})
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db,
                              stock_broker=SimpleNamespace(read_account_identity=lambda: "stock-paper"),
                              broker=broker)
    report = SwingReport(NOW.date().isoformat())
    sleeve._executor = CryptoExecutor(broker, ledger, 25)
    await sleeve._prepare_alpaca(NOW, report)
    await sleeve._executor.prepare(NOW)
    assert len(sleeve._executor.problems) == 1
    assert await sleeve._execute(SYMBOL, "buy", 10, 100, NOW, 2) is None
    assert await sleeve._execute(SYMBOL, "buy", 1, 100, NOW, 3) is None
    sale = await sleeve._execute("ETH/USDT", "sell", 5, 100, NOW, 4)
    assert sale is not None
    sell_request = trading.submitted[-1]
    assert sell_request.notional is None and sell_request.qty == pytest.approx(0.999)
    assert sell_request.qty <= 1 and sell_request.qty <= 0.999
    assert len(trading.submitted) == 2
    positions = {p.symbol: p.quantity for p in await ledger.positions("crypto")}
    assert positions[SYMBOL] == pytest.approx(fill["quantity"])
    assert positions["ETH/USDT"] == pytest.approx(0.001)
    assert [p.symbol for p in sleeve.holdings(await ledger.positions("crypto"))] == [SYMBOL]
    assert len(await transactions(ledger)) == 3

    # Recover an old quantity-order booking saved before the fee-clamping fix.
    legacy_db = Database(tmp_path / "legacy-booking.db")
    await legacy_db.initialize()
    legacy_ledger = SleeveLedger(legacy_db)
    try:
        await legacy_ledger.initialise({"crypto": 1000})
        await legacy_ledger.record_fill("crypto", "ETH/USDT", "buy", 1, 100, 0, "seed", NOW)
        await legacy_ledger.set_state("crypto", "paused", "Crypto ledger refused a real fill")
        old_day = NOW - timedelta(days=1)
        old_coid = make_client_order_id("crypto", "BTC", old_day.strftime("%Y%m%d"), 0)
        actual_quantity = 898.75 / 200
        legacy_data = {
            "symbol": SYMBOL, "side": "buy", "quantity": actual_quantity,
            "position_before": 0, "cost_bps": 25, "min_order_size": 0.001,
            "at": old_day.isoformat(), "submission_attempted": True,
            "booking": {"quantity": actual_quantity, "price": 200, "fees": 898.75 * 0.0025,
                        "at": old_day.isoformat(), "filled_quantity": actual_quantity,
                        "unfilled_quantity": 0, "status": "filled"},
        }
        async with legacy_db.session() as session:
            session.add(EventRecord(source="v2-crypto", event_type="order_intent", headline=old_coid,
                                    content_snippet=json.dumps(legacy_data), acted_on=False))
            await session.commit()
        legacy_trading = FakeTrading(symbols=("BTC/USD", "ETH/USD"))
        legacy_trading.holdings = {"BTC/USD": actual_quantity, "ETH/USD": 1}
        legacy_broker = await broker_for(tmp_path / "legacy-cache", legacy_trading)
        legacy_sleeve = CryptoSwingSleeve(
            cfg, legacy_ledger, SimpleNamespace(cache_dir=tmp_path), legacy_db,
            stock_broker=SimpleNamespace(read_account_identity=lambda: "stock-paper"),
            broker=legacy_broker,
        )
        legacy_sleeve._executor = CryptoExecutor(legacy_broker, legacy_ledger, 25)
        recovered_report = SwingReport(NOW.date().isoformat())
        await legacy_sleeve._prepare_alpaca(NOW, recovered_report)
        legacy_sleeve._capture_execution(recovered_report, include_problems=False)
        assert recovered_report.aborted_reason is None  # The daily exit phase remains eligible.
        assert len(recovered_report.buys) == 1
        recovered_buy = recovered_report.buys[0]
        assert recovered_buy["quantity"] == pytest.approx(actual_quantity)
        assert recovered_buy["fees"] == pytest.approx(1.25)
        assert recovered_buy["fee_shortfall"] == pytest.approx(898.75 * 0.0025 - 1.25)
        assert len(legacy_sleeve._executor.problems) == 1
        assert await legacy_ledger.cash("crypto") == pytest.approx(0)
        assert await legacy_sleeve._execute(SYMBOL, "buy", actual_quantity, 100, old_day, 0) is None
        assert await legacy_sleeve._execute("ETH/USDT", "sell", 1, 100, NOW, 1) is not None
        assert await legacy_sleeve._execute(SYMBOL, "buy", 0.1, 100, NOW, 2) is None
        legacy_sleeve._capture_execution(recovered_report)
        assert len(recovered_report.sells) == 1 and recovered_report.cause_code == "refused"
        await legacy_sleeve._executor.prepare(NOW)
        assert len(legacy_sleeve._executor.problems) == 1
        assert len(legacy_trading.submitted) == 1 and len(await transactions(legacy_ledger)) == 3
    finally:
        await legacy_db.close()


async def test_recorded_below_minimum_balance_and_sale_dust_reconcile(tmp_path, ledger):
    trading = FakeTrading(received_fraction=0.9975, minimum=0.01, increment=0.001,
                          symbols=("BTC/USD", "ETH/USD"))
    broker = await broker_for(tmp_path, trading)
    broker._quotes = FakeQuotes(ask=98)  # Meets the margin before the fill moves to $100.
    executor = CryptoExecutor(broker, ledger, 25)
    await executor.prepare(NOW)
    fill = await executor.execute(SYMBOL, "buy", 0.01, 100, NOW, 0)
    assert fill["quantity"] == pytest.approx(0.009975)
    assert fill["quantity"] < trading.minimum
    await CryptoExecutor(broker, ledger, 25).prepare(NOW)
    trading.holdings["BTC/USD"] += 0.001
    await executor.reconcile()
    trading.holdings["BTC/USD"] += 0.0011
    with pytest.raises(BrokerUnavailableError) as caught:
        await executor.reconcile()
    assert caught.value.cause_code == "mismatch"
    trading.holdings["BTC/USD"] = fill["quantity"]
    await ledger.record_fill("crypto", "ETH/USDT", "buy", 1.0055, 100, 0, "seed", NOW)
    trading.holdings["ETH/USD"] = 1.0055
    sale = await executor.execute("ETH/USDT", "sell", 1.0055, 100, NOW, 1)
    assert sale["quantity"] == pytest.approx(1.005)
    assert trading.submitted[-1].qty == pytest.approx(1.005)
    assert trading.holdings["ETH/USD"] == pytest.approx(0.0005)
    positions = {p.symbol: p.quantity for p in await ledger.positions("crypto")}
    assert positions[SYMBOL] == pytest.approx(fill["quantity"])
    assert positions["ETH/USDT"] == pytest.approx(0.0005)
    await executor.reconcile()
    trading.holdings["ETH/USD"] = trading.minimum
    with pytest.raises(BrokerUnavailableError):
        await executor.reconcile()


async def test_pause_during_intent_commit_retires_unsent_buy(tmp_path, ledger):
    cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper"})
    trading = FakeTrading()
    broker = await broker_for(tmp_path, trading)
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db,
                              broker=broker)
    control = TradingControl(ledger=ledger)
    await control.start()
    bootstrap = SimpleNamespace(config=SimpleNamespace(v2=cfg), crypto_swing_sleeve=sleeve,
                                sleeve_ledger=ledger, trading_control=control)
    engine = CryptoSwingEngine(bootstrap)
    executor = CryptoExecutor(broker, ledger, 25)
    sleeve._executor = executor
    # Real SQL writes trigger the pause, including the last awaited write before submit.
    sequence = 0
    for source in ("bot", "crypto", "shutdown"):
        for boundary in ("intent", "attempted"):
            assert await sleeve._order_allowed("buy"), (source, boundary)
            sequence += 1
            triggered = []
            pause_requests = []

            def pause_at_write(connection, cursor, statement, parameters, context, executemany,
                               *, triggered=triggered, pause_requests=pause_requests,
                               boundary=boundary, source=source, engine=engine):
                if triggered or not statement.lstrip().upper().startswith(("INSERT", "UPDATE")):
                    return
                values = parameters.values() if isinstance(parameters, dict) else parameters
                for value in values:
                    if not isinstance(value, str) or not value.startswith("{"):
                        continue
                    data = json.loads(value)
                    if data.get("symbol") != SYMBOL or data.get("side") != "buy" or "booking" in data:
                        continue
                    if bool(data.get("submission_attempted")) != (boundary == "attempted"):
                        continue
                    triggered.append(True)
                    if source == "shutdown":
                        engine.request_shutdown()
                    else:
                        pause_requests.append(control.request(
                            source, True, reason="pause during intent commit"))
                    return

            event.listen(ledger._db._engine.sync_engine, "after_cursor_execute", pause_at_write)
            try:
                result = await sleeve._execute(SYMBOL, "buy", 1, 100, NOW, sequence)
            finally:
                event.remove(ledger._db._engine.sync_engine, "after_cursor_execute", pause_at_write)
            assert triggered and result is None and not trading.submitted, (source, boundary)
            coid = make_client_order_id("crypto", "BTC", "20261125", sequence)
            async with ledger._db.session() as session:
                row = await session.scalar(select(EventRecord).where(EventRecord.headline == coid))
            saved = json.loads(row.content_snippet)
            assert row.acted_on and saved["status"] == "not_submitted"
            assert not saved.get("submission_attempted")
            await CryptoExecutor(broker, ledger, 25).prepare(NOW)
            if source == "shutdown":
                engine = CryptoSwingEngine(bootstrap)
            else:
                # Resume captures the saved control version, so wait for the actual
                # pause commit before creating its matching resume request.
                assert len(pause_requests) == 1
                paused = await control.wait(pause_requests[0])
                assert paused["status"] == "saved" and paused["state"] == "paused", paused
                resumed = await control.wait(control.request(source, False, _rebase=False))
                assert resumed["status"] == "saved", resumed
            assert not control.paused
            assert await ledger.state("crypto") == "active"
            assert sleeve.running() and await sleeve._order_allowed("buy")
    await ledger.record_fill("crypto", SYMBOL, "buy", 1, 100, 0, "seed", NOW)
    trading.holdings["BTC/USD"] = 1
    await control.wait(control.request("bot", True))
    await control.wait(control.request("crypto", True))
    engine.request_shutdown()
    assert await sleeve._execute(SYMBOL, "sell", 1, 100, NOW, sequence + 1) is None
    assert not trading.submitted
    CryptoSwingEngine(bootstrap)
    sale = await sleeve._execute(SYMBOL, "sell", 1, 100, NOW, sequence + 2)
    assert sale["quantity"] == 1
    assert trading.submitted[-1].qty == 1 and trading.submitted[-1].notional is None


async def test_queued_order_checks_pause_and_shutdown_inside_worker(tmp_path, ledger):
    class SynchronousTrading(FakeTrading):
        def submit_order(self, request):
            return self._submit_order(request)

    class ObservedPool(ThreadPoolExecutor):
        """Expose enqueue completion without replacing the real worker queue."""
        def submit(self, fn, *args, **kwargs):
            future = super().submit(fn, *args, **kwargs)
            self.submissions += 1
            if self.submissions == 2:
                queued.set()
            return future

    cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper"})
    trading = SynchronousTrading()
    broker = await broker_for(tmp_path, trading)
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db,
                              broker=broker)
    sleeve._executor = CryptoExecutor(broker, ledger, 25)
    control = TradingControl(ledger=ledger)
    await control.start()
    bootstrap = SimpleNamespace(config=SimpleNamespace(v2=cfg), crypto_swing_sleeve=sleeve,
                                sleeve_ledger=ledger, trading_control=control)
    loop = asyncio.get_running_loop()
    previous_pool = loop._default_executor
    try:
        for sequence, (side, pause, shutdown) in enumerate((
                ("buy", "bot", True), ("buy", "bot", False), ("buy", "crypto", False),
                ("buy", None, True), ("sell", None, True), ("sell", "bot", False)), 1):
            engine = CryptoSwingEngine(bootstrap)
            if side == "sell" and not await ledger.positions("crypto"):
                await ledger.record_fill("crypto", SYMBOL, "buy", 1, 100, 0, "seed", NOW)
                trading.holdings["BTC/USD"] = 1
            cash, positions = await ledger.snapshot("crypto")
            queued, occupied = asyncio.Event(), asyncio.Event()
            release = threading.Event()

            def occupy_worker(*, occupied=occupied, release=release):
                loop.call_soon_threadsafe(occupied.set)
                if not release.wait(10):
                    raise TimeoutError("Test did not release the occupied SDK worker")

            with ObservedPool(max_workers=1) as pool:
                pool.submissions = 0
                loop.set_default_executor(pool)
                blocker = loop.run_in_executor(None, occupy_worker)
                pending = None
                try:
                    await asyncio.wait_for(occupied.wait(), 5)
                    pending = asyncio.create_task(sleeve._execute(
                        SYMBOL, side, 1, 100, NOW, sequence))
                    await asyncio.wait_for(queued.wait(), 5)
                    # Every earlier async check passed; submit itself is now queued.
                    coid = make_client_order_id("crypto", "BTC", "20261125", sequence)
                    row = (await sleeve._executor._intents())[coid]
                    assert json.loads(row.content_snippet)["submission_attempted"]
                    assert not row.acted_on and not trading.submitted
                    if pause:
                        saved = await control.wait(control.request(pause, True))
                        assert saved["status"] == "saved" and saved["state"] == "paused"
                    if shutdown:
                        engine.request_shutdown()
                    if pause == "bot":
                        assert control.paused
                    assert sleeve.running() == (not shutdown)
                    release.set()
                    result = await asyncio.wait_for(pending, 5)
                    await blocker
                finally:
                    release.set()
                    if pending is not None and not pending.done():
                        await asyncio.gather(pending, return_exceptions=True)
                    loop._default_executor = previous_pool
            row = (await sleeve._executor._intents())[coid]
            if side == "sell" and not shutdown:
                assert result["quantity"] == 1 and len(trading.submitted) == 1
            else:
                assert result is None and not trading.submitted
                assert await ledger.snapshot("crypto") == (cash, positions)
                saved = json.loads(row.content_snippet)
                assert row.acted_on and saved["status"] == "not_submitted"
                assert saved["submission_attempted"] is False
            await CryptoExecutor(await broker_for(tmp_path, trading), ledger, 25).prepare(NOW)
            if pause:
                resumed = await control.wait(control.request(pause, False, _rebase=False))
                assert resumed["status"] == "saved"
    finally:
        loop._default_executor = previous_pool
        await control.stop()


async def test_repeated_round_trips_preserve_dust_and_sell_it_with_next_holding(tmp_path, ledger):
    cfg = V2Config(enabled=True, crypto_swing={
        "enabled": True, "mode": "alpaca_paper", "max_positions": 1, "cost_bps": 0,
    })
    trading = FakeTrading(minimum=0.001, increment=0.001, symbols=("BTC/USD", "ETH/USD"))
    broker = await broker_for(tmp_path, trading)
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db,
                              broker=broker)
    sleeve._executor = CryptoExecutor(broker, ledger, 0)
    await sleeve._executor.prepare(NOW)
    for sequence, sold, remainder in ((0, 1.005, 0.0009), (2, 1.006, 0.0008)):
        held = {p.symbol for p in sleeve.holdings(await ledger.positions("crypto"))}
        decision = decide({SYMBOL: 1}, held, [SYMBOL], {SYMBOL: 3}, False, cfg.crypto_swing)
        assert decision.buys == [SYMBOL] and decision.sells == []
        buy = await sleeve._execute(SYMBOL, "buy", 1.0059, 100, NOW, sequence, notional=100.59)
        assert buy["quantity"] == pytest.approx(1.0059)
        position = (await ledger.positions("crypto"))[0]
        sale = await sleeve._execute(SYMBOL, "sell", position.quantity, 100, NOW, sequence + 1)
        assert sale["quantity"] == pytest.approx(sold)
        assert sale["fees"] == 0
        assert trading.submitted[-1].qty == pytest.approx(sold)
        positions = await ledger.positions("crypto")
        assert positions[0].quantity == trading.holdings["BTC/USD"] == pytest.approx(remainder)
        assert sleeve.holdings(positions) == []
        assert await ledger.value("crypto", {SYMBOL: 100}) == pytest.approx(1000)
        await sleeve._executor.prepare(NOW)

    restarted_db = Database(tmp_path / "crypto.db")
    await restarted_db.initialize()
    try:
        restarted_ledger = SleeveLedger(restarted_db)
        restarted_broker = await broker_for(tmp_path, trading)
        restarted = CryptoExecutor(restarted_broker, restarted_ledger, 0)
        await restarted.prepare(NOW)
        positions = await restarted_ledger.positions("crypto")
        assert positions[0].quantity == trading.holdings["BTC/USD"] == pytest.approx(0.0008)
        assert sleeve.holdings(positions) == []
        # Simulated paper has no asset minimum; the same balance remains a holding.
        cfg.crypto_swing.mode = "paper"
        assert sleeve.holdings(positions) == positions
        cfg.crypto_swing.mode = "alpaca_paper"
        # .9992 bought plus the accumulated .0008 is one complete sellable coin.
        await restarted.execute(SYMBOL, "buy", 0.9992, 100, NOW, 4, notional=99.92)
        position = (await restarted_ledger.positions("crypto"))[0]
        sale = await restarted.execute(SYMBOL, "sell", position.quantity, 100, NOW, 5)
        assert sale["quantity"] == 1 and trading.submitted[-1].qty == 1
        assert trading.holdings["BTC/USD"] == 0
        assert await restarted_ledger.positions("crypto") == []
        await restarted.prepare(NOW)
        # An unrelated unrecorded balance is never excused as broker dust.
        trading.holdings["ETH/USD"] = 0.00001
        with pytest.raises(BrokerUnavailableError) as caught:
            await restarted.prepare(NOW)
        assert caught.value.cause_code == "mismatch"
        assert caught.value.details["mismatches"][0]["symbol"] == "ETH/USDT"
    finally:
        await restarted_db.close()


async def test_rejected_and_unaccepted_submissions_retire_without_blocking_other_exits(tmp_path, ledger, monkeypatch):
    class FailingTrading(FakeTrading):
        submit_error = None

        async def submit_order(self, request):
            if self.submit_error is not None:
                self.submitted.append(request)
                error, self.submit_error = self.submit_error, None
                raise error
            return await super().submit_order(request)

    clock = [NOW]
    trading = FailingTrading(minimum=0.01, symbols=("BTC/USD", "ETH/USD"))
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0],
                              monotonic_clock=lambda: (clock[0] - NOW).total_seconds())
    await executor.prepare(NOW)
    # The current ask, not the caller's stale reference, must clear the 2% margin.
    assert await executor.execute(SYMBOL, "buy", 0.01, 90, NOW, 0, notional=1) is None
    assert not trading.submitted
    broker._quotes.ask = 98
    trading.submit_error = APIError(
        json.dumps({"code": 42210000, "message": "account-private-123 price moved to 101"}),
        SimpleNamespace(response=SimpleNamespace(status_code=422)),
    )
    assert await executor.execute(SYMBOL, "buy", 0.01, 100, NOW, 1, notional=1) is None
    rejected_id = trading.submitted[-1].client_order_id
    rejected = (await executor._intents())[rejected_id]
    rejected_data = json.loads(rejected.content_snippet)
    assert rejected.acted_on and rejected_data["status"] == "rejected"
    assert rejected_data["submission_attempted"] is False and rejected_data["status_code"] == 422
    assert "422" in executor.unfilled[0]["reason"] and "private" not in rejected.content_snippet
    assert not trading.orders and not await transactions(ledger)
    cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper"})
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db,
                              stock_broker=SimpleNamespace(read_account_identity=lambda: "stock-paper"),
                              broker=broker)
    sleeve._executor = executor
    report = SwingReport(NOW.date().isoformat())
    sleeve._capture_execution(report)
    assert report.aborted_reason is None and report.skipped[SYMBOL] == rejected_data["reason"]
    for days in (0, 1, 10):
        await executor.prepare(NOW + timedelta(days=days))
    broker._quotes.ask = 100
    assert await executor.execute(SYMBOL, "buy", 1, 100, NOW, 2) is not None
    assert await executor.execute(SYMBOL, "sell", 1, 100, NOW, 3) is not None

    await ledger.record_fill("crypto", "ETH/USDT", "buy", 1, 100, 0, "seed-eth", NOW)
    trading.holdings["ETH/USD"] = 1
    trading.submit_error = TimeoutError("submission response lost")
    assert await executor.execute(SYMBOL, "buy", 1, 100, NOW, 4) is None
    ambiguous_id = trading.submitted[-1].client_order_id
    await executor.prepare(NOW)
    row = (await executor._intents())[ambiguous_id]
    assert len(json.loads(row.content_snippet)["not_found_lookup_times"]) == 1
    assert not row.acted_on and executor.pending
    clock[0] = NOW + timedelta(minutes=1)

    async def unreachable(coid):
        if coid == ambiguous_id:
            raise TimeoutError("lookup unavailable")

    trading.before_lookup = unreachable
    await executor.prepare(clock[0])
    row = (await executor._intents())[ambiguous_id]
    assert len(json.loads(row.content_snippet)["not_found_lookup_times"]) == 1
    trading.before_lookup = None
    # A restarted running claim must execute another coin's exit while buys stay blocked.
    await sleeve._claim(NOW)
    executor = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0],
                              monotonic_clock=lambda: (clock[0] - NOW).total_seconds())
    sleeve._executor = executor
    clock[0] = NOW + timedelta(minutes=10)

    async def exit_other_coin(now, state, report):
        before = len(trading.submitted)
        assert await sleeve._execute(SYMBOL, "buy", 1, 100, now, 5) is None
        assert len(trading.submitted) == before
        sale = await sleeve._execute("ETH/USDT", "sell", 1, 100, now, 6)
        assert sale is not None
        report.sells.append(sale)

    monkeypatch.setattr(sleeve, "_run", exit_other_coin)
    report = await sleeve._run_daily_owned(clock[0])
    assert sum(fill["symbol"] == "ETH/USDT" for fill in report.sells) == 1
    assert report.cause_code == "order_unclear"
    row = (await executor._intents())[ambiguous_id]
    assert not row.acted_on and len(json.loads(row.content_snippet)["not_found_lookup_times"]) == 2
    clock[0] += timedelta(seconds=30)
    await executor.prepare(clock[0])
    assert not (await executor._intents())[ambiguous_id].acted_on
    clock[0] += timedelta(seconds=30)
    await executor.prepare(clock[0])
    row = (await executor._intents())[ambiguous_id]
    assert row.acted_on and json.loads(row.content_snippet)["status"] == "not_accepted"
    assert not executor.pending and not executor.blocked_symbols
    report = SwingReport(clock[0].date().isoformat())
    sleeve._capture_execution(report)
    assert report.unfilled[0]["status"] == "not_accepted" and report.aborted_reason is None
    assert await executor.execute(SYMBOL, "buy", 0.5, 100, clock[0], 7) is not None

    # Three observations before ten minutes are also insufficient.
    clock[0] = NOW + timedelta(minutes=20)
    trading.submit_error = TimeoutError("no response")
    assert await executor.execute(SYMBOL, "buy", 0.5, 100, clock[0], 8) is None
    early_id = trading.submitted[-1].client_order_id
    for minutes in (21, 22):
        clock[0] = NOW + timedelta(minutes=minutes)
        await executor.prepare(clock[0])
    row = (await executor._intents())[early_id]
    assert not row.acted_on and len(json.loads(row.content_snippet)["not_found_lookup_times"]) == 3
    clock[0] = NOW + timedelta(minutes=30)
    await executor.prepare(clock[0])
    assert (await executor._intents())[early_id].acted_on

    # An open-order snapshot proves acceptance even if client-id lookup says 404.
    observed_id = make_client_order_id("crypto", "BTC", NOW.strftime("%Y%m%d"), 9)
    data = {**json.loads(row.content_snippet), "submission_attempted": True}
    async with ledger._db.session() as session:
        session.add(EventRecord(source="v2-crypto", event_type="order_intent", headline=observed_id,
                                content_snippet=json.dumps(data), acted_on=False))
        await session.commit()
    trading.order(observed_id, qty=None, notional=50, filled=0, status=AlpacaStatus.NEW)

    async def absent_lookup(coid):
        if coid == observed_id:
            raise MissingOrder()

    trading.before_lookup = absent_lookup
    await executor.prepare(clock[0])
    observed = (await executor._intents())[observed_id]
    assert not observed.acted_on and json.loads(observed.content_snippet)["accepted_order_id"]


async def test_submission_http_429_sends_one_post_and_shutdown_keeps_intent_recoverable(
        tmp_path, ledger, monkeypatch):
    from alpaca.data.historical.crypto import CryptoHistoricalDataClient
    from alpaca.trading.client import TradingClient
    from requests import Response
    from requests.adapters import HTTPAdapter

    trading = TradingClient("test-crypto-key", "test-crypto-secret", paper=True)
    quotes = CryptoHistoricalDataClient("test-crypto-key", "test-crypto-secret")
    snapshots = FakeTrading()
    for name in ("get_account", "get_all_assets", "get_asset", "get_all_positions",
                 "get_orders", "get_order_by_client_id"):
        monkeypatch.setattr(trading, name, getattr(snapshots, name))
    monkeypatch.setattr(quotes, "get_crypto_latest_quote", FakeQuotes().get_crypto_latest_quote)
    shutdown = threading.Event()
    requests = []

    def send(adapter, request, **kwargs):
        # Intercept below the timeout adapter, so this is the timeout actually
        # forwarded to requests' transport, not merely a configured attribute.
        assert kwargs["timeout"] == (5, 20)
        assert adapter.max_retries.total == 0
        requests.append(request.method)
        response = Response()
        response.request = request
        if request.method == "GET":
            response.status_code, response._content = 200, b"[]"
        else:
            response.status_code = 429 if request.method == "POST" else 504
            response._content = json.dumps({"code": response.status_code * 10000,
                                           "message": "response lost"}).encode()
            shutdown.set()
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    broker = AlpacaCryptoBroker(tmp_path, trading_client=trading, quote_client=quotes)
    await broker.ensure_account(SimpleNamespace(read_account_identity=lambda: "stock-paper"))
    await broker.assets(NOW)
    executor = CryptoExecutor(broker, ledger, 25, clock=lambda: NOW)
    await executor.prepare(NOW)
    assert await executor.execute(SYMBOL, "buy", 1, 100, NOW, 0,
                                  send_guard=lambda: not shutdown.is_set()) is None
    coid = make_client_order_id("crypto", "BTC", "20261125", 0)
    row = (await executor._intents())[coid]
    assert requests == ["POST"] and shutdown.is_set()
    assert not row.acted_on and json.loads(row.content_snippet)["submission_attempted"]
    assert coid in executor.pending and not await transactions(ledger)
    assert broker._mutations is not trading
    assert broker._mutations._session is not trading._session
    assert broker._mutations._retry == broker._mutations._retry_wait == 0
    assert not broker._mutations._retry_codes and trading._retry > 0
    for client in (trading, quotes, broker._mutations):
        assert type(client._session.get_adapter("https://paper-api.alpaca.markets")) is not HTTPAdapter
    # Neither durable recovery nor a freshly queued, guarded submission may
    # send another POST after shutdown, even though the first response was 429.
    await executor.prepare(NOW)
    assert await broker.submit(SYMBOL, "buy", 1, coid + "-stopped", notional=100,
                               send_guard=lambda: not shutdown.is_set()) is None
    assert requests == ["POST"]
    with pytest.raises(BrokerUnavailableError):
        await broker.cancel("00000000-0000-0000-0000-000000000001")
    assert requests == ["POST", "DELETE"]
    monkeypatch.setattr(trading, "get_all_positions", TradingClient.get_all_positions.__get__(trading))
    assert await broker.positions() == []
    assert requests == ["POST", "DELETE", "GET"]


async def test_gateway_timeout_then_duplicate_client_id_recovers_fill_once(tmp_path, ledger):
    class LegacyRetryTrading(FakeTrading):
        invisible = False
        timeout_only = False

        async def submit_order(self, request):
            if self.timeout_only:
                self.submitted.append(request)
                raise TimeoutError("submission outcome unknown")
            if not self.invisible:
                # Reproduce the old SDK's accepted POST -> 504 -> retry -> 422.
                # The adapter sees only the final error; the client ID is the
                # evidence that prevents it from retiring the accepted order.
                self._submit_order(request)
                try:
                    raise APIError(json.dumps({"code": 50400000, "message": "gateway timeout"}),
                                   SimpleNamespace(response=SimpleNamespace(status_code=504)))
                except APIError as exc:
                    assert exc.status_code == 504
            self.submitted.append(request)
            raise APIError(json.dumps({"code": 42210000,
                                       "message": "ClIeNt OrDeR Id MuSt Be UnIqUe"}),
                           SimpleNamespace(response=SimpleNamespace(status_code=422)))

    clock, monotonic = [NOW], [0]
    trading = LegacyRetryTrading()
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0],
                              monotonic_clock=lambda: monotonic[0])
    await executor.prepare(NOW)
    fill = await executor.execute(SYMBOL, "buy", 1, 100, NOW, 0)
    assert fill["quantity"] == 1
    coid = trading.submitted[0].client_order_id
    assert len(trading.submitted) == 2
    assert (await executor._intents())[coid].acted_on
    await executor.prepare(NOW)
    await CryptoExecutor(broker, ledger, 25).prepare(NOW)
    assert len(await transactions(ledger)) == 1
    assert (await ledger.positions("crypto"))[0].quantity == 1
    assert await ledger.cash("crypto") == pytest.approx(899.75)

    # A duplicate-ID response proves acceptance even when the order's snapshot
    # is temporarily absent; repeated 404s cannot turn it into a rejection.
    trading.invisible = True
    assert await executor.execute(SYMBOL, "buy", 1, 100, NOW, 1) is None
    unknown_id = trading.submitted[-1].client_order_id
    for seconds in (0, 60, 600, 1200):
        clock[0], monotonic[0] = NOW + timedelta(seconds=seconds), seconds
        await executor.prepare(clock[0])
        row = (await executor._intents())[unknown_id]
        assert not row.acted_on and unknown_id in executor.pending
    restarted = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0])
    await restarted.prepare(clock[0])
    assert not (await restarted._intents())[unknown_id].acted_on
    assert len(await transactions(ledger)) == 1 and len(trading.submitted) == 3
    trading.order(unknown_id, qty=None, notional=100)
    trading.holdings["BTC/USD"] += 1
    await restarted.prepare(clock[0])
    assert len(await transactions(ledger)) == 2

    # Once an attempt is durably ambiguous, even an otherwise definitive
    # rejection cannot retire that intent; broker lookup decides its outcome.
    trading.timeout_only = True
    assert await restarted.execute(SYMBOL, "buy", 1, 100, clock[0], 2) is None
    ambiguous_id = trading.submitted[-1].client_order_id
    ambiguous = (await restarted._intents())[ambiguous_id]
    data = json.loads(ambiguous.content_snippet)
    assert data["submission_ambiguous"] and not ambiguous.acted_on
    async with restarted.ownership():
        await restarted._retire(ambiguous, data, "rejected", "HTTP 422: Unprocessable Entity",
                                status_code=422)
    assert not (await restarted._intents())[ambiguous_id].acted_on
    assert ambiguous_id in restarted.pending
    trading.order(ambiguous_id, qty=None, notional=100)
    trading.holdings["BTC/USD"] += 1
    await restarted.prepare(clock[0])
    await restarted.prepare(clock[0])
    assert len(await transactions(ledger)) == 3
    assert (await ledger.positions("crypto"))[0].quantity == 3


async def test_inflight_submission_stays_pending_and_late_retired_fill_reopens_once(tmp_path, ledger):
    loop = asyncio.get_running_loop()
    started, returned = asyncio.Event(), asyncio.Event()
    release = threading.Event()

    class SlowTrading(FakeTrading):
        outcome = "slow"

        def submit_order(self, request):
            if self.outcome == "filled":
                return self._submit_order(request)
            if self.outcome != "slow":
                self.submitted.append(request)
                if self.outcome == "rejected":
                    raise APIError(json.dumps({"code": 42210000, "message": "invalid order size"}),
                                   SimpleNamespace(response=SimpleNamespace(status_code=422)))
                raise TimeoutError("submission outcome unknown")
            loop.call_soon_threadsafe(started.set)
            try:
                if not release.wait(10):
                    raise TimeoutError("test worker was not released")
                return self._submit_order(request)
            finally:
                loop.call_soon_threadsafe(returned.set)

    clock, monotonic = [NOW], [0]
    trading = SlowTrading()
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0],
                              monotonic_clock=lambda: monotonic[0])
    await executor.prepare(NOW)
    operation = asyncio.create_task(executor.execute(SYMBOL, "buy", 1, 100, NOW, 0))
    coid = make_client_order_id("crypto", "BTC", "20261125", 0)
    try:
        await asyncio.wait_for(started.wait(), 5)
        # Cancelling the coroutine reproduces an abandoned asyncio wait without
        # sleeping through a real HTTP timeout. Its sync worker remains alive.
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
        recovered_broker = await broker_for(tmp_path, trading)
        recovered = CryptoExecutor(recovered_broker, ledger, 25, clock=lambda: clock[0],
                                   monotonic_clock=lambda: monotonic[0])
        assert recovered_broker.submission_in_flight(coid)
        for seconds in (0, 60, 600):
            clock[0], monotonic[0] = NOW + timedelta(seconds=seconds), seconds
            await recovered.prepare(clock[0])
            assert not (await recovered._intents())[coid].acted_on
            assert coid in recovered.pending and not await transactions(ledger)
        release.set()
        await asyncio.wait_for(returned.wait(), 5)
        await recovered.prepare(clock[0])
        assert (await recovered._intents())[coid].acted_on
        assert len(await transactions(ledger)) == 1
    finally:
        release.set()
        if not operation.done():
            operation.cancel()
        await asyncio.gather(operation, return_exceptions=True)
        await asyncio.wait_for(returned.wait(), 5)

    # A different request really returns ambiguously with no visible order.
    # Retirement unblocks trading, but later broker evidence reverses it.
    trading.outcome = "ambiguous"
    clock[0], monotonic[0] = NOW + timedelta(seconds=601), 601
    assert await recovered.execute(SYMBOL, "buy", 1, 100, clock[0], 1) is None
    late_id = trading.submitted[-1].client_order_id
    for seconds in (661, 1201):
        clock[0], monotonic[0] = NOW + timedelta(seconds=seconds), seconds
        await recovered.prepare(clock[0])
    retired = (await recovered._intents())[late_id]
    assert retired.acted_on and json.loads(retired.content_snippet)["status"] == "not_accepted"
    # Another same-symbol trade can be booked after retirement. The late fill
    # must be compared with the current ledger, not its stale position_before.
    trading.outcome = "filled"
    assert await recovered.execute(SYMBOL, "buy", 1, 100, clock[0], 2) is not None
    trading.order(late_id, qty=None, notional=100)
    trading.holdings["BTC/USD"] += 1
    restarted = CryptoExecutor(await broker_for(tmp_path, trading), ledger, 25,
                               clock=lambda: clock[0])
    await restarted.prepare(clock[0])
    assert restarted.fills[0]["client_order_id"] == late_id
    assert (await restarted._intents())[late_id].acted_on
    await restarted.prepare(clock[0])
    assert len(await transactions(ledger)) == len(trading.submitted) == 3
    assert (await ledger.positions("crypto"))[0].quantity == 3
    assert await ledger.cash("crypto") == pytest.approx(699.25)

    # Recent definitive rejections also get the evidence check, covering
    # accepted orders retired by the older duplicate-ID classification.
    trading.outcome = "rejected"
    assert await restarted.execute(SYMBOL, "buy", 1, 100, clock[0], 3) is None
    rejected_id = trading.submitted[-1].client_order_id
    rejected = (await restarted._intents())[rejected_id]
    assert rejected.acted_on and json.loads(rejected.content_snippet)["status"] == "rejected"
    trading.order(rejected_id, qty=None, notional=100)
    trading.holdings["BTC/USD"] += 1
    await restarted.prepare(clock[0])
    assert restarted.fills[0]["client_order_id"] == rejected_id
    await restarted.prepare(clock[0])
    assert len(await transactions(ledger)) == len(trading.submitted) == 4
    assert (await ledger.positions("crypto"))[0].quantity == 4
    assert await ledger.cash("crypto") == pytest.approx(599)

    # Elapsed time within one process follows monotonic time even when the
    # wall clock moves twelve hours ahead between absence observations.
    trading.outcome = "ambiguous"
    clock[0], monotonic[0] = NOW + timedelta(seconds=1202), 1202
    timed = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0],
                           monotonic_clock=lambda: monotonic[0])
    assert await timed.execute(SYMBOL, "buy", 1, 100, clock[0], 4) is None
    timed_id = trading.submitted[-1].client_order_id
    for seconds in (60, 120):
        clock[0] = NOW + timedelta(hours=12, seconds=1202 + seconds)
        monotonic[0] = 1202 + seconds
        await timed.prepare(clock[0])
        assert not (await timed._intents())[timed_id].acted_on
    assert len(json.loads((await timed._intents())[timed_id].content_snippet)[
        "not_found_lookup_times"]) == 3

    # After a restart only persisted wall times remain. Backward time and a
    # jump of more than one day both begin a fresh ten-minute observation window.
    for jump in (timedelta(days=-1), timedelta(days=2)):
        clock[0] += jump
        monotonic[0] += 1
        wall_start, monotonic_start = clock[0], monotonic[0]
        timed = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0],
                               monotonic_clock=lambda: monotonic[0])
        await timed.prepare(clock[0])
        row = (await timed._intents())[timed_id]
        assert not row.acted_on
        assert len(json.loads(row.content_snippet)["not_found_lookup_times"]) == 1
        for seconds in (60, 120):
            clock[0], monotonic[0] = wall_start + timedelta(seconds=seconds), monotonic_start + seconds
            await timed.prepare(clock[0])
            assert not (await timed._intents())[timed_id].acted_on
    clock[0], monotonic[0] = wall_start + timedelta(seconds=600), monotonic_start + 600
    await timed.prepare(clock[0])
    assert (await timed._intents())[timed_id].acted_on
    assert len(await transactions(ledger)) == 4


async def test_exact_cash_fee_roundoff_and_legacy_tiny_problem_do_not_block_buys(tmp_path):
    db = Database(tmp_path / "exact-cash.db")
    await db.initialize()
    ledger = SleeveLedger(db)
    try:
        await ledger.initialise({"crypto": 100.10})
        trading = FakeTrading()
        broker = await broker_for(tmp_path, trading)
        executor = CryptoExecutor(broker, ledger, 10)
        await executor.prepare(NOW)
        fill = await executor.execute(SYMBOL, "buy", 1, 100, NOW, 0)
        assert fill["quantity"] == 1 and fill["fees"] == pytest.approx(0.1)
        assert "fee_shortfall" not in fill and not executor.problems
        first_id = trading.submitted[0].client_order_id
        row = (await executor._intents())[first_id]
        data = json.loads(row.content_snippet)
        assert "booking_problem" not in data and "fee_shortfall" not in data["booking"]
        assert await ledger.cash("crypto") == pytest.approx(0)
        # Model the old persisted false positive; both prepare and execute load it.
        data["booking_problem"] = {"symbol": SYMBOL, "fee_shortfall": 5.69e-15,
                                   "reason": "Crypto buy fee reduced to fit ledger cash"}
        async with db.session() as session:
            saved = await session.get(EventRecord, row.id)
            saved.content_snippet = json.dumps(data)
            await session.commit()
        executor = CryptoExecutor(broker, ledger, 10)
        await executor.prepare(NOW)
        assert not executor.problems
        assert await executor.execute(SYMBOL, "sell", 0.6, 100, NOW, 1) is not None
        buy = await executor.execute(SYMBOL, "buy", 0.5, 100, NOW, 2)
        assert buy is not None and trading.submitted[-1].notional == 50
        assert len(trading.submitted) == 3 and not executor.problems
    finally:
        await db.close()


async def test_cancelled_sale_exact_minimum_remainder_keeps_slot_and_sells(tmp_path, ledger):
    await ledger.record_fill("crypto", SYMBOL, "buy", 1.001, 100, 0, "seed", NOW)
    trading = FakeTrading(fill_fraction=1 / 1.001)
    trading.holdings["BTC/USD"] = 1.001
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 0, wait_seconds=0, poll_seconds=0)
    await executor.prepare(NOW)
    sale = await executor.execute(SYMBOL, "sell", 1.001, 100, NOW, 0)
    assert sale["quantity"] == 1 and trading.cancelled
    trading.holdings["BTC/USD"] = 0.001  # Exact broker decimal; ledger subtraction remains a float.
    position = (await ledger.positions("crypto"))[0]
    assert position.quantity == 0.0009999999999998899
    cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper", "max_positions": 1})
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db, broker=broker)
    assert sleeve.holdings([position]) == [position]
    decision = decide({SYMBOL: 1, "ETH/USDT": 1}, {SYMBOL}, [SYMBOL, "ETH/USDT"], {}, False,
                      cfg.crypto_swing)
    assert decision.buys == []
    executor = CryptoExecutor(broker, ledger, 0)
    await executor.prepare(NOW)
    trading.fill_fraction = 1
    sale = await executor.execute(SYMBOL, "sell", position.quantity, 100, NOW, 1)
    assert sale["quantity"] == 0.001 and trading.submitted[-1].qty == 0.001
    assert trading.holdings["BTC/USD"] == 0 and await ledger.positions("crypto") == []
    await executor.prepare(NOW)


def test_crypto_amounts_snap_grid_noise_and_apply_half_cent_tolerance():
    asset = CryptoAsset(SYMBOL, 0.001, 0.001)
    for quantity in (0.001, 0.0009999999999998899, 0.001000000000000112):
        assert compare_quantity(quantity, 0.001, 0.001) == 0
        assert float(snap_quantity(quantity, 0.001)) == floor_quantity(quantity, 0.001) == 0.001
        assert not is_dust(SYMBOL, quantity, mode="alpaca_paper", assets={SYMBOL: asset})
    assert compare_quantity(0.000999999, 0.001, 0.001) < 0
    assert floor_quantity(0.000999999, 0.001) == 0
    assert compare_quantity(0.001000001, 0.001, 0.001) > 0
    assert floor_quantity(0.001000001, 0.001) == 0.001
    assert compare_quantity(1.00000001 - 1, 0.00000001, 0.000000001) == 0
    assert floor_quantity(1.00000001 - 1, 0.000000001) == 0.00000001
    for difference in (5.69e-15, 0.004999):
        assert money_difference(difference, 0) == 0
    assert money_difference(0.005, 0) > 0 and money_difference(0.005001, 0) > 0
    assert money_difference(-0.005, 0) < 0


async def test_retired_buy_reserves_cash_until_late_fill_or_expiry(tmp_path, monkeypatch, caplog):
    class InvisibleTrading(FakeTrading):
        hide_next = True

        async def submit_order(self, request):
            if self.hide_next:
                self.hide_next = False
                self.submitted.append(request)
                stored = (await executor._intents())[request.client_order_id]
                data = json.loads(stored.content_snippet)
                assert data["submission_attempted"] and data["reserved_cash"] == pytest.approx(99.999375)
                raise TimeoutError("submission outcome unknown")
            return await super().submit_order(request)

    class Market:
        async def universe(self, now, cfg, **kwargs):
            return ["ETH/USDT"]

        async def last_prices(self, pairs):
            return dict.fromkeys(pairs, 100)

        async def daily_candles(self, pair, **kwargs):
            return [MarketData(pair, 100, 101, 99, 100, 1000,
                               timestamp=NOW.replace(hour=0, minute=0) - timedelta(days=1))]

    monkeypatch.setattr("mrmrktkt.crypto_swing.sleeve.flip_signal", lambda *args: 1)
    monkeypatch.setattr("mrmrktkt.crypto_swing.sleeve.compute_ut_bot",
                        lambda *args, **kwargs: SimpleNamespace(position=1, days_since_flip=1))
    caplog.set_level("INFO", logger="mrmrktkt.crypto_swing.execution")
    for expires in (False, True):
        db = Database(tmp_path / f"reserved-{expires}.db")
        await db.initialize()
        ledger = SleeveLedger(db)
        try:
            await ledger.initialise({"crypto": 1000})
            trading = InvisibleTrading(symbols=("BTC/USD", "ETH/USD", *[f"C{i}/USD" for i in range(9)]))
            for index in range(9):
                await ledger.record_fill("crypto", f"C{index}/USDT", "buy", 1, 100, 0,
                                         f"seed-{index}", NOW)
                trading.holdings[f"C{index}/USD"] = 1
            assert await ledger.cash("crypto") == 100
            clock = [NOW]
            broker = await broker_for(tmp_path / str(expires), trading)
            executor = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0],
                                      monotonic_clock=lambda: (clock[0] - NOW).total_seconds())
            await executor.prepare(NOW)
            assert await executor.execute(SYMBOL, "buy", 1, 100, NOW, 0, notional=99.75) is None
            coid = trading.submitted[-1].client_order_id
            for seconds in (60, 600):
                clock[0] = NOW + timedelta(seconds=seconds)
                await executor.prepare(clock[0])
            retired = (await executor._intents())[coid]
            assert retired.acted_on and json.loads(retired.content_snippet)["status"] == "not_accepted"
            assert not executor.pending and not executor.blocked_symbols
            if expires:
                # Upgrade a pre-fix retired intent without releasing its reservation.
                async with db.session() as session:
                    old = await session.get(EventRecord, retired.id)
                    data = json.loads(old.content_snippet)
                    data.pop("reserved_cash")
                    old.content_snippet = json.dumps(data)
                    await session.commit()
            cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper", "cost_bps": 25})
            sleeve = CryptoSwingSleeve(cfg, ledger, Market(), db, broker=broker,
                                      stock_broker=SimpleNamespace(read_account_identity=lambda: "stock-paper"))
            # The sleeve sees durable reservations before it has an executor.
            assert sleeve._executor is None
            assert await sleeve.reserved_cash() == pytest.approx(99.999375)
            executor = CryptoExecutor(await broker_for(tmp_path / str(expires), trading), ledger, 25,
                                      clock=lambda: clock[0])
            sleeve._executor = executor
            await executor.prepare(clock[0])
            assert await executor.reserved_cash() == pytest.approx(99.999375)
            restored = json.loads((await executor._intents())[coid].content_snippet)
            assert restored["reserved_cash"] == pytest.approx(99.999375)
            assert await executor.execute("ETH/USDT", "buy", 1, 100, clock[0], 1, notional=99.75) is None
            report = await sleeve._run_daily_owned(clock[0])
            assert report.skipped["ETH/USDT"] == "Insufficient cash" and not report.buys
            assert report.reserved_cash == pytest.approx(99.999375)
            async with db.session() as session:
                stored = await session.scalar(select(EventRecord).where(
                    EventRecord.event_type == "daily_report").order_by(EventRecord.id.desc()))
            assert json.loads(stored.content_snippet)["reserved_cash"] == pytest.approx(99.999375)
            app_state = SimpleNamespace(config=SimpleNamespace(v2=cfg), sleeve_ledger=ledger,
                                        crypto_swing_sleeve=sleeve)
            view = await v2_crypto(SimpleNamespace(app=SimpleNamespace(state=app_state)))
            assert view["reserved_cash"] == pytest.approx(99.999375)
            assert len(trading.submitted) == 1
            if expires:
                # The window is measured from retirement, matching retired-order lookups.
                clock[0] += timedelta(days=7)
                await executor.prepare(clock[0])
                assert await executor.reserved_cash() == pytest.approx(99.999375)
                clock[0] += timedelta(seconds=1)
                await executor.prepare(clock[0])
                assert await sleeve.reserved_cash() == 0
                restarted = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0])
                await restarted.prepare(clock[0])
                assert await restarted.reserved_cash() == 0
                assert sum("cash reservation expired" in record.message for record in caplog.records) == 1
                fill = await restarted.execute("ETH/USDT", "buy", 1, 100, clock[0], 2, notional=99.75)
                assert fill is not None
                assert len(trading.submitted) == 2
            else:
                trading.order(coid, qty=None, notional=99.75, filled=0.9975)
                trading.holdings["BTC/USD"] = 0.9975
                await executor.prepare(clock[0])
                assert executor.fills[0]["client_order_id"] == coid
                assert not executor.problems and not executor.pending
                assert "fee_shortfall" not in executor.fills[0]
                assert await sleeve.reserved_cash() == 0
                await executor.prepare(clock[0])
            purchases = [row for row in await transactions(ledger) if not row.client_order_id.startswith("seed-")]
            assert len(purchases) == 1
            spending = sum(row.quantity * row.price + row.fees for row in purchases)
            assert spending <= 100 and await ledger.cash("crypto") == pytest.approx(100 - spending)
        finally:
            await db.close()


async def test_reopened_buy_after_sale_uses_current_position_cost(tmp_path, ledger):
    class InvisibleTrading(FakeTrading):
        hide_next = True

        async def submit_order(self, request):
            if self.hide_next:
                self.hide_next = False
                self.submitted.append(request)
                raise TimeoutError("submission outcome unknown")
            result = await super().submit_order(request)
            result.filled_at = clock[0]
            return result

    await ledger.record_fill("crypto", SYMBOL, "buy", 1, 300, 0, "seed", NOW - timedelta(days=1))
    clock = [NOW]
    trading = InvisibleTrading(fill_price=200)
    trading.holdings["BTC/USD"] = 1
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0],
                              monotonic_clock=lambda: (clock[0] - NOW).total_seconds())
    await executor.prepare(NOW)
    assert await executor.execute(SYMBOL, "buy", 1, 200, NOW, 0, notional=200) is None
    coid = trading.submitted[-1].client_order_id
    # Existing persisted intents may still contain the original holding's cost.
    async with ledger._db.session() as session:
        row = await session.scalar(select(EventRecord).where(EventRecord.headline == coid))
        data = json.loads(row.content_snippet)
        data["avg_cost"] = 300
        row.content_snippet = json.dumps(data)
        await session.commit()
    for seconds in (60, 600):
        clock[0] = NOW + timedelta(seconds=seconds)
        await executor.prepare(clock[0])
    clock[0] += timedelta(minutes=1)
    sale = await executor.execute(SYMBOL, "sell", 1, 200, clock[0], 1)
    assert sale["avg_cost"] == 300 and await ledger.positions("crypto") == []
    trading.order(coid, qty=None, notional=200, filled=1, price=200)
    trading.holdings["BTC/USD"] = 1
    restarted = CryptoExecutor(await broker_for(tmp_path, trading), ledger, 25, clock=lambda: clock[0])
    await restarted.prepare(clock[0])
    position = (await ledger.positions("crypto"))[0]
    assert position.quantity == 1 and position.avg_cost == 200
    fill = restarted.fills[0]
    assert fill["price"] == 200 and "avg_cost" not in fill
    cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper"})
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db, broker=broker)
    sleeve._executor = restarted
    report = SwingReport(clock[0].date().isoformat())
    sleeve._capture_execution(report)
    assert report.buys == [fill] and "avg_cost" not in report.buys[0]
    cash = await ledger.cash("crypto")
    await CryptoExecutor(broker, ledger, 25, clock=lambda: clock[0]).prepare(clock[0])
    assert len(await transactions(ledger)) == 3 and await ledger.cash("crypto") == cash
    position = (await ledger.positions("crypto"))[0]
    assert position.quantity == 1 and position.avg_cost == 200


async def test_account_summary_cache_deduplicates_reads_and_keeps_last_good_values(tmp_path):
    class AccountTrading(FakeTrading):
        calls = 0
        unavailable = False
        cash = "100000"

        async def get_account(self):
            self.calls += 1
            await asyncio.sleep(0)
            if self.unavailable:
                raise TimeoutError("private account details must not escape")
            return SimpleNamespace(cash=self.cash, equity="100123.45", account_number="private")

    trading = AccountTrading()
    broker = AlpacaCryptoBroker(tmp_path, trading_client=trading, quote_client=FakeQuotes())
    result = await asyncio.gather(*(broker.read_account_summary() for _ in range(3)))
    fresh = {"cash": 100000, "equity": 100123.45, "stale": False}
    assert result == [fresh] * 3
    assert trading.calls == 1
    trading.unavailable = True
    assert await broker.read_account_summary() == fresh
    assert trading.calls == 1
    broker._summary_checked -= 61
    broker._summary_updated -= 61
    stale = await broker.read_account_summary()
    assert stale == {"cash": 100000, "equity": 100123.45, "stale": True}
    await broker._summary_task
    assert await broker.read_account_summary() == stale and trading.calls == 2
    first_failure = AlpacaCryptoBroker(tmp_path, trading_client=trading, quote_client=FakeQuotes())
    assert await first_failure.read_account_summary() == {"cash": None, "equity": None, "stale": True}
    await first_failure._summary_task
    assert await first_failure.read_account_summary() == {"cash": None, "equity": None, "stale": True}
    assert trading.calls == 3
    trading.unavailable = False
    broker._summary_checked -= 61
    assert await broker.read_account_summary() == fresh

    # The first read after a quiet minute should already include the new balance.
    trading.cash = "100050"
    broker._summary_checked -= 61
    broker._summary_updated -= 61
    assert await broker.read_account_summary() == {**fresh, "cash": 100050}


async def test_crypto_dashboard_returns_cached_figures_without_cancelling_slow_account_refresh(
        tmp_path, ledger, monkeypatch):
    from mrmrktkt.crypto_swing import alpaca

    monkeypatch.setattr(alpaca, "_ACCOUNT_SUMMARY_WAIT", 0.01)
    release = threading.Event()
    started = asyncio.Event()
    loop = asyncio.get_running_loop()

    class BlockedTrading(FakeTrading):
        calls = 0
        cash = "100000"

        def get_account(self):
            self.calls += 1
            loop.call_soon_threadsafe(started.set)
            if not release.wait(5):
                raise TimeoutError("test broker read was not released")
            return SimpleNamespace(cash=self.cash, equity="100123.45")

    trading = BlockedTrading()
    broker = AlpacaCryptoBroker(tmp_path, trading_client=trading, quote_client=FakeQuotes())
    cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper"})
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db, broker=broker)
    app_state = SimpleNamespace(config=SimpleNamespace(v2=cfg), sleeve_ledger=ledger, crypto_swing_sleeve=sleeve)
    request = SimpleNamespace(app=SimpleNamespace(state=app_state))

    async def three_requests():
        return await asyncio.wait_for(asyncio.gather(*(v2_crypto(request) for _ in range(3))), 1)

    try:
        # No warm cache: even the first three real route calls must finish while the SDK is blocked.
        views = await three_requests()
        assert all(view["account"]["cash"] is None and view["account"]["equity"] is None
                   and view["account"]["stale"] is True for view in views)
        await asyncio.wait_for(started.wait(), 1)
        assert trading.calls == 1 and not broker._summary_task.done()
        release.set()
        await asyncio.wait_for(broker._summary_task, 1)
        assert (await v2_crypto(request))["account"]["cash"] == 100000
        assert (await v2_crypto(request))["account"]["stale"] is False

        # Expired figures are returned after the brief wait, and the order path remains available.
        release.clear()
        started.clear()
        trading.cash = "100050"
        broker._summary_checked -= 61
        broker._summary_updated -= 61
        views = await three_requests()
        assert all(view["account"]["cash"] == 100000 and view["account"]["equity"] == 100123.45
                   and view["account"]["stale"] is True
                   for view in views)
        await asyncio.wait_for(started.wait(), 1)
        assert trading.calls == 2 and not broker._summary_task.done()
        assert await asyncio.wait_for(broker.reference_price(SYMBOL, "buy"), 1) == 100
        release.set()
        await asyncio.wait_for(broker._summary_task, 1)
        fresh = (await v2_crypto(request))["account"]
        assert fresh["cash"] == 100050 and fresh["equity"] == 100123.45 and fresh["stale"] is False

        # A deadline records failure without freeing the slot of a still-running SDK worker.
        assert alpaca._ACCOUNT_SUMMARY_TIMEOUT == 10
        monkeypatch.setattr(alpaca, "_ACCOUNT_SUMMARY_TIMEOUT", 0.01)
        release.clear()
        broker._summary_checked -= 61
        broker._summary_updated -= 61
        await three_requests()
        await asyncio.wait_for(broker._summary_task, 1)
        assert trading.calls == 3 and not broker._summary_operation.done()
        broker._summary_checked -= 61
        assert all(view["account"]["cash"] == 100050 for view in await three_requests())
        assert trading.calls == 3
        broker._summary_checked += 61
        release.set()
        await asyncio.wait_for(broker._summary_operation, 1)
        views = await three_requests()
        assert all(view["account"]["cash"] == 100050 and view["account"]["stale"] is True
                   for view in views)
        assert trading.calls == 3  # Failed refreshes retain figures and throttle the next attempt.
    finally:
        release.set()
        if (refresh := getattr(broker, "_summary_task", None)) is not None:
            await asyncio.wait_for(refresh, 2)
        if (operation := getattr(broker, "_summary_operation", None)) is not None:
            await asyncio.wait_for(operation, 2)


async def test_shutdown_closes_blocked_crypto_account_refresh(tmp_path, monkeypatch):
    import socket
    import time

    from alpaca.common.rest import RESTClient
    from requests import Session
    from urllib3.connection import HTTPConnection

    from mrmrktkt.core.bootstrap import SystemBootstrap

    original_getresponse = HTTPConnection.getresponse
    for headers in (b"", b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 100\r\n\r\n{"):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        reader, peer = socket.socketpair()  # No listening socket, DNS, or network access.
        calls, workers, closed, sequence = [], [], set(), []
        if headers:
            peer.sendall(headers)

        class AccountClient(RESTClient):
            def __init__(self):
                super().__init__("http://crypto.test", api_key="fake", secret_key="fake")

            def get_account(self):
                calls.append("read")
                return SimpleNamespace(**self.get("/account"))

        def connected_socket(connection):
            assert connection.host == "crypto.test"
            workers.append(threading.current_thread())
            return reader

        def getresponse(connection):
            if not headers:
                loop.call_soon_threadsafe(started.set)
            response = original_getresponse(connection)
            if headers:
                assert connection.sock is None  # The body still owns the detached socket.
                loop.call_soon_threadsafe(started.set)
            return response

        monkeypatch.setattr(HTTPConnection, "_new_conn", connected_socket)
        monkeypatch.setattr(HTTPConnection, "getresponse", getresponse)
        broker = AlpacaCryptoBroker(tmp_path, trading_client=AccountClient(),
                                   quote_client=SimpleNamespace(_session=Session()))
        summary = broker._account_summary_client()
        # A held response must be interrupted by close, not by the normal read deadline.
        summary._session.get_adapter("http://crypto.test")._request_timeout = (2, 30)
        for name, client in (("summary", summary), ("orders", broker._mutations),
                             ("reads", broker._trading), ("quotes", broker._quotes)):
            session = client._session
            session.trust_env = False
            original = session.close

            def close_session(name=name, original=original):
                assert sequence and sequence[0] == "controls stopped"
                closed.add(name)
                sequence.append(name)
                original()

            monkeypatch.setattr(session, "close", close_session)

        async def stop_controls():
            assert not closed  # Keep the existing shutdown order before closing order clients.
            sequence.append("controls stopped")

        bootstrap = SystemBootstrap(tmp_path)
        bootstrap.crypto_swing_sleeve = SimpleNamespace(broker=broker)
        bootstrap.trading_control = SimpleNamespace(stop=stop_controls)
        try:
            read = asyncio.create_task(broker.read_account_summary())
            await asyncio.wait_for(started.wait(), 1)
            refresh, worker = broker._summary_task, workers[0]
            assert worker.is_alive() and not refresh.done()
            before = time.monotonic()
            await asyncio.wait_for(bootstrap.shutdown(), 5)
            assert time.monotonic() - before < 5
            assert (await read)["stale"]
            assert refresh.done() and broker._summary_operation.done() and not worker.is_alive()
            assert closed == {"summary", "orders", "reads", "quotes"}
            broker._summary_checked = None
            assert (await broker.read_account_summary())["stale"]
            await asyncio.sleep(0)
            assert calls == ["read"] and broker._summary_task is refresh
            await asyncio.wait_for(broker.close(), 1)  # Closing twice is harmless.

            queued = AlpacaCryptoBroker(tmp_path, trading_client=FakeTrading(), quote_client=FakeQuotes())
            read = asyncio.create_task(queued.read_account_summary())
            await asyncio.sleep(0)
            await queued.close()  # Also close safely before the refresh gets its first turn.
            assert (await read)["stale"]
            assert queued._summary_task.done() and queued._summary_thread is None
            await queued.read_account_summary()
            assert queued._summary_thread is None
        finally:
            peer.close()
            reader.close()
            for worker in workers:
                worker.join(timeout=1)


async def test_crypto_account_panel_uses_separate_account_ledger_dust_and_simulated_null(tmp_path, ledger):
    trading = FakeTrading()
    broker = await broker_for(tmp_path, trading)

    async def account():
        return SimpleNamespace(cash="100000", equity="100200", account_number="never exposed")

    trading.get_account = account
    cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper"})
    sleeve = CryptoSwingSleeve(cfg, ledger, SimpleNamespace(cache_dir=tmp_path), ledger._db, broker=broker)
    await ledger.record_fill("crypto", SYMBOL, "buy", 0.0005, 100, 0, "dust", NOW)
    async with ledger._db.session() as session:
        session.add(EventRecord(source="v2-monitor", event_type="daily_prices", headline="crypto:2026-11-25",
                                content_snippet=json.dumps({SYMBOL: 120}), acted_on=True))
        await session.commit()
    app_state = SimpleNamespace(config=SimpleNamespace(v2=cfg), sleeve_ledger=ledger, crypto_swing_sleeve=sleeve)
    request = SimpleNamespace(app=SimpleNamespace(state=app_state))
    await broker.read_account_summary()
    await broker._summary_task
    view = await v2_crypto(request)
    assert view["positions"] == []
    assert view["execution"] == "alpaca_paper" and view["reserved_cash"] == 0
    assert view["account"] == {
        "cash": 100000, "equity": 100200, "stale": False,
        "strategy_cash": pytest.approx(999.95), "strategy_value": pytest.approx(1000.01),
        "match": {"ok": None, "checked_at": None, "differences": []},
        "orders": [], "dust": [{"symbol": SYMBOL, "quantity": 0.0005, "value": 0.06}],
    }
    assert "never exposed" not in json.dumps(view)

    async def unavailable():
        raise TimeoutError("private failure")

    trading.get_account = unavailable
    broker._summary_checked -= 61
    broker._summary_updated -= 61
    stale = (await v2_crypto(request))["account"]
    assert stale["cash"] == 100000 and stale["equity"] == 100200 and stale["stale"] is True
    await broker._summary_task
    cfg.crypto_swing.mode = "paper"
    assert (await v2_crypto(request))["account"] is None


async def test_crypto_account_match_persists_mismatch_and_unknown_after_restart(tmp_path, ledger):
    trading = FakeTrading()
    broker = await broker_for(tmp_path, trading)
    executor = CryptoExecutor(broker, ledger, 25, clock=lambda: NOW)
    await executor.reconcile()
    trading.holdings["BTC/USD"] = 0.5
    with pytest.raises(BrokerUnavailableError, match="ledger 0, broker 0.5"):
        await executor.reconcile()
    restarted_db = Database(tmp_path / "crypto.db")
    await restarted_db.initialize()
    try:
        restarted_ledger = SleeveLedger(restarted_db)
        cfg = V2Config(enabled=True, crypto_swing={"enabled": True, "mode": "alpaca_paper"})
        app_state = SimpleNamespace(config=SimpleNamespace(v2=cfg), sleeve_ledger=restarted_ledger)
        request = SimpleNamespace(app=SimpleNamespace(state=app_state))
        match = (await v2_crypto(request))["account"]["match"]
        assert match == {"ok": False, "checked_at": NOW.isoformat(),
                         "differences": [{"symbol": SYMBOL, "recorded": 0, "account": 0.5}]}
        restarted = CryptoExecutor(broker, restarted_ledger, 25, clock=lambda: NOW + timedelta(days=1))

        async def unavailable():
            raise TimeoutError("private transport error")

        trading.get_all_positions = unavailable
        with pytest.raises(BrokerUnavailableError):
            await restarted.reconcile()
        match = (await v2_crypto(request))["account"]["match"]
        assert match == {"ok": None, "checked_at": (NOW + timedelta(days=1)).isoformat(), "differences": []}
    finally:
        await restarted_db.close()
