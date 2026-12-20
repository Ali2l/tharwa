"""Tests for FastAPI dashboard app and API routes."""
import pytest
from httpx import AsyncClient, ASGITransport

from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.dashboard.app import create_app


@pytest.fixture
def event_bus():
    return EventBus()


@pytest.fixture
def mock_db(tmp_path):
    """Create a real database for testing."""
    from mrmrktkt.storage.database import Database

    db = Database(tmp_path / "test.db")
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


async def test_create_app_returns_fastapi_instance(event_bus, mock_db):
    """App factory creates a FastAPI instance."""
    await mock_db.initialize()
    application = create_app(event_bus=event_bus, db=mock_db)
    from fastapi import FastAPI

    assert isinstance(application, FastAPI)
    await mock_db.close()


async def test_home_page_returns_200(client):
    """Home page renders successfully."""
    response = await client.get("/")
    assert response.status_code == 200
    assert "<title>Tharwa</title>" in response.text


async def test_positions_page_returns_200(client):
    """Positions page renders successfully."""
    response = await client.get("/positions")
    assert response.status_code == 200


async def test_history_page_returns_200(client):
    """History page renders successfully."""
    response = await client.get("/history")
    assert response.status_code == 200


async def test_halal_page_returns_200(client):
    """Halal compliance page renders successfully."""
    response = await client.get("/halal")
    assert response.status_code == 200


async def test_config_page_returns_200(client):
    """Config page renders successfully."""
    response = await client.get("/config")
    assert response.status_code == 200


async def test_api_positions_returns_json(client):
    """API positions endpoint returns JSON list."""
    response = await client.get("/api/positions")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)


async def test_api_trades_returns_json(client):
    """API trades endpoint returns JSON list."""
    response = await client.get("/api/trades")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)


async def test_api_signals_returns_json(client):
    """API signals endpoint returns JSON list."""
    response = await client.get("/api/signals")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)


async def test_api_performance_returns_json(client):
    """API performance endpoint returns JSON object."""
    response = await client.get("/api/performance")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, dict)
