# tests/test_health.py
"""Tests for health monitoring system."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.core.health import (
    HealthCheck,
    HealthMonitor,
    HealthStatus,
    HealthAlertEvent,
)


@pytest.fixture
def event_bus():
    return EventBus()


@pytest.fixture
def monitor(event_bus):
    return HealthMonitor(event_bus=event_bus)


class TestHealthCheck:
    def test_healthy_check(self):
        check = HealthCheck(
            name="test",
            status=HealthStatus.HEALTHY,
            message="All good",
        )
        assert check.status == HealthStatus.HEALTHY
        assert check.is_healthy

    def test_unhealthy_check(self):
        check = HealthCheck(
            name="test",
            status=HealthStatus.UNHEALTHY,
            message="Something wrong",
        )
        assert not check.is_healthy

    def test_degraded_check(self):
        check = HealthCheck(
            name="test",
            status=HealthStatus.DEGRADED,
            message="Partially working",
        )
        assert not check.is_healthy


class TestHealthMonitor:
    async def test_check_disk_space(self, monitor):
        """Disk space check returns a HealthCheck."""
        result = await monitor.check_disk_space()
        assert isinstance(result, HealthCheck)
        assert result.name == "disk_space"
        # Should be healthy on a dev machine
        assert result.status in (HealthStatus.HEALTHY, HealthStatus.DEGRADED)

    async def test_check_memory(self, monitor):
        """Memory check returns a HealthCheck."""
        result = await monitor.check_memory()
        assert isinstance(result, HealthCheck)
        assert result.name == "memory"

    @patch("mrmrktkt.core.health.shutil.disk_usage")
    async def test_disk_space_low(self, mock_disk, monitor):
        """Low disk space triggers DEGRADED status."""
        # Simulate 3GB free (below 5GB threshold)
        mock_disk.return_value = MagicMock(
            total=100 * 1024**3,
            used=97 * 1024**3,
            free=3 * 1024**3,
        )
        result = await monitor.check_disk_space()
        assert result.status == HealthStatus.DEGRADED

    @patch("mrmrktkt.core.health.shutil.disk_usage")
    async def test_disk_space_healthy(self, mock_disk, monitor):
        """Sufficient disk space is HEALTHY."""
        mock_disk.return_value = MagicMock(
            total=100 * 1024**3,
            used=50 * 1024**3,
            free=50 * 1024**3,
        )
        result = await monitor.check_disk_space()
        assert result.status == HealthStatus.HEALTHY

    async def test_check_internet(self, monitor):
        """Internet check returns a HealthCheck."""
        result = await monitor.check_internet()
        assert isinstance(result, HealthCheck)
        assert result.name == "internet"

    async def test_run_checks(self, monitor):
        """run_checks executes all checks and returns results."""
        results = await monitor.run_checks()
        assert isinstance(results, list)
        assert len(results) >= 2  # at least disk and memory
        assert all(isinstance(r, HealthCheck) for r in results)

    async def test_alerts_published_for_failures(self, event_bus):
        """Unhealthy checks publish HealthAlertEvent."""
        alerts: list[HealthAlertEvent] = []

        async def capture_alert(event: HealthAlertEvent):
            alerts.append(event)

        event_bus.subscribe(HealthAlertEvent, capture_alert)

        monitor = HealthMonitor(event_bus=event_bus)
        # Inject a check that always fails
        monitor._custom_checks.append(
            lambda: HealthCheck(
                name="fake_check",
                status=HealthStatus.UNHEALTHY,
                message="Always fails",
            )
        )
        await monitor.run_checks()

        assert len(alerts) >= 1
        assert any(a.check_name == "fake_check" for a in alerts)

    async def test_check_database(self, event_bus, tmp_path):
        """Database check reports HEALTHY for a working database."""
        from mrmrktkt.storage.database import Database
        db = Database(tmp_path / "test_health.db")
        await db.initialize()

        monitor = HealthMonitor(event_bus=event_bus, db=db)
        result = await monitor.check_database()
        assert result.status == HealthStatus.HEALTHY

        await db.close()

    async def test_check_database_none(self, monitor):
        """Database check reports DEGRADED if no db configured."""
        result = await monitor.check_database()
        assert result.status == HealthStatus.DEGRADED
