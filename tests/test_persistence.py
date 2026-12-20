"""Tests for TradePersistence: retry logic, failed-trade buffer, reconciliation."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select, text

from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.execution.manager import OrderFilledEvent, OrderPlacedEvent, PositionUpdateEvent
from mrmrktkt.execution.persistence import TradePersistence, _MAX_PERSIST_RETRIES
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import Position, Trade


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def db(tmp_data_dir: Path) -> Database:
    database = Database(tmp_data_dir / "test_persist.db")
    await database.initialize()
    yield database
    await database.close()


@pytest.fixture
def event_bus() -> EventBus:
    return EventBus()


@pytest.fixture
def persistence(event_bus: EventBus, db: Database) -> TradePersistence:
    tp = TradePersistence(event_bus=event_bus, db=db)
    tp.subscribe()
    return tp


# ---------------------------------------------------------------------------
# Helper: simple broker-like position stub for reconciliation tests
# ---------------------------------------------------------------------------


class _FakePosition:
    def __init__(self, symbol: str):
        self.symbol = symbol


# ---------------------------------------------------------------------------
# 1. Happy path — trade persisted on fill
# ---------------------------------------------------------------------------


async def test_trade_persisted_on_fill(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """OrderPlacedEvent followed by OrderFilledEvent writes a Trade row."""
    await event_bus.publish(OrderPlacedEvent(
        symbol="AAPL", action="BUY", instrument="STOCK",
        quantity=50, order_type="MARKET", order_id="ord-1",
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="AAPL", action="BUY", order_id="ord-1",
        filled_quantity=50, filled_price=195.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "AAPL")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    trade = trades[0]
    assert trade.symbol == "AAPL"
    assert trade.action == "BUY"
    assert trade.quantity == 50
    assert trade.entry_price == pytest.approx(195.0)
    assert trade.exit_price is None
    assert trade.status == "open"
    assert trade.instrument_type == "STOCK"


# ---------------------------------------------------------------------------
# 2. Position record created on BUY
# ---------------------------------------------------------------------------


async def test_position_opened_on_buy(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """PositionUpdateEvent with action='opened' creates an open Position row."""
    await event_bus.publish(PositionUpdateEvent(
        symbol="MSFT", action="opened", quantity=100, avg_cost=320.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Position).where(Position.symbol == "MSFT")
        )
        positions = result.scalars().all()

    assert len(positions) == 1
    pos = positions[0]
    assert pos.status == "open"
    assert pos.quantity == 100
    assert pos.entry_price == pytest.approx(320.0)


# ---------------------------------------------------------------------------
# 3. Position marked closed on SELL
# ---------------------------------------------------------------------------


async def test_position_closed_on_sell(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """PositionUpdateEvent with action='closed' marks the open Position closed."""
    # First open the position
    await event_bus.publish(PositionUpdateEvent(
        symbol="TSLA", action="opened", quantity=20, avg_cost=250.0,
    ))
    # Then close it
    await event_bus.publish(PositionUpdateEvent(
        symbol="TSLA", action="closed", quantity=20, avg_cost=270.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Position).where(Position.symbol == "TSLA")
        )
        positions = result.scalars().all()

    assert len(positions) == 1
    assert positions[0].status == "closed"


# ---------------------------------------------------------------------------
# 4. Retry on transient DB failure
# ---------------------------------------------------------------------------


async def test_retry_on_db_failure(event_bus: EventBus, db: Database):
    """DB failure on first attempt is retried; second attempt succeeds."""
    call_count = 0
    original_session = db.session

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def flaky_session():
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("Transient DB error")
        async with original_session() as s:
            yield s

    tp = TradePersistence(event_bus=event_bus, db=db)
    tp.subscribe()

    with patch.object(db, "session", flaky_session):
        with patch("mrmrktkt.execution.persistence.asyncio.sleep", new=AsyncMock()):
            await event_bus.publish(OrderPlacedEvent(
                symbol="GOOG", action="BUY", instrument="STOCK",
                quantity=10, order_type="MARKET", order_id="ord-retry",
            ))
            await event_bus.publish(OrderFilledEvent(
                symbol="GOOG", action="BUY", order_id="ord-retry",
                filled_quantity=10, filled_price=140.0,
            ))

    # After retry the trade should be in DB
    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "GOOG")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    assert trades[0].symbol == "GOOG"
    # First call raised, second succeeded
    assert call_count == 2


# ---------------------------------------------------------------------------
# 5. Failed trades buffer filled when all retries exhausted
# ---------------------------------------------------------------------------


async def test_failed_trades_buffer(event_bus: EventBus, db: Database):
    """When all retries fail, the trade is stored in _failed_trades buffer."""
    tp = TradePersistence(event_bus=event_bus, db=db)
    tp.subscribe()

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def always_failing_session():
        raise RuntimeError("DB is dead")
        yield  # noqa: unreachable

    with patch.object(db, "session", always_failing_session):
        with patch("mrmrktkt.execution.persistence.asyncio.sleep", new=AsyncMock()):
            await event_bus.publish(OrderPlacedEvent(
                symbol="AMZN", action="BUY", instrument="STOCK",
                quantity=5, order_type="MARKET", order_id="ord-fail",
            ))
            await event_bus.publish(OrderFilledEvent(
                symbol="AMZN", action="BUY", order_id="ord-fail",
                filled_quantity=5, filled_price=185.0,
            ))

    assert len(tp._failed_trades) == 1
    buffered = tp._failed_trades[0]
    assert buffered["symbol"] == "AMZN"
    assert buffered["action"] == "BUY"
    assert buffered["quantity"] == 5
    assert buffered["price"] == pytest.approx(185.0)
    assert tp.has_failed_records is True


# ---------------------------------------------------------------------------
# 6. Reconcile detects broker-only positions
# ---------------------------------------------------------------------------


async def test_reconcile_finds_broker_only(
    persistence: TradePersistence, db: Database
):
    """Positions in broker but missing from DB are flagged as broker_only."""
    broker_positions = [_FakePosition("NVDA"), _FakePosition("META")]
    # DB has no open positions

    result = await persistence.reconcile_positions(broker_positions)

    assert set(result["broker_only"]) == {"NVDA", "META"}
    assert result["db_only"] == []
    assert result["matched"] == []


# ---------------------------------------------------------------------------
# 7. Reconcile auto-closes stale DB positions
# ---------------------------------------------------------------------------


async def test_reconcile_skips_closure_when_broker_empty(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """When broker reports zero positions, DB positions are NOT closed.

    A fresh broker connection may not have loaded positions yet; closing
    them automatically would be unsafe, so the reconciler skips closure.
    """
    # Insert an open position directly into DB
    async with db.session() as session:
        pos = Position(
            symbol="STALE", instrument_type="STOCK",
            quantity=30, entry_price=100.0, current_price=100.0,
            status="open",
        )
        session.add(pos)
        await session.commit()

    # Broker reports no positions (fresh connection)
    result = await persistence.reconcile_positions([])

    assert "STALE" in result["db_only"]
    assert result["broker_only"] == []

    # DB row must remain open — broker empty means "don't know yet"
    async with db.session() as session:
        q = await session.execute(
            select(Position).where(Position.symbol == "STALE")
        )
        updated = q.scalar_one()
    assert updated.status == "open"


async def test_reconcile_closes_db_only_when_broker_has_other_positions(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """Positions in DB but not in broker are auto-closed when broker has other positions.

    When the broker confirms it has real positions (not a fresh/empty connection),
    DB-only positions are stale (closed server-side, e.g. by Alpaca bracket SL/TP)
    and should be marked closed.
    """
    # Insert two open DB positions
    async with db.session() as session:
        stale = Position(
            symbol="STALE", instrument_type="STOCK",
            quantity=30, entry_price=100.0, current_price=100.0,
            status="open",
        )
        active = Position(
            symbol="ACTIVE", instrument_type="STOCK",
            quantity=10, entry_price=200.0, current_price=200.0,
            status="open",
        )
        session.add(stale)
        session.add(active)
        await session.commit()

    # Broker knows only about ACTIVE, not STALE
    class _FakeBrokerPos:
        def __init__(self, symbol: str):
            self.symbol = symbol
            self.quantity = 10
            self.avg_cost = 200.0
            self.market_value = 2000.0

    result = await persistence.reconcile_positions([_FakeBrokerPos("ACTIVE")])

    assert "STALE" in result["db_only"]
    assert "ACTIVE" in result["matched"]

    # STALE position should be closed — broker confirms it doesn't exist
    async with db.session() as session:
        q = await session.execute(
            select(Position).where(Position.symbol == "STALE")
        )
        stale_row = q.scalar_one()
    assert stale_row.status == "closed"


# ---------------------------------------------------------------------------
# 8. retry_failed_trades succeeds on second call when DB recovers
# ---------------------------------------------------------------------------


async def test_retry_failed_trades(event_bus: EventBus, db: Database):
    """Buffered failed trades are persisted when retry_failed_trades() is called."""
    tp = TradePersistence(event_bus=event_bus, db=db)
    tp.subscribe()

    # Manually seed the buffer (simulating exhausted retries)
    tp._failed_trades.append({
        "symbol": "SHOP",
        "instrument_type": "STOCK",
        "action": "BUY",
        "order_id": "ord-buf",
        "quantity": 15,
        "price": 75.0,
        "timestamp": "2026-01-01T00:00:00+00:00",
    })

    retried = await tp.retry_failed_trades()

    assert retried == 1
    assert tp._failed_trades == []
    assert tp.has_failed_records is False

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "SHOP")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    assert trades[0].status == "open"
    assert trades[0].quantity == 15


# ---------------------------------------------------------------------------
# 9. retry_failed_positions succeeds
# ---------------------------------------------------------------------------


async def test_retry_failed_positions(event_bus: EventBus, db: Database):
    """Buffered failed positions are persisted when retry_failed_positions() is called."""
    tp = TradePersistence(event_bus=event_bus, db=db)
    tp.subscribe()

    tp._failed_positions.append({
        "symbol": "COIN",
        "action": "opened",
        "quantity": 25,
        "avg_cost": 210.0,
        "timestamp": "2026-01-01T00:00:00+00:00",
    })

    retried = await tp.retry_failed_positions()

    assert retried == 1
    assert tp._failed_positions == []

    async with db.session() as session:
        result = await session.execute(
            select(Position).where(Position.symbol == "COIN")
        )
        positions = result.scalars().all()

    assert len(positions) == 1
    assert positions[0].status == "open"
    assert positions[0].quantity == 25


# ---------------------------------------------------------------------------
# 10. has_failed_records reflects both buffers
# ---------------------------------------------------------------------------


async def test_has_failed_records_both_buffers(event_bus: EventBus, db: Database):
    """has_failed_records is True when either buffer is non-empty."""
    tp = TradePersistence(event_bus=event_bus, db=db)

    assert tp.has_failed_records is False

    tp._failed_trades.append({"symbol": "X"})
    assert tp.has_failed_records is True

    tp._failed_trades.clear()
    tp._failed_positions.append({"symbol": "Y"})
    assert tp.has_failed_records is True

    tp._failed_positions.clear()
    assert tp.has_failed_records is False


# ---------------------------------------------------------------------------
# 11. Sell trade records exit_price, not entry_price
# ---------------------------------------------------------------------------


async def test_sell_trade_records_exit_price(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """SELL fill records exit_price and exit_time, status='closed'.

    Requires an existing open Position so the SELL can attach to it.
    A SELL with no matching trade and no matching position is dropped
    (orphan-replay protection).
    """
    async with db.session() as session:
        pos = Position(
            symbol="AAPL", instrument_type="STOCK",
            quantity=50, entry_price=200.0, current_price=210.0,
            status="open",
        )
        session.add(pos)
        await session.commit()

    await event_bus.publish(OrderPlacedEvent(
        symbol="AAPL", action="SELL", instrument="STOCK",
        quantity=50, order_type="MARKET", order_id="ord-sell",
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="AAPL", action="SELL", order_id="ord-sell",
        filled_quantity=50, filled_price=210.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "AAPL")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    trade = trades[0]
    assert trade.action == "BUY→SELL"
    assert trade.entry_price == pytest.approx(200.0)
    assert trade.exit_price == pytest.approx(210.0)
    assert trade.status == "closed"
    assert trade.pnl_dollars == pytest.approx((210.0 - 200.0) * 50)


async def test_orphan_sell_is_dropped(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """A SELL fill with no matching open trade or position is dropped.

    Protects the DB from accumulating phantom records when
    ``check_bracket_fills()`` replays already-processed Alpaca SELL orders
    after a process restart.
    """
    await event_bus.publish(OrderPlacedEvent(
        symbol="ZZZZ", action="SELL", instrument="STOCK",
        quantity=10, order_type="MARKET", order_id="ord-orphan",
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="ZZZZ", action="SELL", order_id="ord-orphan",
        filled_quantity=10, filled_price=99.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "ZZZZ")
        )
        trades = result.scalars().all()

    assert len(trades) == 0


# ---------------------------------------------------------------------------
# 12. Reconcile: matched positions correctly identified
# ---------------------------------------------------------------------------


async def test_reconcile_matched_positions(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """Positions present in both broker and DB appear in 'matched'."""
    async with db.session() as session:
        pos = Position(
            symbol="SPY", instrument_type="STOCK",
            quantity=10, entry_price=480.0, current_price=480.0,
            status="open",
        )
        session.add(pos)
        await session.commit()

    broker_positions = [_FakePosition("SPY")]
    result = await persistence.reconcile_positions(broker_positions)

    assert "SPY" in result["matched"]
    assert result["broker_only"] == []
    assert result["db_only"] == []


# ---------------------------------------------------------------------------
# 13. Position stores SL/TP from PositionUpdateEvent
# ---------------------------------------------------------------------------


async def test_position_stores_sl_tp(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """PositionUpdateEvent with SL/TP populates stop_loss and take_profit on Position."""
    await event_bus.publish(PositionUpdateEvent(
        symbol="NVDA", action="opened", quantity=50, avg_cost=800.0,
        stop_loss=750.0, take_profit=900.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Position).where(Position.symbol == "NVDA")
        )
        positions = result.scalars().all()

    assert len(positions) == 1
    pos = positions[0]
    assert pos.stop_loss == pytest.approx(750.0)
    assert pos.take_profit == pytest.approx(900.0)
    assert pos.unrealized_pnl == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 14. Trade stores SL/TP from OrderPlacedEvent
# ---------------------------------------------------------------------------


async def test_trade_stores_sl_tp(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """SL/TP from OrderPlacedEvent are carried through to Trade on fill."""
    await event_bus.publish(OrderPlacedEvent(
        symbol="META", action="BUY", instrument="STOCK",
        quantity=30, order_type="MARKET", order_id="ord-sltp",
        stop_loss=450.0, take_profit=550.0,
    ))
    await event_bus.publish(OrderFilledEvent(
        symbol="META", action="BUY", order_id="ord-sltp",
        filled_quantity=30, filled_price=500.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Trade).where(Trade.symbol == "META")
        )
        trades = result.scalars().all()

    assert len(trades) == 1
    trade = trades[0]
    assert trade.stop_loss == pytest.approx(450.0)
    assert trade.take_profit == pytest.approx(550.0)


# ---------------------------------------------------------------------------
# 15. Position without SL/TP stores None
# ---------------------------------------------------------------------------


async def test_position_without_sl_tp(
    persistence: TradePersistence, event_bus: EventBus, db: Database
):
    """PositionUpdateEvent without SL/TP (defaults 0.0) stores None in DB."""
    await event_bus.publish(PositionUpdateEvent(
        symbol="AMZN", action="opened", quantity=10, avg_cost=180.0,
    ))

    async with db.session() as session:
        result = await session.execute(
            select(Position).where(Position.symbol == "AMZN")
        )
        positions = result.scalars().all()

    assert len(positions) == 1
    pos = positions[0]
    assert pos.stop_loss is None
    assert pos.take_profit is None
