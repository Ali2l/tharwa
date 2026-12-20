# tests/test_scheduler.py
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from mrmrktkt.core.scheduler import (
    MarketPhase,
    get_market_close,
    get_market_phase,
    is_trading_day,
)

ET = ZoneInfo("US/Eastern")


def test_pre_market():
    # Wednesday 7:00 AM ET
    dt = datetime(2026, 3, 25, 7, 0, tzinfo=ET)
    assert get_market_phase(dt) == MarketPhase.PRE_MARKET


def test_market_open():
    # Wednesday 10:30 AM ET
    dt = datetime(2026, 3, 25, 10, 30, tzinfo=ET)
    assert get_market_phase(dt) == MarketPhase.MARKET_OPEN


def test_market_open_at_930():
    # Wednesday 9:30 AM ET exactly
    dt = datetime(2026, 3, 25, 9, 30, tzinfo=ET)
    assert get_market_phase(dt) == MarketPhase.MARKET_OPEN


def test_after_hours():
    # Wednesday 5:00 PM ET
    dt = datetime(2026, 3, 25, 17, 0, tzinfo=ET)
    assert get_market_phase(dt) == MarketPhase.AFTER_HOURS


def test_overnight():
    # Wednesday 10:00 PM ET
    dt = datetime(2026, 3, 25, 22, 0, tzinfo=ET)
    assert get_market_phase(dt) == MarketPhase.OVERNIGHT


def test_overnight_early_morning():
    # Wednesday 3:00 AM ET
    dt = datetime(2026, 3, 25, 3, 0, tzinfo=ET)
    assert get_market_phase(dt) == MarketPhase.OVERNIGHT


def test_weekend_is_overnight():
    # Saturday 12:00 PM ET
    dt = datetime(2026, 3, 28, 12, 0, tzinfo=ET)
    assert get_market_phase(dt) == MarketPhase.OVERNIGHT


def test_is_trading_day_weekday():
    dt = datetime(2026, 3, 25, 10, 0, tzinfo=ET)  # Wednesday
    assert is_trading_day(dt) is True


def test_is_trading_day_weekend():
    dt = datetime(2026, 3, 28, 10, 0, tzinfo=ET)  # Saturday
    assert is_trading_day(dt) is False


def test_utc_input_converted_correctly():
    # 2:30 PM UTC = 10:30 AM ET (during EDT)
    dt = datetime(2026, 3, 25, 14, 30, tzinfo=UTC)
    assert get_market_phase(dt) == MarketPhase.MARKET_OPEN


@pytest.mark.parametrize("day,hour,minute,phase", [
    (27, 12, 59, MarketPhase.MARKET_OPEN),
    (27, 13, 0, MarketPhase.AFTER_HOURS),
    (27, 13, 1, MarketPhase.AFTER_HOURS),
    (25, 15, 59, MarketPhase.MARKET_OPEN),
])
def test_market_phase_respects_regular_close(day, hour, minute, phase):
    dt = datetime(2026, 11, day, hour, minute, tzinfo=ET)
    assert get_market_phase(dt) == phase
    assert is_trading_day(dt) is True


@pytest.mark.parametrize("day,close", [
    (date(2026, 11, 27), time(13, 0)),
    (date(2026, 12, 24), time(13, 0)),
    (date(2027, 11, 26), time(13, 0)),
    (date(2026, 11, 25), time(16, 0)),
])
def test_regular_close_time(day, close):
    assert get_market_close(day) == close
