# tests/test_trading_engine.py
"""Tests for smart market-phase behavior in the trading engine."""
import pytest

from mrmrktkt.core.scheduler import MarketPhase
from mrmrktkt.core.trading_engine import _INTERVALS, _WEEKEND_INTERVAL


def test_weekend_interval():
    """Weekend/holiday sleep interval should be 1 hour (3600 seconds)."""
    assert _WEEKEND_INTERVAL == 3600


def test_overnight_interval():
    """Overnight interval should be 30 minutes (1800 seconds)."""
    assert _INTERVALS[MarketPhase.OVERNIGHT] == 1800


def test_intervals_dict_all_phases():
    """All MarketPhase values should have an interval defined."""
    for phase in MarketPhase:
        assert phase in _INTERVALS, f"Missing interval for {phase}"


def test_market_open_interval():
    """Market open interval should be 60 seconds."""
    assert _INTERVALS[MarketPhase.MARKET_OPEN] == 60


def test_pre_market_interval():
    """Pre-market interval should be 300 seconds."""
    assert _INTERVALS[MarketPhase.PRE_MARKET] == 300


def test_after_hours_interval():
    """After-hours interval should be 300 seconds."""
    assert _INTERVALS[MarketPhase.AFTER_HOURS] == 300


def test_trading_engine_init():
    """TradingEngine should initialize new phase-aware attributes."""
    from unittest.mock import MagicMock

    from mrmrktkt.core.trading_engine import TradingEngine

    mock_bootstrap = MagicMock()
    engine = TradingEngine(mock_bootstrap)

    assert engine._gap_check_done_today is None
    assert engine._last_regime is None
    assert engine._last_retrain_date is None
    assert engine._sector_cache == {}
