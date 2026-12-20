import pytest
from datetime import datetime, timezone, timedelta

from mrmrktkt.strategy.watchlist import WatchlistManager, WatchlistTier


@pytest.fixture
def wm():
    return WatchlistManager(max_tier1=5, max_tier2=20)


def test_add_to_tier1(wm):
    wm.add("AAPL", WatchlistTier.TIER_1)
    assert "AAPL" in wm.get_tier(WatchlistTier.TIER_1)


def test_add_to_tier2(wm):
    wm.add("MSFT", WatchlistTier.TIER_2)
    assert "MSFT" in wm.get_tier(WatchlistTier.TIER_2)


def test_add_to_tier3(wm):
    wm.add("XYZ", WatchlistTier.TIER_3)
    assert "XYZ" in wm.get_tier(WatchlistTier.TIER_3)


def test_promote_tier2_to_tier1(wm):
    wm.add("AAPL", WatchlistTier.TIER_2)
    wm.promote("AAPL", reason="unusual_volume")
    assert "AAPL" in wm.get_tier(WatchlistTier.TIER_1)
    assert "AAPL" not in wm.get_tier(WatchlistTier.TIER_2)


def test_promote_tier3_to_tier2(wm):
    wm.add("XYZ", WatchlistTier.TIER_3)
    wm.promote("XYZ", reason="fundamental_improvement")
    assert "XYZ" in wm.get_tier(WatchlistTier.TIER_2)
    assert "XYZ" not in wm.get_tier(WatchlistTier.TIER_3)


def test_demote_tier1_to_tier2(wm):
    wm.add("AAPL", WatchlistTier.TIER_1)
    wm.demote("AAPL", reason="no_activity")
    assert "AAPL" in wm.get_tier(WatchlistTier.TIER_2)
    assert "AAPL" not in wm.get_tier(WatchlistTier.TIER_1)


def test_tier1_capacity_limit(wm):
    for i in range(5):
        wm.add(f"STOCK{i}", WatchlistTier.TIER_1)
    # 6th should go to tier 2
    wm.add("OVERFLOW", WatchlistTier.TIER_1)
    assert "OVERFLOW" in wm.get_tier(WatchlistTier.TIER_2)


def test_remove_symbol(wm):
    wm.add("AAPL", WatchlistTier.TIER_1)
    wm.remove("AAPL")
    assert "AAPL" not in wm.get_tier(WatchlistTier.TIER_1)


def test_get_all_symbols(wm):
    wm.add("AAPL", WatchlistTier.TIER_1)
    wm.add("MSFT", WatchlistTier.TIER_2)
    wm.add("XYZ", WatchlistTier.TIER_3)
    all_symbols = wm.get_all()
    assert "AAPL" in all_symbols
    assert "MSFT" in all_symbols
    assert "XYZ" in all_symbols


def test_check_for_inactive_demotions(wm):
    wm.add("AAPL", WatchlistTier.TIER_1)
    # Simulate inactivity by setting last_activity to 6 days ago
    wm._entries["AAPL"].last_activity = datetime.now(timezone.utc) - timedelta(days=6)
    demoted = wm.check_inactive(inactive_days=5)
    assert "AAPL" in demoted
    assert "AAPL" in wm.get_tier(WatchlistTier.TIER_2)


def test_symbol_in_position_stays_tier1(wm):
    wm.add("AAPL", WatchlistTier.TIER_1, in_position=True)
    wm._entries["AAPL"].last_activity = datetime.now(timezone.utc) - timedelta(days=10)
    demoted = wm.check_inactive(inactive_days=5)
    assert "AAPL" not in demoted  # held positions stay in tier 1
