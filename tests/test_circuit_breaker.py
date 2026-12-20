import asyncio
import time
import pytest

from mrmrktkt.core.circuit_breaker import CircuitBreaker, CircuitState, RateLimiter


async def test_circuit_starts_closed():
    cb = CircuitBreaker(failure_threshold=3, recovery_timeout=1.0)
    assert cb.state == CircuitState.CLOSED


async def test_circuit_opens_after_threshold_failures():
    cb = CircuitBreaker(failure_threshold=3, recovery_timeout=1.0)
    cb.record_failure()
    cb.record_failure()
    assert cb.state == CircuitState.CLOSED
    cb.record_failure()
    assert cb.state == CircuitState.OPEN


async def test_circuit_rejects_when_open():
    cb = CircuitBreaker(failure_threshold=3, recovery_timeout=0.1)
    for _ in range(3):
        cb.record_failure()
    assert cb.is_available() is False


async def test_circuit_half_open_after_recovery_timeout():
    cb = CircuitBreaker(failure_threshold=3, recovery_timeout=0.1)
    for _ in range(3):
        cb.record_failure()
    assert cb.state == CircuitState.OPEN
    await asyncio.sleep(0.15)
    assert cb.state == CircuitState.HALF_OPEN


async def test_circuit_closes_on_success_from_half_open():
    cb = CircuitBreaker(failure_threshold=3, recovery_timeout=0.1)
    for _ in range(3):
        cb.record_failure()
    await asyncio.sleep(0.15)
    assert cb.state == CircuitState.HALF_OPEN
    cb.record_success()
    assert cb.state == CircuitState.CLOSED


async def test_circuit_reopens_on_failure_from_half_open():
    cb = CircuitBreaker(failure_threshold=3, recovery_timeout=0.1)
    for _ in range(3):
        cb.record_failure()
    await asyncio.sleep(0.15)
    assert cb.state == CircuitState.HALF_OPEN
    cb.record_failure()
    assert cb.state == CircuitState.OPEN


async def test_circuit_success_resets_failure_count():
    cb = CircuitBreaker(failure_threshold=3, recovery_timeout=1.0)
    cb.record_failure()
    cb.record_failure()
    cb.record_success()
    assert cb.state == CircuitState.CLOSED
    cb.record_failure()
    assert cb.state == CircuitState.CLOSED  # count reset, only 1 failure


async def test_rate_limiter_allows_within_limit():
    rl = RateLimiter(max_calls=5, period=1.0)
    for _ in range(5):
        assert await rl.acquire() is True


async def test_rate_limiter_blocks_over_limit():
    rl = RateLimiter(max_calls=2, period=1.0)
    assert await rl.acquire() is True
    assert await rl.acquire() is True
    assert await rl.acquire() is False


async def test_rate_limiter_resets_after_period():
    rl = RateLimiter(max_calls=2, period=0.1)
    assert await rl.acquire() is True
    assert await rl.acquire() is True
    assert await rl.acquire() is False
    await asyncio.sleep(0.15)
    assert await rl.acquire() is True
