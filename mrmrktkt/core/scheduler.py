# mrmrktkt/core/scheduler.py
import logging
from datetime import date, datetime, time
from enum import Enum
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("US/Eastern")

# Market phase boundaries in Eastern Time
PRE_MARKET_START = time(4, 0)
MARKET_OPEN = time(9, 30)
MARKET_CLOSE = time(16, 0)
AFTER_HOURS_END = time(20, 0)

# Published NYSE early closes, in Eastern Time.
_US_MARKET_EARLY_CLOSES = {
    date(2026, 11, 27),
    date(2026, 12, 24),
    date(2027, 11, 26),
}

# US stock market holidays for 2025-2029
_US_MARKET_HOLIDAYS = {
    # 2025
    date(2025, 1, 1), date(2025, 1, 20), date(2025, 2, 17),
    date(2025, 4, 18), date(2025, 5, 26), date(2025, 6, 19),
    date(2025, 7, 4), date(2025, 9, 1), date(2025, 11, 27),
    date(2025, 12, 25),
    # 2026
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16),
    date(2026, 4, 3), date(2026, 5, 25), date(2026, 6, 19),
    date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26),
    date(2026, 12, 25),
    # 2027
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15),
    date(2027, 3, 26), date(2027, 5, 31), date(2027, 6, 18),
    date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25),
    date(2027, 12, 24),
    # 2028
    date(2028, 1, 1),    # New Year's Day (Saturday observed? — Jan 1 is a Saturday
                         # in 2028, but NYSE traditionally closes if Jan 1 falls on
                         # a weekday; kept for safety)
    date(2028, 1, 17),   # MLK Day
    date(2028, 2, 21),   # Presidents Day
    date(2028, 4, 14),   # Good Friday
    date(2028, 5, 29),   # Memorial Day
    date(2028, 6, 19),   # Juneteenth
    date(2028, 7, 4),    # Independence Day
    date(2028, 9, 4),    # Labor Day
    date(2028, 11, 23),  # Thanksgiving
    date(2028, 12, 25),  # Christmas
    # 2029
    date(2029, 1, 1),    # New Year
    date(2029, 1, 15),   # MLK Day
    date(2029, 2, 19),   # Presidents Day
    date(2029, 3, 30),   # Good Friday
    date(2029, 5, 28),   # Memorial Day
    date(2029, 7, 4),    # Independence Day
    date(2029, 9, 3),    # Labor Day
    date(2029, 11, 22),  # Thanksgiving
    date(2029, 12, 25),  # Christmas
}

# Warn at startup if the holiday calendar is about to expire
_max_holiday_year = max(d.year for d in _US_MARKET_HOLIDAYS)
if datetime.now().year > _max_holiday_year:
    logger.warning(
        "US holiday calendar only covers through %d. Update scheduler.py holidays.",
        _max_holiday_year,
    )


class MarketPhase(str, Enum):
    PRE_MARKET = "pre_market"
    MARKET_OPEN = "market_open"
    AFTER_HOURS = "after_hours"
    OVERNIGHT = "overnight"


def get_market_close(day: date) -> time:
    """Return the regular-session close for a New York calendar date."""
    return time(13, 0) if day in _US_MARKET_EARLY_CLOSES else MARKET_CLOSE


def is_trading_day(dt: datetime) -> bool:
    """Check if the given datetime falls on a US stock market trading day."""
    et_dt = dt.astimezone(ET)
    if et_dt.weekday() >= 5:  # Weekend
        return False
    return et_dt.date() not in _US_MARKET_HOLIDAYS


def get_market_phase(dt: datetime) -> MarketPhase:
    """Determine the current market phase based on US/Eastern time.

    Weekend and holidays are treated as OVERNIGHT.
    """
    et_dt = dt.astimezone(ET)

    if not is_trading_day(et_dt):
        return MarketPhase.OVERNIGHT

    t = et_dt.time()
    close = get_market_close(et_dt.date())

    if PRE_MARKET_START <= t < MARKET_OPEN:
        return MarketPhase.PRE_MARKET
    elif MARKET_OPEN <= t < close:
        return MarketPhase.MARKET_OPEN
    elif close <= t < AFTER_HOURS_END:
        return MarketPhase.AFTER_HOURS
    else:
        return MarketPhase.OVERNIGHT
