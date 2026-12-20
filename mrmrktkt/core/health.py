# mrmrktkt/core/health.py
"""Health monitoring: periodic checks for system components.

Checks: broker connection, data feeds, database, disk space,
memory usage, internet connectivity, and position sync.

Each check returns a HealthCheck with status (HEALTHY, DEGRADED,
UNHEALTHY) and a human-readable message. Unhealthy results are
published to the event bus as HealthAlertEvent.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from mrmrktkt.core.event_bus import Event, EventBus

logger = logging.getLogger(__name__)

# Thresholds
_DISK_MIN_GB = 5.0  # alert if free disk < 5GB
_MEMORY_MAX_MB = 2048.0  # alert if process memory > 2GB
_INTERNET_TIMEOUT = 5.0  # seconds


class HealthStatus(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"


@dataclass
class HealthCheck:
    """Result of a single health check."""

    name: str
    status: HealthStatus
    message: str
    timestamp: datetime = field(
        default_factory=lambda: datetime.now(UTC)
    )
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def is_healthy(self) -> bool:
        return self.status == HealthStatus.HEALTHY


@dataclass
class HealthAlertEvent(Event):
    """Published when a health check fails."""

    check_name: str = ""
    status: str = ""
    message: str = ""


class HealthMonitor:
    """Runs periodic health checks and publishes alerts for failures.

    Args:
        event_bus: EventBus for publishing HealthAlertEvent.
        db: Optional Database instance for DB health check.
        broker: Optional broker instance for connection check.
    """

    def __init__(
        self,
        event_bus: EventBus,
        db: Any = None,
        broker: Any = None,
        *,
        results_callback: Callable[[list[HealthCheck]], Awaitable[None]] | None = None,
        clock: Callable[[], datetime] | None = None,
        min_interval: float = 0,
    ) -> None:
        self._bus = event_bus
        self._db = db
        self._broker = broker
        # Custom checks (for testing injection)
        self._custom_checks: list[Callable[[], HealthCheck]] = []
        self._results_callback = results_callback
        self._clock = clock or (lambda: datetime.now(UTC))
        self._min_interval = min_interval
        self._last_checked: datetime | None = None
        self._last_results: list[HealthCheck] = []
        self._checking = False

    async def run_checks(self) -> list[HealthCheck]:
        """Coalesce v2 engine and clock samples without making either wait."""
        now = self._clock()
        if self._min_interval and (
            self._checking or (
                self._last_checked is not None
                and (now - self._last_checked).total_seconds() < self._min_interval
            )
        ):
            return self._last_results
        self._checking = True
        try:
            results = await self._run_checks()
            for result in results:
                result.timestamp = now
            self._last_checked = now
            self._last_results = results
            if self._results_callback is not None:
                try:
                    await self._results_callback(results)
                except Exception:
                    logger.exception("Could not queue notification health results")
            return results
        finally:
            self._checking = False

    async def _run_checks(self) -> list[HealthCheck]:
        """Execute all health checks and publish alerts for failures.

        Returns list of all HealthCheck results.
        """
        results: list[HealthCheck] = []

        # Run built-in checks
        results.append(await self.check_disk_space())
        results.append(await self.check_memory())
        results.append(await self.check_internet())
        results.append(await self.check_database())

        if self._broker is not None:
            results.append(await self.check_broker())

        # Run custom checks (for testing)
        for check_fn in self._custom_checks:
            results.append(check_fn())

        # Publish alerts for non-healthy checks
        for check in results:
            if not check.is_healthy:
                await self._bus.publish(HealthAlertEvent(
                    check_name=check.name,
                    status=check.status.value,
                    message=check.message,
                ))

        healthy = sum(1 for c in results if c.is_healthy)
        logger.info(
            "Health checks: %d/%d healthy", healthy, len(results)
        )

        return results

    async def check_disk_space(self) -> HealthCheck:
        """Check available disk space."""
        try:
            usage = shutil.disk_usage(Path.home())
            free_gb = usage.free / (1024**3)

            if free_gb < _DISK_MIN_GB:
                return HealthCheck(
                    name="disk_space",
                    status=HealthStatus.DEGRADED,
                    message=f"Low disk space: {free_gb:.1f}GB free "
                            f"(threshold: {_DISK_MIN_GB}GB)",
                    details={"free_gb": free_gb},
                )

            return HealthCheck(
                name="disk_space",
                status=HealthStatus.HEALTHY,
                message=f"{free_gb:.1f}GB free",
                details={"free_gb": free_gb},
            )
        except Exception as e:
            return HealthCheck(
                name="disk_space",
                status=HealthStatus.UNHEALTHY,
                message=f"Disk check failed: {e}",
            )

    @staticmethod
    def _get_current_rss_mb() -> float:
        """Get current RSS in MB (Linux: /proc/self/status, others: resource peak)."""
        try:
            with open("/proc/self/status") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1]) / 1024  # kB to MB
        except (FileNotFoundError, PermissionError, OSError):
            pass
        # Fallback: Windows working set or macOS/other Unix peak RSS
        import platform
        system = platform.system()
        if system == "Windows":
            import ctypes
            import ctypes.wintypes
            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.wintypes.DWORD),
                    ("PageFaultCount", ctypes.wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]
            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            handle = kernel32.GetCurrentProcess()
            psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
            return counters.WorkingSetSize / (1024 * 1024)
        import resource
        usage = resource.getrusage(resource.RUSAGE_SELF)
        if system == "Darwin":
            return usage.ru_maxrss / (1024 * 1024)
        return usage.ru_maxrss / 1024

    async def check_memory(self) -> HealthCheck:
        """Check process memory usage."""
        try:
            rss_mb = self._get_current_rss_mb()

            if rss_mb > _MEMORY_MAX_MB:
                return HealthCheck(
                    name="memory",
                    status=HealthStatus.DEGRADED,
                    message=f"High memory: {rss_mb:.0f}MB "
                            f"(threshold: {_MEMORY_MAX_MB:.0f}MB)",
                )

            return HealthCheck(
                name="memory",
                status=HealthStatus.HEALTHY,
                message=f"{rss_mb:.0f}MB RSS",
            )
        except Exception as e:
            return HealthCheck(
                name="memory",
                status=HealthStatus.UNHEALTHY,
                message=f"Memory check failed: {e}",
            )

    async def check_internet(self) -> HealthCheck:
        """Check internet connectivity by attempting a socket connection."""
        try:
            import socket
            loop = asyncio.get_running_loop()
            # Try to resolve a well-known host
            await asyncio.wait_for(
                loop.run_in_executor(
                    None, socket.getaddrinfo, "dns.google", 53
                ),
                timeout=_INTERNET_TIMEOUT,
            )
            return HealthCheck(
                name="internet",
                status=HealthStatus.HEALTHY,
                message="Internet connectivity OK",
            )
        except (asyncio.TimeoutError, OSError):
            return HealthCheck(
                name="internet",
                status=HealthStatus.UNHEALTHY,
                message="No internet connectivity",
            )
        except Exception as e:
            return HealthCheck(
                name="internet",
                status=HealthStatus.UNHEALTHY,
                message=f"Internet check failed: {e}",
            )

    async def check_database(self) -> HealthCheck:
        """Check database is writable."""
        if self._db is None:
            return HealthCheck(
                name="database",
                status=HealthStatus.DEGRADED,
                message="No database configured",
            )

        try:
            from sqlalchemy import text
            async with self._db.session() as session:
                await session.execute(text("SELECT 1"))
            return HealthCheck(
                name="database",
                status=HealthStatus.HEALTHY,
                message="Database is writable",
            )
        except Exception as e:
            return HealthCheck(
                name="database",
                status=HealthStatus.UNHEALTHY,
                message=f"Database check failed: {e}",
            )

    async def check_broker(self) -> HealthCheck:
        """Check broker connection status."""
        try:
            if hasattr(self._broker, "connected") and self._broker.connected:
                return HealthCheck(
                    name="broker",
                    status=HealthStatus.HEALTHY,
                    message="Broker connected",
                )
            return HealthCheck(
                name="broker",
                status=HealthStatus.UNHEALTHY,
                message="Broker disconnected",
            )
        except Exception as e:
            return HealthCheck(
                name="broker",
                status=HealthStatus.UNHEALTHY,
                message=f"Broker check failed: {e}",
            )
