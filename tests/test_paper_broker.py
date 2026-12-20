"""Tests for the PaperBroker paper trading engine.

TDD: Tests written first, implementation follows.
Covers: connect/disconnect, market orders, limit orders,
stop orders, bracket orders, position tracking, cancel order,
account balance updates.
"""
import pytest
from datetime import datetime, timezone

from mrmrktkt.data.base import Quote
from mrmrktkt.execution.base import (
    AccountInfo,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
)
from mrmrktkt.execution.paper import PaperBroker
from mrmrktkt.strategy.signals import Action, Instrument


@pytest.fixture
def broker() -> PaperBroker:
    return PaperBroker(
        initial_balance=100_000.0,
        slippage_bps=5,  # 5 basis points = 0.05%
    )


# ------------------------------------------------------------------ #
# Connect / Disconnect
# ------------------------------------------------------------------ #

async def test_connect_disconnect(broker: PaperBroker):
    await broker.connect()
    assert broker.connected
    await broker.disconnect()
    assert not broker.connected


# ------------------------------------------------------------------ #
# Account info
# ------------------------------------------------------------------ #

async def test_get_account(broker: PaperBroker):
    await broker.connect()
    account = await broker.get_account()
    assert account.net_liquidation == 100_000.0
    assert account.buying_power == 100_000.0
    assert account.cash_balance == 100_000.0


# ------------------------------------------------------------------ #
# Market orders
# ------------------------------------------------------------------ #

async def test_market_buy_order(broker: PaperBroker):
    """Market buy fills immediately with slippage."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    order = Order(
        symbol="AAPL",
        action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET,
        quantity=100,
    )
    result = await broker.place_order(order)

    assert result.status == OrderStatus.FILLED
    assert result.filled_quantity == 100
    # Market buy fills at ask + slippage
    assert result.filled_price >= 195.10  # at least ask price


async def test_market_buy_reduces_buying_power(broker: PaperBroker):
    """After market buy, buying power decreases."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    order = Order(
        symbol="AAPL",
        action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET,
        quantity=100,
    )
    await broker.place_order(order)

    account = await broker.get_account()
    assert account.cash_balance < 100_000.0


async def test_market_sell_order(broker: PaperBroker):
    """Market sell fills at bid - slippage."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    # Buy first
    buy = Order(
        symbol="AAPL", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=100,
    )
    await broker.place_order(buy)

    # Then sell
    sell = Order(
        symbol="AAPL", action=Action.SELL,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=100,
    )
    result = await broker.place_order(sell)

    assert result.status == OrderStatus.FILLED
    assert result.filled_quantity == 100
    assert result.filled_price <= 194.90  # at most bid price


# ------------------------------------------------------------------ #
# Limit orders
# ------------------------------------------------------------------ #

async def test_limit_buy_fills_when_price_crosses(broker: PaperBroker):
    """Limit buy at 190 fills when price drops to 190."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    order = Order(
        symbol="AAPL", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.LIMIT, quantity=50,
        limit_price=190.0,
    )
    result = await broker.place_order(order)
    # Limit order should be pending (price hasn't crossed)
    assert result.status == OrderStatus.SUBMITTED

    # Price drops to 190
    broker.update_quote(Quote(
        symbol="AAPL", bid=189.90, ask=190.10,
        last=190.0, volume=1000,
    ))
    filled = broker.check_pending_orders()

    assert len(filled) == 1
    assert filled[0].status == OrderStatus.FILLED
    assert filled[0].filled_price <= 190.0


# ------------------------------------------------------------------ #
# Stop orders
# ------------------------------------------------------------------ #

async def test_stop_loss_triggers(broker: PaperBroker):
    """Stop loss order triggers when price drops below stop."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    # Buy shares
    buy = Order(
        symbol="AAPL", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=100,
    )
    await broker.place_order(buy)

    # Place stop loss
    sl = Order(
        symbol="AAPL", action=Action.SELL,
        instrument=Instrument.STOCK,
        order_type=OrderType.STOP, quantity=100,
        stop_price=191.0,
    )
    sl_result = await broker.place_order(sl)
    assert sl_result.status == OrderStatus.SUBMITTED

    # Price drops below stop
    broker.update_quote(Quote(
        symbol="AAPL", bid=190.50, ask=190.70,
        last=190.60, volume=1000,
    ))
    filled = broker.check_pending_orders()

    assert len(filled) == 1
    assert filled[0].status == OrderStatus.FILLED


# ------------------------------------------------------------------ #
# Cancel order
# ------------------------------------------------------------------ #

async def test_cancel_order(broker: PaperBroker):
    """Cancel a pending limit order."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    order = Order(
        symbol="AAPL", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.LIMIT, quantity=50,
        limit_price=185.0,
    )
    result = await broker.place_order(order)
    order_id = result.order_id

    await broker.cancel_order(order_id)
    # Verify order is cancelled
    assert broker.get_order_status(order_id) == OrderStatus.CANCELLED


# ------------------------------------------------------------------ #
# Position tracking
# ------------------------------------------------------------------ #

async def test_positions_tracking(broker: PaperBroker):
    """After buy, positions reflect the holding."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    order = Order(
        symbol="AAPL", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=100,
    )
    await broker.place_order(order)

    positions = await broker.get_positions()
    assert len(positions) == 1
    assert positions[0].symbol == "AAPL"
    assert positions[0].quantity == 100


# ------------------------------------------------------------------ #
# Bracket orders
# ------------------------------------------------------------------ #

async def test_bracket_order(broker: PaperBroker):
    """Bracket order creates entry + SL + TP linked orders."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    order = Order(
        symbol="AAPL", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=100,
        stop_loss=191.0,
        take_profit=203.0,
    )
    result = await broker.place_order(order)

    assert result.status == OrderStatus.FILLED
    # Should have created SL and TP child orders
    pending = broker.get_pending_orders()
    sl_orders = [o for o in pending if o.stop_price == 191.0]
    tp_orders = [o for o in pending if o.limit_price == 203.0]
    assert len(sl_orders) == 1
    assert len(tp_orders) == 1


async def test_bracket_oco_cancels_tp_when_sl_fills(broker: PaperBroker):
    """When SL fills in a bracket, TP is auto-cancelled (OCO)."""
    await broker.connect()
    broker.update_quote(Quote(
        symbol="AAPL", bid=194.90, ask=195.10,
        last=195.0, volume=1000,
    ))

    order = Order(
        symbol="AAPL", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=100,
        stop_loss=191.0,
        take_profit=203.0,
    )
    await broker.place_order(order)

    # Price drops below SL
    broker.update_quote(Quote(
        symbol="AAPL", bid=190.50, ask=190.70,
        last=190.60, volume=1000,
    ))
    filled = broker.check_pending_orders()

    assert len(filled) == 1  # SL filled
    # TP should be cancelled
    pending_after = broker.get_pending_orders()
    assert len(pending_after) == 0  # no more pending orders


async def test_market_order_rejected_without_quote(broker: PaperBroker):
    """Market order rejected when no quote is available."""
    await broker.connect()
    order = Order(
        symbol="UNKNOWN", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=10,
    )
    result = await broker.place_order(order)
    assert result.status == OrderStatus.REJECTED


# ------------------------------------------------------------------ #
# Trailing stop tests
# ------------------------------------------------------------------ #

async def test_trailing_stop_moves_up(broker: PaperBroker):
    """After price rises, the trailing stop ratchets upward."""
    await broker.connect()
    # Entry at ~100 (ask=100.1 + 5bps slippage), SL at 96
    broker.update_quote(Quote(symbol="MSFT", bid=99.9, ask=100.1, last=100.0, volume=1000))
    order = Order(
        symbol="MSFT", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=10,
        stop_loss=96.0, take_profit=110.0,
    )
    result = await broker.place_order(order)
    fill_price = result.filled_price  # 100.1 * 1.0005 ≈ 100.15

    # Initial SL should be at 96
    pending = broker.get_pending_orders()
    sl_orders = [o for o in pending if o.stop_price is not None]
    assert len(sl_orders) == 1
    assert sl_orders[0].stop_price == 96.0

    # Compute expected trailing stop after price hits 106
    # trailing_atr = (fill_price - 96) / 2.0
    # new_stop = 106 - trailing_atr * 2.0 = 106 - (fill_price - 96) = 202 - fill_price (rounded)
    high_price = 106.0
    trailing_atr = (fill_price - 96.0) / 2.0
    expected_stop = round(high_price - trailing_atr * 2.0, 2)

    broker.update_quote(Quote(symbol="MSFT", bid=105.9, ask=106.1, last=high_price, volume=1000))
    broker.check_pending_orders_with_symbols()

    pending = broker.get_pending_orders()
    sl_orders = [o for o in pending if o.stop_price is not None]
    assert len(sl_orders) == 1
    assert sl_orders[0].stop_price == expected_stop  # trailed up
    assert sl_orders[0].stop_price > 96.0  # definitively higher than original SL


async def test_trailing_stop_never_moves_down(broker: PaperBroker):
    """Trailing stop must never decrease even when price pulls back (but stays above stop)."""
    await broker.connect()
    # Entry ~100 (ask=100.1+slippage), SL=90 — wide stop so trailing ATR ≈ (fill-90)/2 ≈ 5
    broker.update_quote(Quote(symbol="MSFT", bid=99.9, ask=100.1, last=100.0, volume=1000))
    order = Order(
        symbol="MSFT", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=10,
        stop_loss=90.0, take_profit=130.0,
    )
    result = await broker.place_order(order)
    fill_price = result.filled_price  # ~100.15

    # trailing_atr = (fill_price - 90) / 2 ≈ 5.075
    # Price rises to 120 → new_stop = 120 - 5.075*2 ≈ 109.85
    broker.update_quote(Quote(symbol="MSFT", bid=119.9, ask=120.1, last=120.0, volume=1000))
    broker.check_pending_orders_with_symbols()

    pending = broker.get_pending_orders()
    sl = next(o for o in pending if o.stop_price is not None)
    stop_after_high = sl.stop_price
    assert stop_after_high > 90.0  # trailed up from 90

    # Price pulls back to 115 — still well above the ~109.85 stop — stop must NOT change
    broker.update_quote(Quote(symbol="MSFT", bid=114.9, ask=115.1, last=115.0, volume=1000))
    broker.check_pending_orders_with_symbols()

    pending = broker.get_pending_orders()
    sl = next(o for o in pending if o.stop_price is not None)
    assert sl.stop_price == stop_after_high  # unchanged after pullback


async def test_trailing_stop_triggers_at_new_level(broker: PaperBroker):
    """Price rallies (trailing stop moves up), then drops to the new trailed stop level → fills."""
    await broker.connect()
    # Entry ~100 (ask=100.1 + slippage), SL=96
    broker.update_quote(Quote(symbol="TSLA", bid=99.9, ask=100.1, last=100.0, volume=500))
    order = Order(
        symbol="TSLA", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=5,
        stop_loss=96.0, take_profit=130.0,
    )
    result = await broker.place_order(order)
    fill_price = result.filled_price

    # Price rises to 110 → trailing stop trails
    high_price = 110.0
    broker.update_quote(Quote(symbol="TSLA", bid=109.9, ask=110.1, last=high_price, volume=500))
    broker.check_pending_orders_with_symbols()

    pending = broker.get_pending_orders()
    sl = next(o for o in pending if o.stop_price is not None)
    trailed_stop = sl.stop_price
    # Trailed stop must be above original 96 and below 110
    assert trailed_stop > 96.0
    assert trailed_stop < high_price

    # Price drops to 1 below trailed stop → SL triggers
    trigger_price = round(trailed_stop - 1.0, 2)
    trigger_bid = round(trigger_price - 0.05, 2)
    broker.update_quote(Quote(symbol="TSLA", bid=trigger_bid, ask=trigger_price, last=trigger_price, volume=500))
    filled = broker.check_pending_orders_with_symbols()

    assert len(filled) == 1
    symbol, fill_result = filled[0]
    assert symbol == "TSLA"
    assert fill_result.status == OrderStatus.FILLED
    # Fill price near trigger_bid (bid - slippage), well above the original stop of 96
    assert fill_result.filled_price > 96.0


async def test_no_trailing_without_atr(broker: PaperBroker):
    """Positions without ATR info (no stop_loss in order) do not get trailing stops."""
    await broker.connect()
    broker.update_quote(Quote(symbol="GOOG", bid=149.9, ask=150.1, last=150.0, volume=200))
    # Place order WITHOUT stop_loss — no ATR seeded
    order = Order(
        symbol="GOOG", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=2,
    )
    await broker.place_order(order)

    # Manually place a standalone stop order (no trailing)
    stop_order = Order(
        symbol="GOOG", action=Action.SELL,
        instrument=Instrument.STOCK,
        order_type=OrderType.STOP, quantity=2,
        stop_price=145.0,
    )
    await broker.place_order(stop_order)

    # Price rises to 160
    broker.update_quote(Quote(symbol="GOOG", bid=159.9, ask=160.1, last=160.0, volume=200))
    broker.check_pending_orders_with_symbols()

    # Stop should remain at 145 (no trailing ATR set)
    pending = broker.get_pending_orders()
    sl = next(o for o in pending if o.stop_price is not None)
    assert sl.stop_price == 145.0


async def test_highest_price_tracked(broker: PaperBroker):
    """highest_price on the internal position updates correctly as price rises."""
    await broker.connect()
    broker.update_quote(Quote(symbol="NVDA", bid=199.9, ask=200.1, last=200.0, volume=300))
    order = Order(
        symbol="NVDA", action=Action.BUY,
        instrument=Instrument.STOCK,
        order_type=OrderType.MARKET, quantity=3,
        stop_loss=192.0, take_profit=220.0,
    )
    await broker.place_order(order)

    # Check initial highest_price ≈ fill price (~200.1 with slippage)
    pos = broker._positions["NVDA"]
    initial_highest = pos.highest_price
    assert initial_highest > 0

    # Price rises to 210
    broker.update_quote(Quote(symbol="NVDA", bid=209.9, ask=210.1, last=210.0, volume=300))
    broker.check_pending_orders_with_symbols()
    assert broker._positions["NVDA"].highest_price == 210.0

    # Price drops to 205 — highest stays at 210
    broker.update_quote(Quote(symbol="NVDA", bid=204.9, ask=205.1, last=205.0, volume=300))
    broker.check_pending_orders_with_symbols()
    assert broker._positions["NVDA"].highest_price == 210.0

    # Price rises to 215 — highest updates to 215
    broker.update_quote(Quote(symbol="NVDA", bid=214.9, ask=215.1, last=215.0, volume=300))
    broker.check_pending_orders_with_symbols()
    assert broker._positions["NVDA"].highest_price == 215.0
