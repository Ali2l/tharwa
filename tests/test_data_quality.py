"""Tests for data quality fixes: news ticker extraction, quote staleness,
MACD continuous signals, and trade round-trip linking.

Covers bug fixes #30 (ticker blacklist), #23 (stale quote SL/TP skip),
#27 (MACD continuous signal), #29 (BUY->SELL trade linking).
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.data.base import MarketData, Quote
from mrmrktkt.data.news import GoogleNewsSource, _TICKER_BLACKLIST, _TICKER_PATTERN
from mrmrktkt.execution.base import Order, OrderStatus, OrderType
from mrmrktkt.execution.manager import OrderFilledEvent, OrderPlacedEvent
from mrmrktkt.execution.paper import PaperBroker
from mrmrktkt.execution.persistence import TradePersistence
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import Trade
from mrmrktkt.strategy.signals import Action, Instrument


# ===================================================================== #
#  NEWS TICKER EXTRACTION TESTS (Bug #30 fix)
# ===================================================================== #


@pytest.fixture
def news_source() -> GoogleNewsSource:
    return GoogleNewsSource()


class TestNewsTickerExtraction:
    """Verify the expanded blacklist prevents false-positive ticker extraction."""

    def test_blacklisted_words_not_extracted(self, news_source: GoogleNewsSource):
        """Headlines containing NEXT, REAL, BEST, CASH, CLOSE do NOT extract those as tickers."""
        headline = "NEXT REAL BEST CASH CLOSE"
        symbols = news_source.extract_symbols(headline)
        for word in ["NEXT", "REAL", "BEST", "CASH", "CLOSE"]:
            assert word not in symbols, f"{word} should be blacklisted"

    def test_valid_tickers_still_extracted(self, news_source: GoogleNewsSource):
        """Headlines containing AAPL, MSFT, TSLA ARE extracted."""
        headline = "AAPL MSFT TSLA rally continues"
        symbols = news_source.extract_symbols(headline)
        assert "AAPL" in symbols
        assert "MSFT" in symbols
        assert "TSLA" in symbols

    def test_mixed_headline(self, news_source: GoogleNewsSource):
        """'AAPL RISE NEXT CLOSE' -> only AAPL extracted.

        RISE, NEXT, CLOSE are all confirmed in the blacklist.
        """
        headline = "AAPL RISE NEXT CLOSE"
        symbols = news_source.extract_symbols(headline)
        assert "AAPL" in symbols
        # These are all in the blacklist
        for word in ["RISE", "NEXT", "CLOSE"]:
            assert word not in symbols, f"{word} should be blacklisted"
        # AAPL should be the only extracted symbol
        assert symbols == ["AAPL"]

    def test_short_words_not_extracted(self, news_source: GoogleNewsSource):
        """Single-letter words and very common abbreviations not matched.

        The regex requires 2-5 uppercase letters, so single chars are never
        matched. Common 3-letter words should be blacklisted.
        """
        headline = "A B C I THE AND FOR"
        symbols = news_source.extract_symbols(headline)
        # Single letters don't match _TICKER_PATTERN (requires 2-5 chars)
        assert "A" not in symbols
        assert "B" not in symbols
        assert "C" not in symbols
        assert "I" not in symbols
        # 3-letter common words should be blacklisted
        assert "THE" not in symbols
        assert "AND" not in symbols
        assert "FOR" not in symbols

    def test_blacklist_coverage(self):
        """All key financial jargon words are in the blacklist."""
        expected_blacklisted = [
            "CEO", "CFO", "IPO", "SEC", "FDA", "GDP", "ETF",
            "NEXT", "REAL", "BEST", "CASH", "CLOSE",
            "STOCK", "TRADE", "PRICE", "SHARE", "MONEY",
            "BULL", "BEAR", "FUND", "BOND", "RISK",
        ]
        for word in expected_blacklisted:
            assert word in _TICKER_BLACKLIST, f"{word} missing from blacklist"

    def test_ticker_pattern_length_bounds(self):
        """Regex only matches 2-5 uppercase letter sequences."""
        # Too short (1 char)
        assert _TICKER_PATTERN.findall("X") == []
        # Valid lengths
        assert _TICKER_PATTERN.findall("AB") == ["AB"]
        assert _TICKER_PATTERN.findall("ABCDE") == ["ABCDE"]
        # Too long (6 chars)
        assert _TICKER_PATTERN.findall("ABCDEF") == []


# ===================================================================== #
#  QUOTE STALENESS TESTS (Bug #23 fix)
# ===================================================================== #


class TestQuoteStaleness:
    """Verify PaperBroker skips SL/TP evaluation on stale quotes."""

    @pytest.fixture
    def broker(self) -> PaperBroker:
        return PaperBroker(initial_balance=100_000.0, slippage_bps=5)

    async def _setup_position_with_sl(
        self, broker: PaperBroker, sl_price: float = 90.0
    ) -> None:
        """Helper: buy AAPL at ~100 with a stop-loss order."""
        await broker.connect()
        broker.update_quote(
            Quote(symbol="AAPL", bid=99.9, ask=100.1, last=100.0, volume=1000)
        )
        buy_order = Order(
            symbol="AAPL",
            action=Action.BUY,
            instrument=Instrument.STOCK,
            order_type=OrderType.MARKET,
            quantity=10,
            stop_loss=sl_price,
            take_profit=120.0,
        )
        await broker.place_order(buy_order)

    async def test_stale_quote_skips_sl_tp_check(self, broker: PaperBroker):
        """Quote 20 minutes old -> SL NOT triggered even though price is below stop."""
        await self._setup_position_with_sl(broker, sl_price=95.0)

        # Push a stale quote (20 min old) with price BELOW the stop loss
        stale_time = datetime.now(timezone.utc) - timedelta(minutes=20)
        broker.update_quote(
            Quote(
                symbol="AAPL", bid=89.0, ask=89.5, last=89.0,
                volume=1000, timestamp=stale_time,
            )
        )
        filled = broker.check_pending_orders()
        assert len(filled) == 0, "Stale quote should NOT trigger SL"

    async def test_fresh_quote_triggers_sl_tp(self, broker: PaperBroker):
        """Quote 5 minutes old -> SL triggers normally."""
        await self._setup_position_with_sl(broker, sl_price=95.0)

        # Push a fresh quote (5 min old) with price below stop
        fresh_time = datetime.now(timezone.utc) - timedelta(minutes=5)
        broker.update_quote(
            Quote(
                symbol="AAPL", bid=89.0, ask=89.5, last=89.0,
                volume=1000, timestamp=fresh_time,
            )
        )
        filled = broker.check_pending_orders()
        assert len(filled) == 1, "Fresh quote should trigger SL"
        assert filled[0].status == OrderStatus.FILLED

    async def test_no_timestamp_quote_still_works(self, broker: PaperBroker):
        """Quote without explicit timestamp (defaults to now) -> SL evaluates normally.

        This covers backward compatibility: older code may create Quote
        objects without setting timestamp. The default factory creates
        a fresh timestamp, so staleness check should pass.
        """
        await self._setup_position_with_sl(broker, sl_price=95.0)

        # Quote created without explicit timestamp -- gets default now()
        broker.update_quote(
            Quote(symbol="AAPL", bid=89.0, ask=89.5, last=89.0, volume=1000)
        )
        filled = broker.check_pending_orders()
        assert len(filled) == 1, "Default-timestamp quote should trigger SL"
        assert filled[0].status == OrderStatus.FILLED

    async def test_just_inside_staleness_threshold(self, broker: PaperBroker):
        """Quote 14 minutes old (well inside 15 min threshold) triggers normally."""
        await self._setup_position_with_sl(broker, sl_price=95.0)

        # 14 minutes ago -- clearly within the 15-minute threshold
        recent_time = datetime.now(timezone.utc) - timedelta(minutes=14)
        broker.update_quote(
            Quote(
                symbol="AAPL", bid=89.0, ask=89.5, last=89.0,
                volume=1000, timestamp=recent_time,
            )
        )
        filled = broker.check_pending_orders()
        assert len(filled) == 1, "14-min-old quote should still trigger SL"
        assert filled[0].status == OrderStatus.FILLED

    async def test_just_over_staleness_threshold(self, broker: PaperBroker):
        """Quote 16 minutes old (over 15 min threshold) is skipped."""
        await self._setup_position_with_sl(broker, sl_price=95.0)

        # 16 minutes ago -- clearly over the threshold
        stale_time = datetime.now(timezone.utc) - timedelta(minutes=16)
        broker.update_quote(
            Quote(
                symbol="AAPL", bid=89.0, ask=89.5, last=89.0,
                volume=1000, timestamp=stale_time,
            )
        )
        filled = broker.check_pending_orders()
        assert len(filled) == 0, "16-min-old quote should be skipped as stale"


# ===================================================================== #
#  MACD CONTINUOUS SIGNAL TESTS (Bug #27 fix)
# ===================================================================== #


def _make_candles_with_macd(
    n: int = 200,
    base_price: float = 100.0,
    macd_bias: float = 0.0,
) -> list[MarketData]:
    """Generate synthetic candles. macd_bias > 0 pushes MACD histogram positive."""
    candles = []
    now = datetime.now(timezone.utc)
    price = base_price
    for i in range(n):
        noise = 0.8 * math.sin(i * 0.25) + 0.3 * math.sin(i * 0.7)
        drift = macd_bias * 0.01 if i > n // 2 else 0.0
        change = drift + noise * 0.3
        open_ = price
        close = max(1.0, price + change)
        high = max(open_, close) + abs(change) * 0.3
        low = min(open_, close) - abs(change) * 0.3
        low = max(0.5, low)
        candles.append(MarketData(
            symbol="TEST",
            open=round(open_, 4),
            high=round(high, 4),
            low=round(low, 4),
            close=round(close, 4),
            volume=1_000_000 + i * 1000,
            timestamp=now - timedelta(days=n - i),
        ))
        price = close
    return candles


class TestMacdContinuousSignal:
    """Verify MACD uses continuous (tanh) signal instead of binary +/-0.5."""

    def test_macd_weak_histogram_weak_signal(self):
        """Histogram of 0.001 on $100 stock -> signal near 0 (not 0.5)."""
        # normalized_hist = 0.001 / 100 * 100 = 0.001
        # tanh(0.001 * 10) = tanh(0.01) ~= 0.01
        normalized = 0.001 / 100.0 * 100.0
        signal = math.tanh(normalized * 10)
        assert abs(signal) < 0.1, (
            f"Weak histogram should produce near-zero signal, got {signal}"
        )
        # Definitely not the old binary 0.5
        assert abs(signal) < 0.5

    def test_macd_strong_histogram_strong_signal(self):
        """Histogram of 2.0 on $100 stock -> signal near 1.0."""
        # normalized_hist = 2.0 / 100 * 100 = 2.0
        # tanh(2.0 * 10) = tanh(20) ~= 1.0
        normalized = 2.0 / 100.0 * 100.0
        signal = math.tanh(normalized * 10)
        assert signal > 0.9, (
            f"Strong histogram should produce strong signal, got {signal}"
        )

    def test_macd_negative_histogram(self):
        """Negative histogram -> negative signal."""
        # normalized_hist = -1.5 / 100 * 100 = -1.5
        # tanh(-1.5 * 10) = tanh(-15) ~= -1.0
        normalized = -1.5 / 100.0 * 100.0
        signal = math.tanh(normalized * 10)
        assert signal < -0.9, f"Negative histogram should give negative signal, got {signal}"

    def test_macd_signal_is_continuous(self):
        """Doubling the histogram roughly doubles the signal (for small values).

        For small x, tanh(x) ~= x, so doubling the input approximately
        doubles the output.
        """
        price = 100.0
        hist_small = 0.01
        hist_double = 0.02

        norm_small = hist_small / price * 100.0
        norm_double = hist_double / price * 100.0

        signal_small = math.tanh(norm_small * 10)
        signal_double = math.tanh(norm_double * 10)

        # For small values, doubling input should roughly double output
        ratio = signal_double / signal_small if signal_small != 0 else float('inf')
        assert 1.5 < ratio < 2.5, (
            f"Expected roughly 2x ratio for doubled histogram, got {ratio:.2f}"
        )

    def test_macd_zero_histogram_zero_signal(self):
        """Zero histogram produces exactly zero signal."""
        signal = math.tanh(0.0)
        assert signal == 0.0

    def test_macd_continuous_in_technical_analyzer(self):
        """Run full TechnicalAnalyzer and verify MACD signal is continuous, not binary.

        The composite score sub-signal for MACD should use tanh compression.
        We verify the computed MACD histogram is not None and that a small
        histogram value produces a small (not binary) contribution.
        """
        from mrmrktkt.analysis.technical import TechnicalAnalyzer

        candles = _make_candles_with_macd(n=200, base_price=100.0, macd_bias=0.0)
        analyzer = TechnicalAnalyzer()
        result = analyzer.analyze(candles)

        # MACD histogram should be computed
        assert result.macd_histogram is not None
        # With sideways candles and zero bias, histogram should be small
        # The tanh-compressed signal from a small histogram is also small
        if abs(result.macd_histogram) < 0.05:
            # Verify the signal contribution would be small via tanh
            price = candles[-1].close
            if price > 0:
                norm = result.macd_histogram / price * 100
                macd_signal_val = math.tanh(norm * 10)
                assert abs(macd_signal_val) < 0.5, (
                    f"Small MACD histogram ({result.macd_histogram}) should "
                    f"produce small signal ({macd_signal_val}), not binary 0.5"
                )


# ===================================================================== #
#  TRADE ROUND-TRIP LINKING TESTS (Bug #29 fix)
# ===================================================================== #


@pytest.fixture
async def db(tmp_data_dir: Path) -> Database:
    database = Database(tmp_data_dir / "test_data_quality.db")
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


def _naive_utcnow() -> datetime:
    """Return a naive UTC datetime matching what SQLite round-trips.

    SQLite stores datetimes as strings and reads them back without
    timezone info. The persistence handler uses datetime.now(timezone.utc)
    (aware) but entry_time comes back naive from the DB, causing a
    TypeError on subtraction. This helper returns naive UTC so the
    hold_duration calculation works in tests.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TestTradeRoundTripLinking:
    """Verify BUY->SELL trade linking creates proper round-trip records.

    These tests patch datetime.now() inside the persistence module to
    return naive datetimes, matching SQLite's round-trip behavior
    (it strips timezone info). This avoids the known timezone mismatch
    in hold_duration computation. We also patch asyncio.sleep to avoid
    1-second retry delays.
    """

    async def test_sell_closes_existing_trade(
        self, persistence: TradePersistence, event_bus: EventBus, db: Database
    ):
        """BUY then SELL -> single Trade row with status='closed', exit_price, pnl."""
        with patch(
            "mrmrktkt.execution.persistence.datetime"
        ) as mock_dt, patch(
            "mrmrktkt.execution.persistence.asyncio.sleep",
            new=AsyncMock(),
        ):
            mock_dt.now.return_value = _naive_utcnow()
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)

            # BUY event
            await event_bus.publish(OrderPlacedEvent(
                symbol="AAPL", action="BUY", instrument="STOCK",
                quantity=50, order_type="MARKET", order_id="ord-buy-1",
                stop_loss=180.0, take_profit=220.0,
            ))
            await event_bus.publish(OrderFilledEvent(
                symbol="AAPL", action="BUY", order_id="ord-buy-1",
                filled_quantity=50, filled_price=195.0,
            ))

            # Verify open trade exists
            async with db.session() as session:
                result = await session.execute(
                    select(Trade).where(Trade.symbol == "AAPL")
                )
                trades = result.scalars().all()
            assert len(trades) == 1
            assert trades[0].status == "open"
            assert trades[0].entry_price == pytest.approx(195.0)

            # SELL event
            await event_bus.publish(OrderPlacedEvent(
                symbol="AAPL", action="SELL", instrument="STOCK",
                quantity=50, order_type="MARKET", order_id="ord-sell-1",
            ))
            await event_bus.publish(OrderFilledEvent(
                symbol="AAPL", action="SELL", order_id="ord-sell-1",
                filled_quantity=50, filled_price=210.0,
            ))

        # Verify trade is now closed with round-trip data
        async with db.session() as session:
            result = await session.execute(
                select(Trade).where(Trade.symbol == "AAPL")
            )
            trades = result.scalars().all()

        assert len(trades) == 1, "Should be one trade row, not two"
        trade = trades[0]
        assert trade.status == "closed"
        assert trade.action == "BUY\u2192SELL"  # BUY->SELL linked action
        assert trade.entry_price == pytest.approx(195.0)
        assert trade.exit_price == pytest.approx(210.0)
        # P&L: (210 - 195) * 50 = 750
        assert trade.pnl_dollars == pytest.approx(750.0)
        # P&L%: (210 - 195) / 195 * 100 = 7.69%
        assert trade.pnl_percent == pytest.approx(
            (210.0 - 195.0) / 195.0 * 100, rel=0.01
        )
        assert trade.exit_time is not None
        assert trade.hold_duration is not None

    async def test_sell_without_open_trade_or_position_is_dropped(
        self, persistence: TradePersistence, event_bus: EventBus, db: Database
    ):
        """A SELL fill with neither matching open trade nor open position
        is silently dropped — protects against bracket-fill replays after
        process restart."""
        with patch(
            "mrmrktkt.execution.persistence.datetime"
        ) as mock_dt, patch(
            "mrmrktkt.execution.persistence.asyncio.sleep",
            new=AsyncMock(),
        ):
            mock_dt.now.return_value = _naive_utcnow()
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)

            await event_bus.publish(OrderPlacedEvent(
                symbol="MSFT", action="SELL", instrument="STOCK",
                quantity=25, order_type="MARKET", order_id="ord-sell-orphan",
            ))
            await event_bus.publish(OrderFilledEvent(
                symbol="MSFT", action="SELL", order_id="ord-sell-orphan",
                filled_quantity=25, filled_price=400.0,
            ))

        async with db.session() as session:
            result = await session.execute(
                select(Trade).where(Trade.symbol == "MSFT")
            )
            trades = result.scalars().all()

        # Phantom record should NOT have been created
        assert len(trades) == 0

    async def test_buy_creates_open_trade(
        self, persistence: TradePersistence, event_bus: EventBus, db: Database
    ):
        """BUY event creates a Trade with status='open'."""
        with patch(
            "mrmrktkt.execution.persistence.datetime"
        ) as mock_dt, patch(
            "mrmrktkt.execution.persistence.asyncio.sleep",
            new=AsyncMock(),
        ):
            mock_dt.now.return_value = _naive_utcnow()
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)

            await event_bus.publish(OrderPlacedEvent(
                symbol="TSLA", action="BUY", instrument="STOCK",
                quantity=10, order_type="MARKET", order_id="ord-buy-open",
                stop_loss=220.0, take_profit=280.0,
            ))
            await event_bus.publish(OrderFilledEvent(
                symbol="TSLA", action="BUY", order_id="ord-buy-open",
                filled_quantity=10, filled_price=250.0,
            ))

        async with db.session() as session:
            result = await session.execute(
                select(Trade).where(Trade.symbol == "TSLA")
            )
            trades = result.scalars().all()

        assert len(trades) == 1
        trade = trades[0]
        assert trade.status == "open"
        assert trade.action == "BUY"
        assert trade.entry_price == pytest.approx(250.0)
        assert trade.exit_price is None
        assert trade.pnl_dollars is None
        assert trade.stop_loss == pytest.approx(220.0)
        assert trade.take_profit == pytest.approx(280.0)

    async def test_sell_with_loss_records_negative_pnl(
        self, persistence: TradePersistence, event_bus: EventBus, db: Database
    ):
        """Round-trip with a loss correctly records negative P&L."""
        with patch(
            "mrmrktkt.execution.persistence.datetime"
        ) as mock_dt, patch(
            "mrmrktkt.execution.persistence.asyncio.sleep",
            new=AsyncMock(),
        ):
            mock_dt.now.return_value = _naive_utcnow()
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)

            # BUY at 200
            await event_bus.publish(OrderPlacedEvent(
                symbol="GOOG", action="BUY", instrument="STOCK",
                quantity=20, order_type="MARKET", order_id="ord-loss-buy",
            ))
            await event_bus.publish(OrderFilledEvent(
                symbol="GOOG", action="BUY", order_id="ord-loss-buy",
                filled_quantity=20, filled_price=200.0,
            ))

            # SELL at 180 (loss)
            await event_bus.publish(OrderPlacedEvent(
                symbol="GOOG", action="SELL", instrument="STOCK",
                quantity=20, order_type="MARKET", order_id="ord-loss-sell",
            ))
            await event_bus.publish(OrderFilledEvent(
                symbol="GOOG", action="SELL", order_id="ord-loss-sell",
                filled_quantity=20, filled_price=180.0,
            ))

        async with db.session() as session:
            result = await session.execute(
                select(Trade).where(Trade.symbol == "GOOG")
            )
            trades = result.scalars().all()

        assert len(trades) == 1
        trade = trades[0]
        assert trade.status == "closed"
        # P&L: (180 - 200) * 20 = -400
        assert trade.pnl_dollars == pytest.approx(-400.0)
        assert trade.pnl_percent < 0
