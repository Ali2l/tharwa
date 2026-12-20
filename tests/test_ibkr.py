"""Tests for IBKR broker reconnection logic.

All ibapi imports are mocked since ibapi may not be installed in the test
environment.  We test the reconnection state machine, exponential backoff,
cleanup, and thread-safety of order IDs.
"""
from __future__ import annotations

import asyncio
import sys
import threading
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Mock ibapi before importing our module
# ---------------------------------------------------------------------------

_fake_ibapi = types.ModuleType("ibapi")
_fake_ibapi_client = types.ModuleType("ibapi.client")
_fake_ibapi_order = types.ModuleType("ibapi.order")
_fake_ibapi_contract = types.ModuleType("ibapi.contract")
_fake_ibapi_order_cancel = types.ModuleType("ibapi.order_cancel")


class _FakeEClient:
    """Minimal EClient stand-in for testing."""

    def __init__(self, wrapper: object) -> None:
        self.wrapper = wrapper
        self._connected = False

    def connect(self, host: str, port: int, clientId: int) -> None:
        self._connected = True

    def disconnect(self) -> None:
        self._connected = False

    def run(self) -> None:  # noqa: D401
        """Simulate the ibapi message loop (does nothing in tests)."""


class _FakeIBOrder:
    def __init__(self) -> None:
        self.orderId = 0
        self.action = ""
        self.orderType = ""
        self.totalQuantity = 0
        self.lmtPrice = 0.0
        self.auxPrice = 0.0
        self.transmit = True
        self.outsideRth = False
        self.parentId = 0
        self.ocaGroup = ""
        self.ocaType = 0


class _FakeContract:
    def __init__(self) -> None:
        self.symbol = ""
        self.secType = ""
        self.exchange = ""
        self.currency = ""


class _FakeOrderCancel:
    pass


_fake_ibapi_client.EClient = _FakeEClient  # type: ignore[attr-defined]
_fake_ibapi_order.Order = _FakeIBOrder  # type: ignore[attr-defined]
_fake_ibapi_contract.Contract = _FakeContract  # type: ignore[attr-defined]
_fake_ibapi_order_cancel.OrderCancel = _FakeOrderCancel  # type: ignore[attr-defined]

sys.modules["ibapi"] = _fake_ibapi
sys.modules["ibapi.client"] = _fake_ibapi_client
sys.modules["ibapi.order"] = _fake_ibapi_order
sys.modules["ibapi.contract"] = _fake_ibapi_contract
sys.modules["ibapi.order_cancel"] = _fake_ibapi_order_cancel

from mrmrktkt.execution.ibkr import IBKRBroker, IBKRWrapper  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_broker(
    *,
    max_attempts: int = 3,
    base_delay: float = 0.01,
    max_delay: float = 0.1,
) -> IBKRBroker:
    """Create a broker with fast reconnection settings for testing."""
    broker = IBKRBroker.__new__(IBKRBroker)
    # Manually run __init__ logic without the ibapi import check
    broker._host = "127.0.0.1"
    broker._port = 4002
    broker._client_id = 1
    broker._connected = False
    broker._loop = None
    broker._wrapper = None
    broker._client = None
    broker._thread = None
    broker._req_id_counter = 1000
    broker._req_id_lock = threading.Lock()
    broker._order_id_map = {}
    broker._ibkr_to_str = {}
    broker._max_reconnect_attempts = max_attempts
    broker._base_reconnect_delay = base_delay
    broker._max_reconnect_delay = max_delay
    broker._reconnect_attempts = 0
    broker._reconnecting = False
    broker._reconnect_task = None
    return broker


async def _fake_connect_success(broker: IBKRBroker) -> None:
    """Simulate a successful connect() by setting the connected flag."""
    broker._connected = True
    loop = asyncio.get_event_loop()
    broker._loop = loop
    broker._wrapper = IBKRWrapper(loop, broker_ref=broker)
    broker._client = MagicMock()
    broker._thread = MagicMock()
    broker._thread.is_alive.return_value = False


async def _fake_connect_fail(broker: IBKRBroker) -> None:
    """Simulate a failed connect()."""
    raise ConnectionError("Connection refused")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reconnect_exponential_backoff() -> None:
    """Verify that reconnection delay doubles each attempt."""
    broker = _make_broker(max_attempts=5, base_delay=1.0, max_delay=100.0)

    recorded_delays: list[float] = []
    original_sleep = asyncio.sleep

    async def _capture_sleep(secs: float) -> None:
        recorded_delays.append(secs)
        # Don't actually sleep — return immediately
        await original_sleep(0)

    # All attempts fail
    broker.connect = AsyncMock(side_effect=ConnectionError("fail"))  # type: ignore[method-assign]
    broker._cleanup_connection = AsyncMock()  # type: ignore[method-assign]

    with patch("asyncio.sleep", side_effect=_capture_sleep):
        await broker._reconnect_loop()

    # Expect delays: 1, 2, 4, 8, 16 (base * 2^attempt, capped at max_delay)
    expected = [1.0, 2.0, 4.0, 8.0, 16.0]
    assert recorded_delays == expected
    assert not broker._reconnecting


@pytest.mark.asyncio
async def test_reconnect_backoff_capped_at_max_delay() -> None:
    """Verify that backoff delay never exceeds max_delay."""
    broker = _make_broker(max_attempts=6, base_delay=1.0, max_delay=5.0)

    recorded_delays: list[float] = []

    async def _capture_sleep(secs: float) -> None:
        recorded_delays.append(secs)

    broker.connect = AsyncMock(side_effect=ConnectionError("fail"))  # type: ignore[method-assign]
    broker._cleanup_connection = AsyncMock()  # type: ignore[method-assign]

    with patch("asyncio.sleep", side_effect=_capture_sleep):
        await broker._reconnect_loop()

    # Delays: 1, 2, 4, 5 (capped), 5 (capped), 5 (capped)
    expected = [1.0, 2.0, 4.0, 5.0, 5.0, 5.0]
    assert recorded_delays == expected


@pytest.mark.asyncio
async def test_reconnect_max_attempts() -> None:
    """Verify reconnection gives up after max_reconnect_attempts failures."""
    broker = _make_broker(max_attempts=3, base_delay=0.01, max_delay=0.1)

    broker.connect = AsyncMock(side_effect=ConnectionError("fail"))  # type: ignore[method-assign]
    broker._cleanup_connection = AsyncMock()  # type: ignore[method-assign]

    with patch("asyncio.sleep", new_callable=AsyncMock):
        await broker._reconnect_loop()

    # After exhausting attempts, reconnecting should be False
    assert not broker._reconnecting
    assert broker.connect.call_count == 3  # type: ignore[union-attr]
    assert not broker._connected


@pytest.mark.asyncio
async def test_reconnect_resets_on_success() -> None:
    """Verify the reconnect counter resets after a successful reconnect."""
    broker = _make_broker(max_attempts=5, base_delay=0.01, max_delay=0.1)

    call_count = 0

    async def _connect_third_time_works() -> None:
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise ConnectionError("not yet")
        # Third attempt succeeds
        broker._connected = True

    broker.connect = AsyncMock(side_effect=_connect_third_time_works)  # type: ignore[method-assign]
    broker._cleanup_connection = AsyncMock()  # type: ignore[method-assign]

    with patch("asyncio.sleep", new_callable=AsyncMock):
        await broker._reconnect_loop()

    assert broker._connected
    assert not broker._reconnecting
    assert broker._reconnect_attempts == 0


@pytest.mark.asyncio
async def test_ensure_connected_waits_during_reconnect() -> None:
    """Verify _ensure_connected waits when reconnecting, then succeeds."""
    broker = _make_broker()
    broker._connected = False
    broker._reconnecting = True

    # Simulate reconnection completing after a short delay
    async def _set_connected_soon() -> None:
        await asyncio.sleep(0.05)
        broker._connected = True

    task = asyncio.create_task(_set_connected_soon())

    # _ensure_connected should wait and then return without error
    await broker._ensure_connected()
    assert broker._connected
    await task


@pytest.mark.asyncio
async def test_ensure_connected_timeout_during_reconnect() -> None:
    """Verify _ensure_connected raises after timeout when reconnection stalls."""
    broker = _make_broker()
    broker._connected = False
    broker._reconnecting = True

    # Override the wait loop to be fast (don't wait 60 real seconds)
    # We test the logic by patching asyncio.sleep to be instant
    sleep_count = 0

    async def _instant_sleep(secs: float) -> None:
        nonlocal sleep_count
        sleep_count += 1

    with patch("asyncio.sleep", side_effect=_instant_sleep):
        with pytest.raises(RuntimeError, match="reconnection timed out"):
            await broker._ensure_connected()

    # Should have tried 60 times (the loop count)
    assert sleep_count == 60


@pytest.mark.asyncio
async def test_ensure_connected_raises_when_not_reconnecting() -> None:
    """Verify _ensure_connected raises immediately when not connected and not reconnecting."""
    broker = _make_broker()
    broker._connected = False
    broker._reconnecting = False

    with pytest.raises(RuntimeError, match="not connected"):
        await broker._ensure_connected()


@pytest.mark.asyncio
async def test_ensure_connected_returns_when_connected() -> None:
    """Verify _ensure_connected returns immediately when already connected."""
    broker = _make_broker()
    broker._connected = True

    # Should not raise
    await broker._ensure_connected()


@pytest.mark.asyncio
async def test_connection_lost_triggers_reconnect() -> None:
    """Verify _on_connection_lost starts the reconnection task."""
    broker = _make_broker()
    broker._connected = True
    broker._reconnecting = False

    # Mock _reconnect_loop so it doesn't actually run
    broker._reconnect_loop = AsyncMock()  # type: ignore[method-assign]

    await broker._on_connection_lost()

    assert not broker._connected
    assert broker._reconnect_task is not None
    # Wait for the task to run
    await broker._reconnect_task
    broker._reconnect_loop.assert_called_once()  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_connection_lost_idempotent() -> None:
    """Verify _on_connection_lost is a no-op if already reconnecting."""
    broker = _make_broker()
    broker._connected = False
    broker._reconnecting = True

    # Should not create a new task
    await broker._on_connection_lost()
    assert broker._reconnect_task is None


@pytest.mark.asyncio
async def test_cleanup_connection() -> None:
    """Verify _cleanup_connection tears down old resources."""
    broker = _make_broker()
    broker._connected = True

    mock_client = MagicMock()
    mock_thread = MagicMock()
    mock_thread.is_alive.return_value = True
    mock_wrapper = MagicMock()

    broker._client = mock_client
    broker._thread = mock_thread
    broker._wrapper = mock_wrapper

    await broker._cleanup_connection()

    assert not broker._connected
    mock_client.disconnect.assert_called_once()
    mock_thread.join.assert_called_once_with(timeout=5.0)
    assert broker._client is None
    assert broker._thread is None
    assert broker._wrapper is None


@pytest.mark.asyncio
async def test_cleanup_connection_handles_disconnect_error() -> None:
    """Verify _cleanup_connection swallows errors from client.disconnect()."""
    broker = _make_broker()
    broker._connected = True

    mock_client = MagicMock()
    mock_client.disconnect.side_effect = RuntimeError("socket gone")
    broker._client = mock_client
    broker._thread = MagicMock()
    broker._thread.is_alive.return_value = False
    broker._wrapper = MagicMock()

    # Should not raise
    await broker._cleanup_connection()
    assert broker._client is None


def test_next_order_id_thread_safe() -> None:
    """Verify _next_order_id uses the lock and increments correctly."""
    broker = _make_broker()
    loop = asyncio.new_event_loop()
    broker._wrapper = IBKRWrapper(loop, broker_ref=broker)
    broker._wrapper._next_order_id = 100

    results: list[int] = []
    errors: list[Exception] = []

    def _grab_ids(n: int) -> None:
        try:
            for _ in range(n):
                results.append(broker._next_order_id())
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=_grab_ids, args=(50,)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    loop.close()

    assert not errors
    # 4 threads * 50 = 200 IDs, all should be unique
    assert len(results) == 200
    assert len(set(results)) == 200
    # Final value should be 100 + 200 = 300
    assert broker._wrapper._next_order_id == 300


@pytest.mark.asyncio
async def test_disconnect_cancels_reconnect_task() -> None:
    """Verify disconnect() cancels a pending reconnection task."""
    broker = _make_broker()
    broker._reconnecting = True

    # Create a task that sleeps forever (simulating reconnection loop)
    async def _infinite_reconnect() -> None:
        try:
            await asyncio.sleep(9999)
        except asyncio.CancelledError:
            raise

    broker._reconnect_task = asyncio.create_task(_infinite_reconnect())
    broker._client = MagicMock()
    broker._thread = MagicMock()
    broker._thread.is_alive.return_value = False

    await broker.disconnect()

    assert not broker._reconnecting
    assert broker._reconnect_task is None
    assert not broker._connected


def test_connection_healthy_property() -> None:
    """Verify connection_healthy reflects both connected and not-reconnecting."""
    broker = _make_broker()

    broker._connected = True
    broker._reconnecting = False
    assert broker.connection_healthy is True

    broker._connected = True
    broker._reconnecting = True
    assert broker.connection_healthy is False

    broker._connected = False
    broker._reconnecting = False
    assert broker.connection_healthy is False


def test_is_reconnecting_property() -> None:
    """Verify is_reconnecting reflects the reconnection state."""
    broker = _make_broker()

    broker._reconnecting = False
    assert broker.is_reconnecting is False

    broker._reconnecting = True
    assert broker.is_reconnecting is True


@pytest.mark.asyncio
async def test_wrapper_connection_closed_triggers_broker_reconnect() -> None:
    """Verify IBKRWrapper.connectionClosed() triggers broker reconnection."""
    loop = asyncio.get_event_loop()
    broker = _make_broker()
    broker._connected = True
    broker._reconnecting = False
    broker._loop = loop

    # Mock the reconnection methods
    broker._on_connection_lost = AsyncMock()  # type: ignore[method-assign]

    wrapper = IBKRWrapper(loop, broker_ref=broker)

    # Call connectionClosed (this is normally called from the ibapi thread,
    # but in tests we're already in the event loop thread)
    wrapper.connectionClosed()

    # The call_soon_threadsafe schedules the lambda; we need to let the
    # event loop process it
    await asyncio.sleep(0.05)

    broker._on_connection_lost.assert_called_once()  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_full_reconnection_scenario() -> None:
    """Integration test: connection drops, reconnects after 2 failed attempts."""
    broker = _make_broker(max_attempts=5, base_delay=0.01, max_delay=0.1)
    broker._connected = True

    call_count = 0

    async def _flaky_connect() -> None:
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise ConnectionError("IB Gateway not ready")
        broker._connected = True
        broker._loop = asyncio.get_event_loop()
        broker._wrapper = IBKRWrapper(broker._loop, broker_ref=broker)
        broker._client = MagicMock()
        broker._thread = MagicMock()
        broker._thread.is_alive.return_value = False

    broker.connect = AsyncMock(side_effect=_flaky_connect)  # type: ignore[method-assign]
    broker._cleanup_connection = AsyncMock()  # type: ignore[method-assign]

    with patch("asyncio.sleep", new_callable=AsyncMock):
        await broker._on_connection_lost()
        # Wait for the reconnect task to finish
        assert broker._reconnect_task is not None
        await broker._reconnect_task

    assert broker._connected
    assert not broker._reconnecting
    assert call_count == 3
