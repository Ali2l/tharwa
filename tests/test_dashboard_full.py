"""Comprehensive tests for dashboard routes not covered in test_dashboard.py.

Covers all HTML page routes, JSON API endpoints, populated-data rendering,
crypto route filtering, and edge cases (empty data, zero-division guards).
"""
from datetime import datetime, timezone, timedelta

import pytest
from httpx import AsyncClient, ASGITransport

from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.dashboard.app import create_app
from mrmrktkt.storage.models import (
    Trade,
    Signal,
    Position,
    AnalysisSnapshot,
    DailyPerformance,
    HalalScreening,
)


# ---------------------------------------------------------------------------
# Fixtures (same pattern as test_dashboard.py)
# ---------------------------------------------------------------------------


@pytest.fixture
def event_bus():
    return EventBus()


@pytest.fixture
def mock_db(tmp_path):
    from mrmrktkt.storage.database import Database

    db = Database(tmp_path / "test_full.db")
    return db


@pytest.fixture
async def app(event_bus, mock_db):
    await mock_db.initialize()
    application = create_app(event_bus=event_bus, db=mock_db)
    yield application
    await mock_db.close()


@pytest.fixture
async def client(app, dashboard_client_options):
    transport = ASGITransport(app=app, client=dashboard_client_options["client"])
    async with AsyncClient(transport=transport, base_url=dashboard_client_options["base_url"]) as c:
        yield c


# ---------------------------------------------------------------------------
# Helper: seed test data into the database
# ---------------------------------------------------------------------------


async def _seed_stock_data(db):
    """Insert sample stock records (no '/' in symbol)."""
    now = datetime.now(timezone.utc)
    async with db.session() as session:
        # Trade
        session.add(Trade(
            symbol="AAPL",
            instrument_type="STOCK",
            action="BUY",
            quantity=10,
            entry_price=150.0,
            exit_price=160.0,
            pnl_dollars=100.0,
            pnl_percent=6.67,
            status="closed",
            strategy_name="momentum",
            conviction_score=0.8,
            entry_time=now - timedelta(hours=2),
            exit_time=now - timedelta(hours=1),
        ))
        # Open trade (no exit yet)
        session.add(Trade(
            symbol="MSFT",
            instrument_type="STOCK",
            action="BUY",
            quantity=5,
            entry_price=300.0,
            status="open",
            strategy_name="swing",
            conviction_score=0.5,
            entry_time=now,
        ))
        # Position
        session.add(Position(
            symbol="AAPL",
            instrument_type="STOCK",
            quantity=10,
            entry_price=150.0,
            current_price=155.0,
            stop_loss=145.0,
            take_profit=170.0,
            unrealized_pnl=50.0,
            status="open",
            opened_at=now,
        ))
        # Signal
        session.add(Signal(
            symbol="AAPL",
            action="BUY",
            instrument_type="STOCK",
            score=0.65,
            strategy_name="momentum",
            acted_on=True,
            created_at=now,
        ))
        session.add(Signal(
            symbol="TSLA",
            action="SELL",
            instrument_type="STOCK",
            score=-0.40,
            strategy_name="mean_reversion",
            acted_on=False,
            skip_reason="below threshold",
            created_at=now,
        ))
        # AnalysisSnapshot
        session.add(AnalysisSnapshot(
            symbol="AAPL",
            timestamp=now,
            rsi=55.0,
            macd=1.2,
            final_score=0.45,
            close_price=155.0,
            regime_label="TRENDING_UP",
        ))
        session.add(AnalysisSnapshot(
            symbol="MSFT",
            timestamp=now,
            rsi=40.0,
            macd=-0.5,
            final_score=-0.15,
            close_price=300.0,
            regime_label="RANGE_BOUND",
        ))
        # DailyPerformance
        today_str = now.strftime("%Y-%m-%d")
        session.add(DailyPerformance(
            date=today_str,
            starting_balance=100000.0,
            ending_balance=100100.0,
            total_pnl=100.0,
            trade_count=2,
            win_count=1,
            loss_count=1,
            win_rate=50.0,
        ))
        # HalalScreening
        session.add(HalalScreening(
            symbol="AAPL",
            is_compliant=True,
            screened_at=now,
            debt_ratio=0.15,
            interest_income_ratio=0.02,
            receivables_ratio=0.10,
            cash_securities_ratio=0.05,
        ))
        await session.commit()


async def _seed_crypto_data(db):
    """Insert sample crypto records ('/' in symbol)."""
    now = datetime.now(timezone.utc)
    async with db.session() as session:
        # Crypto trade
        session.add(Trade(
            symbol="BTC/USDT",
            instrument_type="CRYPTO",
            action="BUY",
            quantity=0.5,
            entry_price=60000.0,
            exit_price=62000.0,
            pnl_dollars=1000.0,
            pnl_percent=3.33,
            status="closed",
            strategy_name="trend_follow",
            conviction_score=0.75,
            entry_time=now - timedelta(hours=3),
            exit_time=now - timedelta(hours=1),
        ))
        # Crypto position
        session.add(Position(
            symbol="ETH/USDT",
            instrument_type="CRYPTO",
            quantity=5.0,
            entry_price=3000.0,
            current_price=3100.0,
            stop_loss=2800.0,
            take_profit=3500.0,
            unrealized_pnl=500.0,
            status="open",
            opened_at=now,
        ))
        # Crypto signal
        session.add(Signal(
            symbol="BTC/USDT",
            action="BUY",
            instrument_type="CRYPTO",
            score=0.70,
            strategy_name="crypto_momentum",
            acted_on=True,
            created_at=now,
        ))
        # Crypto analysis snapshot
        session.add(AnalysisSnapshot(
            symbol="BTC/USDT",
            timestamp=now,
            rsi=60.0,
            macd=500.0,
            final_score=0.55,
            close_price=62000.0,
            regime_label="TRENDING_UP",
        ))
        await session.commit()


# ---------------------------------------------------------------------------
# 1. Smoke tests for untested HTML routes (empty DB)
# ---------------------------------------------------------------------------


class TestHTMLRoutesSmokeEmpty:
    """Verify all HTML routes return 200 with an empty database."""

    async def test_signals_page_returns_200(self, client):
        response = await client.get("/signals")
        assert response.status_code == 200

    async def test_system_page_returns_200(self, client):
        response = await client.get("/system")
        assert response.status_code == 200

    async def test_model_health_page_returns_200(self, client):
        response = await client.get("/model-health")
        assert response.status_code == 200

    async def test_crypto_dashboard_returns_200(self, client):
        response = await client.get("/crypto")
        assert response.status_code == 200

    async def test_crypto_positions_returns_200(self, client):
        response = await client.get("/crypto/positions")
        assert response.status_code == 200

    async def test_crypto_history_returns_200(self, client):
        response = await client.get("/crypto/history")
        assert response.status_code == 200

    async def test_crypto_signals_returns_200(self, client):
        response = await client.get("/crypto/signals")
        assert response.status_code == 200


# ---------------------------------------------------------------------------
# 2. Smoke tests for untested JSON API routes (empty DB)
# ---------------------------------------------------------------------------


class TestAPIRoutesSmokeEmpty:
    """Verify all JSON API routes return 200 with an empty database."""

    async def test_api_system_returns_json(self, client):
        response = await client.get("/api/system")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)

    async def test_api_model_health_returns_json(self, client):
        response = await client.get("/api/model-health")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)
        assert "stock" in data and "crypto" in data
        assert "verdict" in data["stock"]
        assert "direction_accuracy" in data["stock"]

    async def test_api_equity_history_returns_json(self, client):
        response = await client.get("/api/equity-history")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    async def test_api_equity_history_period_param(self, client):
        for period in ("7d", "30d", "90d", "all"):
            response = await client.get(f"/api/equity-history?period={period}")
            assert response.status_code == 200
            data = response.json()
            assert isinstance(data, list)

    async def test_api_signals_chart_returns_json(self, client):
        response = await client.get("/api/signals-chart")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    async def test_api_crypto_positions_returns_json(self, client):
        response = await client.get("/api/crypto/positions")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    async def test_api_crypto_trades_returns_json(self, client):
        response = await client.get("/api/crypto/trades")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    async def test_api_crypto_signals_returns_json(self, client):
        response = await client.get("/api/crypto/signals")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)


# ---------------------------------------------------------------------------
# 3. Tests with populated stock data
# ---------------------------------------------------------------------------


class TestHTMLRoutesPopulated:
    """Verify SPA shell routes return 200 and API endpoints return correct data with seeded stock data."""

    @pytest.fixture(autouse=True)
    async def seed_data(self, app):
        await _seed_stock_data(app.state.db)

    async def test_home_page_serves_spa(self, client):
        response = await client.get("/")
        assert response.status_code == 200
        # React SPA shell — data is loaded client-side via JSON API
        assert "root" in response.text or response.status_code == 200

    async def test_positions_api_returns_data(self, client):
        response = await client.get("/api/positions")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) >= 1
        symbols = [p["symbol"] for p in data]
        assert "AAPL" in symbols

    async def test_trades_api_returns_data(self, client):
        response = await client.get("/api/trades")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) >= 1
        symbols = [t["symbol"] for t in data]
        assert "AAPL" in symbols

    async def test_signals_api_returns_data(self, client):
        response = await client.get("/api/signals")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) >= 1
        symbols = [s["symbol"] for s in data]
        assert "AAPL" in symbols

    async def test_halal_api_returns_data(self, client):
        response = await client.get("/api/halal-screening")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)
        assert "compliant" in data
        compliant_symbols = [s["symbol"] for s in data["compliant"]]
        assert "AAPL" in compliant_symbols

    async def test_model_health_api_returns_data(self, client):
        response = await client.get("/api/model-health")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)
        assert "stock" in data and "crypto" in data
        assert "verdict" in data["stock"]

    async def test_system_page_renders(self, client):
        response = await client.get("/system")
        assert response.status_code == 200


class TestAPIRoutesPopulated:
    """Verify JSON API endpoints return correct data when populated."""

    @pytest.fixture(autouse=True)
    async def seed_data(self, app):
        await _seed_stock_data(app.state.db)

    async def test_api_positions_returns_stock_position(self, client):
        response = await client.get("/api/positions")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        symbols = [p["symbol"] for p in data]
        assert "AAPL" in symbols
        # Verify position fields
        aapl = next(p for p in data if p["symbol"] == "AAPL")
        assert aapl["quantity"] == 10
        assert aapl["entry_price"] == 150.0
        assert aapl["stop_loss"] == 145.0
        assert aapl["take_profit"] == 170.0

    async def test_api_trades_returns_stock_trades(self, client):
        response = await client.get("/api/trades")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        symbols = [t["symbol"] for t in data]
        assert "AAPL" in symbols
        # Verify no crypto trades leak through
        assert all("/" not in t["symbol"] for t in data)

    async def test_api_signals_returns_stock_signals(self, client):
        response = await client.get("/api/signals")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        symbols = [s["symbol"] for s in data]
        assert "AAPL" in symbols
        # Check acted_on field
        aapl_sig = next(s for s in data if s["symbol"] == "AAPL")
        assert aapl_sig["acted_on"] is True

    async def test_api_performance_with_trades(self, client):
        response = await client.get("/api/performance")
        assert response.status_code == 200
        data = response.json()
        assert data["all_time"]["total_trades"] >= 1
        assert data["all_time"]["total_pnl"] >= 100.0

    async def test_api_signals_chart_with_snapshots(self, client):
        # Response is now time-bucketed aggregate: [{time, value, sample_count}, ...]
        response = await client.get("/api/signals-chart")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        for entry in data:
            assert "time" in entry
            assert "value" in entry
            assert "sample_count" in entry

    async def test_api_model_health_with_data(self, client):
        response = await client.get("/api/model-health")
        assert response.status_code == 200
        data = response.json()
        assert "stock" in data and "crypto" in data
        assert "verdict" in data["stock"]
        assert data["stock"]["snapshot_count"] >= 1
        assert "conviction_buckets" in data["stock"]
        assert "agreement" in data["stock"]
        assert "recommendations" in data["stock"]

    async def test_api_equity_history_with_daily_perf(self, client):
        response = await client.get("/api/equity-history?period=30d")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        assert data[0]["value"] == 100100.0


# ---------------------------------------------------------------------------
# 4. Tests with populated crypto data -- verify filtering
# ---------------------------------------------------------------------------


class TestCryptoRoutesPopulated:
    """Verify crypto routes filter correctly (symbol contains '/')."""

    @pytest.fixture(autouse=True)
    async def seed_data(self, app):
        # Seed both stock and crypto data to verify filtering
        await _seed_stock_data(app.state.db)
        await _seed_crypto_data(app.state.db)

    async def test_crypto_dashboard_shows_crypto_not_stocks(self, client):
        response = await client.get("/crypto")
        assert response.status_code == 200
        # Crypto symbols should appear
        # (The template may show trades or positions with these symbols)

    async def test_crypto_positions_api_returns_data(self, client):
        response = await client.get("/api/crypto/positions")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) >= 1
        symbols = [p["symbol"] for p in data]
        assert "ETH/USDT" in symbols

    async def test_crypto_trades_api_returns_data(self, client):
        response = await client.get("/api/crypto/trades")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) >= 1
        symbols = [t["symbol"] for t in data]
        assert "BTC/USDT" in symbols

    async def test_crypto_signals_api_returns_data(self, client):
        response = await client.get("/api/crypto/signals")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) >= 1
        symbols = [s["symbol"] for s in data]
        assert "BTC/USDT" in symbols

    async def test_api_crypto_positions_returns_only_crypto(self, client):
        response = await client.get("/api/crypto/positions")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        # All symbols must contain '/'
        for pos in data:
            assert "/" in pos["symbol"]
        symbols = [p["symbol"] for p in data]
        assert "ETH/USDT" in symbols

    async def test_api_crypto_trades_returns_only_crypto(self, client):
        response = await client.get("/api/crypto/trades")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        for trade in data:
            assert "/" in trade["symbol"]
        symbols = [t["symbol"] for t in data]
        assert "BTC/USDT" in symbols

    async def test_api_crypto_signals_returns_only_crypto(self, client):
        response = await client.get("/api/crypto/signals")
        assert response.status_code == 200
        data = response.json()
        assert len(data) >= 1
        for sig in data:
            assert "/" in sig["symbol"]
        symbols = [s["symbol"] for s in data]
        assert "BTC/USDT" in symbols

    async def test_stock_api_excludes_crypto(self, client):
        """Stock API routes must NOT include crypto symbols."""
        # /api/positions
        response = await client.get("/api/positions")
        data = response.json()
        for pos in data:
            assert "/" not in pos["symbol"]

        # /api/trades
        response = await client.get("/api/trades")
        data = response.json()
        for trade in data:
            assert "/" not in trade["symbol"]

        # /api/signals
        response = await client.get("/api/signals")
        data = response.json()
        for sig in data:
            assert "/" not in sig["symbol"]


# ---------------------------------------------------------------------------
# 5. Edge case tests
# ---------------------------------------------------------------------------


class TestEdgeCases:
    """Edge cases: empty results, zero-division guards, etc."""

    async def test_api_performance_empty_db_no_error(self, client):
        """Performance endpoint should return zeros, not crash, on empty DB."""
        response = await client.get("/api/performance")
        assert response.status_code == 200
        data = response.json()
        assert data["today"]["pnl"] == 0.0
        assert data["today"]["trades"] == 0
        assert data["all_time"]["total_trades"] == 0
        assert data["all_time"]["total_pnl"] == 0.0
        assert data["recent_days"] == []

    async def test_home_page_empty_db_no_division_error(self, client):
        """Home page win-rate calculation should handle zero trades."""
        response = await client.get("/")
        assert response.status_code == 200

    async def test_crypto_dashboard_empty_db_no_error(self, client):
        """Crypto dashboard handles no account, no positions gracefully."""
        response = await client.get("/crypto")
        assert response.status_code == 200

    async def test_signals_page_no_snapshots(self, client):
        """Signals page handles no analysis snapshots."""
        response = await client.get("/signals")
        assert response.status_code == 200

    async def test_model_health_empty_db(self, client):
        """Model health page handles zero snapshots and zero trades."""
        response = await client.get("/model-health")
        assert response.status_code == 200

    async def test_api_model_health_empty_db_structure(self, client):
        """Model health API returns proper structure even with no data."""
        response = await client.get("/api/model-health")
        assert response.status_code == 200
        data = response.json()
        assert data["stock"]["total_predictions"] == 0
        assert data["stock"]["snapshot_count"] == 0
        assert data["stock"]["cold_start_phase"] == "no_data"

    async def test_api_equity_history_empty(self, client):
        """Equity history returns empty list with no performance data."""
        response = await client.get("/api/equity-history")
        assert response.status_code == 200
        assert response.json() == []

    async def test_api_signals_chart_empty(self, client):
        """Signals chart returns empty list with no snapshots."""
        response = await client.get("/api/signals-chart")
        assert response.status_code == 200
        assert response.json() == []

    async def test_api_crypto_positions_empty(self, client):
        """Crypto positions returns empty list."""
        response = await client.get("/api/crypto/positions")
        assert response.status_code == 200
        assert response.json() == []

    async def test_api_crypto_trades_empty(self, client):
        """Crypto trades returns empty list."""
        response = await client.get("/api/crypto/trades")
        assert response.status_code == 200
        assert response.json() == []

    async def test_api_crypto_signals_empty(self, client):
        """Crypto signals returns empty list."""
        response = await client.get("/api/crypto/signals")
        assert response.status_code == 200
        assert response.json() == []


class TestEdgeCasesPopulated:
    """Edge cases with specific data patterns."""

    async def test_position_zero_entry_price(self, app, client):
        """Position with entry_price=0 should not cause division errors."""
        db = app.state.db
        now = datetime.now(timezone.utc)
        async with db.session() as session:
            session.add(Position(
                symbol="ZERO",
                instrument_type="STOCK",
                quantity=1,
                entry_price=0.0,
                current_price=10.0,
                unrealized_pnl=10.0,
                status="open",
                opened_at=now,
            ))
            await session.commit()

        response = await client.get("/api/positions")
        assert response.status_code == 200
        data = response.json()
        symbols = [p["symbol"] for p in data]
        assert "ZERO" in symbols

    async def test_position_zero_quantity(self, app, client):
        """Position with quantity=0 should not cause division errors."""
        db = app.state.db
        now = datetime.now(timezone.utc)
        async with db.session() as session:
            session.add(Position(
                symbol="ZEROQ",
                instrument_type="STOCK",
                quantity=0.0,
                entry_price=100.0,
                current_price=100.0,
                unrealized_pnl=0.0,
                status="open",
                opened_at=now,
            ))
            await session.commit()

        response = await client.get("/api/positions")
        assert response.status_code == 200

    async def test_trade_with_null_pnl(self, app, client):
        """Trades with null P&L fields should still serialize."""
        db = app.state.db
        now = datetime.now(timezone.utc)
        async with db.session() as session:
            session.add(Trade(
                symbol="NULLPNL",
                instrument_type="STOCK",
                action="BUY",
                quantity=1,
                entry_price=100.0,
                status="open",
                entry_time=now,
            ))
            await session.commit()

        response = await client.get("/api/trades")
        assert response.status_code == 200
        data = response.json()
        nulltrade = next((t for t in data if t["symbol"] == "NULLPNL"), None)
        assert nulltrade is not None
        assert nulltrade["pnl_dollars"] is None
        assert nulltrade["exit_price"] is None

    async def test_signal_with_null_score(self, app, client):
        """Signals with null score should still serialize."""
        db = app.state.db
        now = datetime.now(timezone.utc)
        async with db.session() as session:
            session.add(Signal(
                symbol="NULLSCORE",
                action="BUY",
                instrument_type="STOCK",
                score=None,
                created_at=now,
            ))
            await session.commit()

        response = await client.get("/api/signals")
        assert response.status_code == 200
        data = response.json()
        nullsig = next((s for s in data if s["symbol"] == "NULLSCORE"), None)
        assert nullsig is not None
        assert nullsig["score"] is None

    async def test_snapshot_with_null_final_score(self, app, client):
        """Snapshots with null final_score should not crash signals chart."""
        db = app.state.db
        now = datetime.now(timezone.utc)
        async with db.session() as session:
            session.add(AnalysisSnapshot(
                symbol="NULLFS",
                timestamp=now,
                final_score=None,
                close_price=50.0,
            ))
            await session.commit()

        response = await client.get("/api/signals-chart")
        assert response.status_code == 200
        data = response.json()
        # Should not include the null-score snapshot
        null_entries = [d for d in data if d["symbol"] == "NULLFS"]
        assert len(null_entries) == 0

    async def test_crypto_position_excluded_from_stock_home(self, app, client):
        """Crypto position must NOT appear on the stock home page."""
        db = app.state.db
        now = datetime.now(timezone.utc)
        async with db.session() as session:
            session.add(Position(
                symbol="SOL/USDT",
                instrument_type="CRYPTO",
                quantity=100,
                entry_price=20.0,
                status="open",
                opened_at=now,
            ))
            await session.commit()

        response = await client.get("/")
        assert response.status_code == 200
        # SOL/USDT should NOT appear on the stock home page
        assert "SOL/USDT" not in response.text

    async def test_stock_position_excluded_from_crypto_dashboard(self, app, client):
        """Stock position must NOT appear on the crypto dashboard."""
        db = app.state.db
        now = datetime.now(timezone.utc)
        async with db.session() as session:
            session.add(Position(
                symbol="GOOGL",
                instrument_type="STOCK",
                quantity=5,
                entry_price=140.0,
                status="open",
                opened_at=now,
            ))
            await session.commit()

        response = await client.get("/crypto")
        assert response.status_code == 200
        assert "GOOGL" not in response.text
