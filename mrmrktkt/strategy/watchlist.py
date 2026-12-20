"""Tiered watchlist management for monitoring the halal stock universe."""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from enum import IntEnum

logger = logging.getLogger(__name__)


class WatchlistTier(IntEnum):
    TIER_1 = 1  # Active: real-time streaming, full analysis
    TIER_2 = 2  # Scan: checked every 15 min for breakout conditions
    TIER_3 = 3  # Universe: scanned nightly


@dataclass
class WatchlistEntry:
    symbol: str
    tier: WatchlistTier
    added_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_activity: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    in_position: bool = False
    promotion_reason: str = ""


class WatchlistManager:
    """Manages a tiered watchlist for the halal-compliant stock universe.

    Tier 1 (Active, ~20-50 stocks): Real-time streaming, full analysis cycle.
    Tier 2 (Scan, ~200 stocks): Checked every 15 min for breakout conditions.
    Tier 3 (Universe): Full halal-compliant list, scanned nightly.
    """

    def __init__(self, max_tier1: int = 50, max_tier2: int = 200) -> None:
        self._entries: dict[str, WatchlistEntry] = {}
        self._max_tier1 = max_tier1
        self._max_tier2 = max_tier2

    def add(self, symbol: str, tier: WatchlistTier, in_position: bool = False) -> None:
        """Add a symbol to the watchlist at the specified tier."""
        if symbol in self._entries:
            self._entries[symbol].tier = tier
            self._entries[symbol].in_position = in_position
            return

        # Check tier 1 capacity
        if tier == WatchlistTier.TIER_1:
            current_t1 = len(self.get_tier(WatchlistTier.TIER_1))
            if current_t1 >= self._max_tier1:
                logger.warning(
                    "Tier 1 full (%d/%d), adding %s to Tier 2",
                    current_t1, self._max_tier1, symbol,
                )
                tier = WatchlistTier.TIER_2

        self._entries[symbol] = WatchlistEntry(
            symbol=symbol, tier=tier, in_position=in_position
        )

    def remove(self, symbol: str) -> None:
        self._entries.pop(symbol, None)

    def set_ranked_universe(self, tier1: list[str], tier2: list[str]) -> None:
        """Replace stock membership/order while retaining activity and position state."""
        entries = {}
        for tier, symbols in ((WatchlistTier.TIER_1, tier1), (WatchlistTier.TIER_2, tier2)):
            for symbol in symbols:
                entry = self._entries.get(symbol)
                if entry is None:
                    entry = WatchlistEntry(symbol=symbol, tier=tier)
                entry.tier = tier
                entries[symbol] = entry
        self._entries = entries

    def promote(self, symbol: str, reason: str = "") -> None:
        """Promote a symbol one tier up."""
        entry = self._entries.get(symbol)
        if not entry:
            return

        if entry.tier == WatchlistTier.TIER_3:
            new_tier = WatchlistTier.TIER_2
        elif entry.tier == WatchlistTier.TIER_2:
            # Check tier 1 capacity
            if len(self.get_tier(WatchlistTier.TIER_1)) >= self._max_tier1:
                logger.info("Tier 1 full, cannot promote %s", symbol)
                return
            new_tier = WatchlistTier.TIER_1
        else:
            return  # already tier 1

        entry.tier = new_tier
        entry.last_activity = datetime.now(timezone.utc)
        entry.promotion_reason = reason
        logger.info("Promoted %s to Tier %d: %s", symbol, new_tier, reason)

    def demote(self, symbol: str, reason: str = "") -> None:
        """Demote a symbol one tier down."""
        entry = self._entries.get(symbol)
        if not entry:
            return

        if entry.tier == WatchlistTier.TIER_1:
            entry.tier = WatchlistTier.TIER_2
        elif entry.tier == WatchlistTier.TIER_2:
            entry.tier = WatchlistTier.TIER_3
        else:
            return

        logger.info("Demoted %s to Tier %d: %s", symbol, entry.tier, reason)

    def get_tier(self, tier: WatchlistTier) -> list[str]:
        return [e.symbol for e in self._entries.values() if e.tier == tier]

    def get_all(self) -> list[str]:
        return list(self._entries.keys())

    def check_inactive(self, inactive_days: int = 5) -> list[str]:
        """Check for inactive Tier 1 symbols and demote them.

        Returns list of demoted symbols.
        Symbols with active positions are never demoted.
        """
        now = datetime.now(timezone.utc)
        threshold = now - timedelta(days=inactive_days)
        demoted = []

        for entry in list(self._entries.values()):
            if entry.tier == WatchlistTier.TIER_1 and not entry.in_position:
                if entry.last_activity < threshold:
                    self.demote(entry.symbol, reason="inactive")
                    demoted.append(entry.symbol)

        return demoted

    def record_activity(self, symbol: str) -> None:
        """Update last activity timestamp for a symbol."""
        entry = self._entries.get(symbol)
        if entry:
            entry.last_activity = datetime.now(timezone.utc)
