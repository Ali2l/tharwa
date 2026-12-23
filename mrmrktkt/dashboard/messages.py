"""Pure Telegram text for catalogue sections 6.1–6.8.

Percent inputs are percentage points (``1.5`` means 1.5%). Datetimes must
be aware; callers supply ``now`` so formatting never reads the clock.
``kind='fragment'`` means text for a containing message, never a push; an
empty fragment means this event must not be sent. Delivery, quiet hours,
problem stages and persistence deliberately belong to the caller.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from html import escape as _escape
from html import unescape
from typing import Literal
from zoneinfo import ZoneInfo

from mrmrktkt.core.scheduler import get_market_close

RIYADH = ZoneInfo("Asia/Riyadh")
NEW_YORK = ZoneInfo("America/New_York")
FIX_LINE = "To fix: paste this message into Claude."
NOTHING_LINE = "Nothing for you to do."
MARKS = ("✅", "⚠️", "🚨", "⏸️")
Strategy = Literal["Hold", "Crypto", "Hunting"]
Number = int | float | Decimal
DateValue = date | datetime


def escape(value: object) -> str:
    return _escape(str(value), quote=False)


def cut(value: str, limit: int) -> str:
    """Cut plain text before escaping, with a single Unicode ellipsis."""
    if limit < 1:
        return ""
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "…"


def _decimal(value: Number) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("A numeric fact must be finite")
    return result


def _rounded(value: Number, places: int = 0) -> Decimal:
    return _decimal(value).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def money(value: Number, *, ai_cost: bool = False) -> str:
    """Dollar amount; a minus sign always precedes the dollar sign."""
    amount = _decimal(value)
    places = 2 if abs(amount) < 10 or ai_cost else 0
    rounded = _rounded(abs(amount), places)
    if not rounded:
        return ""
    sign = "-" if amount < 0 else ""
    return f"{sign}${rounded:,.{places}f}"


def percent(value: Number, *, signed: bool = False) -> str:
    rounded = _rounded(value, 1)
    if not rounded:
        rounded = abs(rounded)
    return f"{rounded:+.1f}%" if signed and rounded else f"{rounded:.1f}%"


def percent_bracket(value: Number | None) -> str:
    return f" ({percent(value, signed=True)})" if value is not None and _rounded(value, 1) else ""


def change(value: Number, pct: Number | None = None, *, words: bool = False) -> str:
    amount = _decimal(value)
    displayed = _rounded(abs(amount), 2 if abs(amount) < 10 else 0)
    if not displayed:
        return "no change"
    result = (("up " if amount > 0 else "down ") if words else ("+" if amount > 0 else "-"))
    return result + money(abs(amount)) + percent_bracket(pct)


def change_words(value: Number, pct: Number | None = None) -> str:
    return change(value, pct, words=True)


def comparison(gap: Number, market: str) -> str:
    if abs(_decimal(gap)) < Decimal("0.05"):
        return f"level with {escape(market)}"
    direction = "ahead of" if gap > 0 else "behind"
    return f"{percent(abs(gap))} {direction} {escape(market)}"


def count(value: int, singular: str, plural: str | None = None) -> str:
    return f"{value} {escape(singular if value == 1 else plural or singular + 's')}"


def share_number(value: Number) -> str:
    amount = _decimal(value)
    return f"{amount:,.0f}" if amount == amount.to_integral_value() else f"{_rounded(amount, 2):,.2f}"


def shares(value: Number) -> str:
    return f"{share_number(value)} {'share' if value == 1 else 'shares'}"


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Datetimes must include a time zone")
    return value


def _local_date(value: DateValue) -> date:
    return _aware(value).astimezone(RIYADH).date() if isinstance(value, datetime) else value


def format_date(value: DateValue, *, now: datetime, weekday: bool = True) -> str:
    target = _local_date(value)
    current = _aware(now).astimezone(RIYADH).date()
    result = f"{target.strftime('%a')} " if weekday else ""
    result += f"{target.day} {target.strftime('%b')}"
    if target.year != current.year:
        result += f" {target.year}"
    return result


def relative_date(value: DateValue, *, now: datetime, night: bool = False) -> str:
    offset = (_local_date(value) - _local_date(_aware(now))).days
    if offset == 0:
        return "tonight" if night else "today"
    if offset == 1:
        return "tomorrow"
    if offset == -1:
        return "yesterday"
    return format_date(value, now=now)


def format_time(value: datetime, *, scheduled: bool = False) -> str:
    local = _aware(value).astimezone(RIYADH)
    if local.minute == 0 and local.hour in (0, 12):
        result = "midnight" if local.hour == 0 else "noon"
    else:
        hour = local.hour % 12 or 12
        minute = f":{local.minute:02d}" if local.minute else ""
        result = f"{hour}{minute} {'am' if local.hour < 12 else 'pm'}"
    return ("about " if scheduled else "") + result


def ny_schedule(day: date, hour: int = 10, minute: int = 0) -> datetime:
    """An actual aware Riyadh instant, including the next day at US close."""
    return datetime.combine(day, time(hour, minute), tzinfo=NEW_YORK).astimezone(RIYADH)


def ny_time(day: date, hour: int = 10, minute: int = 0, *, scheduled: bool = True) -> str:
    return format_time(ny_schedule(day, hour, minute), scheduled=scheduled)


def crypto_schedule(day: date) -> datetime:
    return datetime.combine(day, time(0, 5), tzinfo=UTC).astimezone(RIYADH)


def duration(value: timedelta, *, compact_days: bool = False) -> str:
    minutes = max(0, int(value.total_seconds() // 60))
    days, remaining = divmod(minutes, 1440)
    hours, minutes = divmod(remaining, 60)
    if days:
        result = count(days, "day")
        if hours:
            result += f" {hours} h" if compact_days else " " + count(hours, "hour")
        return result
    if hours:
        return f"{hours} h" + (f" {minutes} min" if minutes else "")
    return f"{minutes} min"


def symbol(value: str, *, coin: bool = False) -> str:
    value = value.strip()
    if coin:
        value = value.split("/", 1)[0].split(":", 1)[0]
    return escape(cut(value, 16))


def join_list(values: Sequence[str], *, coin: bool = False, conjunction: bool = False) -> str:
    values = list(dict.fromkeys(v.split("/", 1)[0].split(":", 1)[0] if coin else v for v in values))
    names = [escape(cut(v, 16)) for v in values]
    if len(names) > 5:
        return ", ".join(names[:3]) + f" and {len(names) - 3} more"
    if conjunction and len(names) > 1:
        return ", ".join(names[:-1]) + " and " + names[-1]
    return ", ".join(names)


HOLD_CAUSES = {
    "mismatch": "share counts don't match",
    "foreign_holding": "Alpaca holds something that isn't mine",
    "refused": "a trade didn't match my records",
    "halal_list": "halal list won't download",
    "price": "no price for {symbol} yet",
    "prices": "stock prices won't load",
    "valuation_unavailable": "a holding has no usable price",
    "alpaca": "Alpaca isn't answering",
    "other_orders": "other orders are open at Alpaca",
    "partial": "a trade only partly went through",
    "rejected": "Alpaca refused an order",
    "order_unclear": "an order at Alpaca is unclear",
    "tidied": "", "closed": "", "off": "", "paused": "",
    "unknown": "an unexpected error",
}
CRYPTO_CAUSES = {
    "crypto_keys": "crypto account keys are missing",
    "crypto_account": "crypto account is not verified",
    "mismatch": "coin records don't match Alpaca",
    "crypto_unfilled": "a crypto order did not finish",
    **{code: HOLD_CAUSES[code] for code in ("alpaca", "rejected", "order_unclear", "refused")},
    "ranking": "the coin ranking won't load",
    "coin_list": "the coin list won't load",
    "month_list": "this month's coin list isn't complete yet",
    "prices": "coin prices won't load",
    "valuation_unavailable": "a holding has no usable price",
    "history": "coin price history won't load",
    "network": "the coin data service isn't answering",
    "no_report": "there is no saved report",
    "off": "", "unknown": "an unexpected error",
}
CRYPTO_SKIP_CAUSES = {
    "paused": "buying is paused", "no_free_slot": "already 10 coins held",
    "cash": "not enough cash", "data": "no usable price data",
    "history": "less than a year of prices", "unknown": "an unexpected error",
}
HUNTING_CAUSES = {
    "mismatch": "share counts don't match",
    "ownership": "Hunting's share counts don't match its ideas",
    "stock_list": "stock list won't download", "prices": "stock prices won't load",
    "valuation_unavailable": "a holding has no usable price",
    "partial": "a sale only partly went through", "order_unclear": "an order at Alpaca is unclear",
    "alpaca": "Alpaca isn't answering", "other_orders": "other orders are open at Alpaca",
    "rejected": "Alpaca refused an order",
    "spend_cap": "the daily AI budget is used up", "api_error": "the AI service didn't answer",
    "ai_error": "the AI's answer was unusable",
    "proven_wrong": "the sign that it was wrong showed up", "deadline": "its end date arrived",
    "time_limit": "it reached the 60-day limit", "close_other": "the AI chose to end it early",
    "loss_limit": "it fell to its loss limit",
    "expected_gain_reached": "expected gain reached, not renewed", "not_listed": "not on the stock list",
    "deadline_late": "ends too late", "deadline_passed": "its end date had passed",
    "too_small": "too small to buy", "duplicate": "the same idea is already open",
    "cap_run": "the limit of {limit} per run", "cap_day": "the limit of {limit} per day",
    "rejection": "the AI's proposal was incomplete", "unknown": "an unexpected error",
}
HEALTH_CAUSES = {
    "broker": "Can't reach Alpaca", "internet": "without internet",
    "database": "can't save its records", "disk_space": "almost full: {free_gb} GB left",
    "memory": "a restart clears it", "unknown": "an unexpected error",
}
CAUSE_TABLES = {"hold": HOLD_CAUSES, "crypto": CRYPTO_CAUSES, "crypto_skip": CRYPTO_SKIP_CAUSES,
                "hunting": HUNTING_CAUSES, "health": HEALTH_CAUSES}


def cause_phrase(code: str, *, domain: str = "hold", symbol_name: str | None = None,
                 limit: int | None = None, free_gb: Number | None = None) -> str:
    table = CAUSE_TABLES.get(domain, {})
    phrase = table.get(code, "an unexpected error")
    if "{symbol}" in phrase:
        return phrase.format(symbol=symbol(symbol_name)) if symbol_name else "stock prices won't load"
    if "{limit}" in phrase:
        return phrase.format(limit=limit) if limit is not None else "the AI's proposal was incomplete"
    if "{free_gb}" in phrase:
        return phrase.format(free_gb=f"{free_gb:.1f}") if free_gb is not None else "the computer is almost full"
    if code == "foreign_holding" and symbol_name:
        phrase += f" ({symbol(symbol_name)})"
    return phrase


def legacy_cause_code(raw: str, *, domain: str = "hold") -> str:
    """Compatibility boundary only: never return any part of an unknown error."""
    text = raw.strip().lower()
    if domain == "health":
        return text if text in HEALTH_CAUSES else "unknown"
    if domain == "crypto_skip":
        if text == "paused":
            return "paused"
        if text == "no free slot":
            return "no_free_slot"
        if "insufficient cash" in text:
            return "cash"
        if text.startswith("insufficient signal history"):
            return "history"
        return "data" if any(s in text for s in ("price", "data", "history", "untradable", "missing", "unavailable")) else "unknown"
    if domain == "crypto":
        rules = (
            ("ranking", ("crypto market-value list unavailable",)),
            ("coin_list", ("spot universe unavailable", "crypto universe unavailable", "24-hour universe ticker")),
            ("month_list", ("monthly universe incomplete",)),
            ("prices", ("crypto prices unavailable", "latest prices unavailable")),
            ("history", ("crypto klines unavailable",)),
            ("off", ("crypto engine stopped", "crypto daily run cancelled", "crypto swing sleeve disabled", "sleeve ledger is not initialised")),
            ("network", ("network", "timeout", "timed out", "connection", "clientconnector", "clienterror", "dns")),
        )
    elif domain == "hunting":
        if text in HUNTING_CAUSES:
            return text
        if text in ("bad_output", "no_credentials", "refusal"):
            return "ai_error"
        if text.startswith("cap:"):
            return "cap_day" if "day" in text else "cap_run"
        rules = (
            ("mismatch", ("account reconciliation mismatch",)),
            ("ownership", ("hunt ownership mismatch",)),
            ("stock_list", ("stock list unavailable",)),
            ("prices", ("held-symbol prices unavailable", "missing exit prices")),
            ("partial", ("unfilled thesis exit", "terminal partial close retains thesis shares")),
            ("order_unclear", ("order disappeared", "cancellation unconfirmed", "broker order identity mismatch", "invalid cumulative quantity")),
            ("not_listed", ("not on the stock list", "not on stock list")),
            ("deadline_late", ("deadline exceeds maximum holding window",)),
            ("deadline_passed", ("deadline must be after today",)),
            ("too_small", ("could not be sized",)),
            ("duplicate", ("duplicate live thesis",)),
        )
    else:
        if re.fullmatch(r"'[A-Z][A-Z0-9.-]{0,15}'", raw.strip()):
            return "price"
        if re.search(r"\bledger\s+\d+(?:\.\d+)?,\s*broker\s+\d", text):
            return "mismatch"
        rules = (
            ("foreign_holding", ("unexpected broker position",)),
            ("refused", ("ledger refused real fill",)), ("halal_list", ("halal list unavailable",)),
            ("price", ("missing or invalid price for",)),
            ("prices", ("alpaca daily bars unavailable", "alpaca latest trades unavailable")),
            ("other_orders", ("other open account orders",)),
            ("partial", ("unfilled buy", "unfilled sell", "unfilled exit", "unfilled")),
            ("rejected", ("order rejected",)),
            ("order_unclear", ("order disappeared", "cancellation unconfirmed", "broker order identity mismatch", "invalid cumulative quantity")),
            ("tidied", ("previous hold orders cancelled",)),
            ("closed", ("market is closed", "market closed before order placement")),
            ("off", ("order placement paused", "hold sleeve is disabled", "sleeve ledger is not initialised")),
            ("paused", ("hold sleeve is paused",)),
            ("alpaca", ("timed out", "timeout", "broker call", "alpaca connection", "alpaca isn't answering")),
        )
    for code, patterns in rules:
        if any(pattern in text for pattern in patterns):
            return code
    return "unknown"


def legacy_cause_phrase(raw: str, *, domain: str = "hold", symbol_name: str | None = None) -> str:
    return cause_phrase(legacy_cause_code(raw, domain=domain), domain=domain, symbol_name=symbol_name)


@dataclass(frozen=True)
class Message:
    html: str
    silent: bool = True
    key: str | None = None
    kind: Literal["push", "fragment", "reply"] = "push"
    severity: Literal["ok", "warning", "alarm", "paused"] = "ok"
    metadata: dict | None = None

    @property
    def mark(self) -> str | None:
        return next((mark for mark in MARKS if self.html.startswith(mark + " ")), None)


@dataclass(frozen=True)
class Change:
    amount: Number | None
    pct: Number | None = None

    def render(self, *, words: bool = False) -> str:
        return change(self.amount, self.pct, words=words) if self.amount is not None else ""


@dataclass(frozen=True, kw_only=True)
class StrategySnapshot:
    value: Number | None
    cash: Number | None = None
    change: Change | None = None
    enabled: bool = True
    ideas_open: int | None = None
    paused: Literal["manual", "safety", "refused"] | None = None


@dataclass(frozen=True)
class SummaryExtra:
    message: Message
    priority: int = 5


@dataclass(frozen=True, kw_only=True)
class Sale:
    symbol: str
    proceeds: Number | None
    result: Change | None
    cost: Number | None = None
    days: int | None = None
    shares: Number | None = None
    original_shares: Number | None = None
    missing_nights: int = 0


@dataclass(frozen=True, kw_only=True)
class Purchase:
    symbol: str
    amount: Number | None


@dataclass(frozen=True, kw_only=True)
class DailySummaryFacts:
    now: datetime
    total: Number | None
    day_change: Change | None
    hold: StrategySnapshot
    crypto: StrategySnapshot
    hunting: StrategySnapshot
    launch_date: DateValue | None = None
    since_change: Change | None = None
    previous_summary: DateValue | None = None
    first_summary: bool = False
    us_market_closed: bool = False
    hold_close_missing: bool = False
    hold_bought_yesterday: int | None = None
    crypto_failed: bool = False
    crypto_not_run: bool = False
    crypto_no_coins: bool = False
    crypto_bought: tuple[str, ...] = ()
    crypto_sold: tuple[str, ...] = ()
    crypto_skipped: int = 0
    market_mood: str | None = None
    market_direction: str | None = None
    week: Message | None = None
    extras: tuple[SummaryExtra, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ReminderItem:
    kind: Literal["safety", "crypto", "problem", "notice"]
    strategy: Strategy = "Hold"
    at: datetime | None = None
    drop_pct: Number | None = None
    nights: int = 2
    cause_code: str = "unknown"
    resolved: bool = False
    already_reminded: bool = False
    fact_line: str = ""
    action_line: str = ""


@dataclass(frozen=True, kw_only=True)
class NeedsYouReminderFacts:
    now: datetime
    items: tuple[ReminderItem, ...]


@dataclass(frozen=True, kw_only=True)
class MonthlyStrategy:
    change: Change | None = None
    gap: Number | None = None
    cash: Number | None = None
    enabled: bool = True
    paused: Literal["manual", "safety", "refused"] | None = None
    ideas_closed: int | None = None
    profitable_ideas: int | None = None


@dataclass(frozen=True, kw_only=True)
class MonthlyReportFacts:
    now: datetime
    month: date
    total: Number | None
    change: Change | None
    hold: MonthlyStrategy
    crypto: MonthlyStrategy
    hunting: MonthlyStrategy
    yesterday: Change | None = None
    launch_date: DateValue | None = None
    rebalance_date: date | None = None
    market_closed_today: bool = False
    crypto_not_run: bool = False
    week: Message | None = None
    extras: tuple[SummaryExtra, ...] = ()


@dataclass(frozen=True, kw_only=True)
class WeeklySummaryFacts:
    change: Change
    now: datetime
    since_launch: bool = False
    earlier_snapshot: DateValue | None = None


@dataclass(frozen=True, kw_only=True)
class WeeklyStrategy:
    change: Change | None = None
    gap: Number | None = None
    enabled: bool = True
    paused: Literal["manual", "safety", "refused"] | None = None
    bought: tuple[str, ...] = ()
    sold: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class WeeklyReportFacts:
    now: datetime
    week_end: date
    total: Number | None
    change: Change | None
    hold: WeeklyStrategy
    hunting: WeeklyStrategy
    crypto: WeeklyStrategy
    launch_date: date | None = None
    hunting_report: HuntWeeklyReportFacts | None = None
    ideas_open: int | None = None
    requests_open: int = 0
    next_rebalance: date | None = None
    holidays: tuple[date, ...] = ()
    early_closes: tuple[date, ...] = ()


@dataclass(frozen=True, kw_only=True)
class RebalanceHeadsUpFacts:
    now: datetime
    rebalance_date: date
    holiday_date: date | None = None
    hold_paused: bool = False
    globally_paused: bool = False


@dataclass(frozen=True, kw_only=True)
class PausedReminderFacts:
    now: datetime
    strategy: Strategy | None
    since: DateValue | None = None
    reason: Literal["manual", "drawdown", "underperformance", "refused"] = "manual"
    days: int | None = None
    first_morning: bool = False


@dataclass(frozen=True, kw_only=True)
class CloseNotRecordedFacts:
    cause_code: str = "unknown"
    strategy: Strategy = "Hold"
    days: int = 1


@dataclass(frozen=True, kw_only=True)
class StockSplitFacts:
    symbol: str
    old_shares: Number
    new_shares: Number
    ratio_new: int
    ratio_old: int


@dataclass(frozen=True, kw_only=True)
class CryptoCoinDataMissingFacts:
    coin: str
    nights: int = 2
    held: bool = True
    data_restored: bool = False


@dataclass(frozen=True, kw_only=True)
class HoldRebalanceReportFacts:
    now: datetime
    month: date
    next_date: date | None
    hold_value: Number | None
    cash: Number | None
    sold: tuple[Sale, ...] = ()
    bought: tuple[Purchase, ...] = ()
    first_purchase: bool = False
    stock_count: int | None = None
    bought_count: int | None = None
    sold_count: int | None = None
    bought_total: Number | None = None
    sold_total: Number | None = None
    sold_result: Change | None = None
    top_up: tuple[str, ...] = ()
    trimmed: tuple[str, ...] = ()
    halal_sold: tuple[str, ...] = ()
    keep_rank: int = 40
    whole_shares: bool = True
    delayed_at: datetime | None = None
    resolved_cause: str = "halal_list"
    trading_cost: Number | None = None


@dataclass(frozen=True, kw_only=True)
class HoldRebalanceFailedFacts:
    now: datetime
    cause_code: str = "unknown"
    symbol: str | None = None
    stage: Literal["warning", "alarm", "summary"] = "warning"
    days: int = 2
    since: DateValue | None = None
    halal_check_waits: bool = False
    done_count: int | None = None
    planned_count: int | None = None
    cash: Number | None = None
    retry_at: datetime | None = None
    partial_side: Literal["buy", "sell"] | None = None
    filled_shares: Number | None = None
    requested_shares: Number | None = None


@dataclass(frozen=True, kw_only=True)
class ShareMismatch:
    symbol: str
    recorded: Number
    alpaca: Number


@dataclass(frozen=True, kw_only=True)
class HoldOfflistCheckFailedFacts:
    now: datetime
    cause_code: str = "unknown"
    symbol: str | None = None
    mismatches: tuple[ShareMismatch, ...] = ()
    hunting_blocked: bool = False
    mode: Literal["push", "missed_summary", "open_summary"] = "push"
    days: int = 2
    escalated: bool = False
    since: DateValue | None = None


@dataclass(frozen=True, kw_only=True)
class HoldRebalancePausedNoopFacts:
    now: datetime
    month: date
    since: DateValue | None = None
    stock_count: int | None = None
    reason: Literal["manual", "drawdown", "underperformance", "refused", "unknown"] = "manual"
    limit: Number | None = None
    sold: tuple[Sale, ...] = ()
    sold_total: Number | None = None
    sold_result: Change | None = None
    keep_rank: int = 40
    globally_paused: bool = False
    halal_sold: tuple[str, ...] = ()
    trimmed: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class GlobalPauseSkippedRebalanceFacts:
    month: date
    stock_count: int | None
    halal_sales_continue: bool = True


@dataclass(frozen=True, kw_only=True)
class HoldOfflistExitFacts:
    now: datetime
    sales: tuple[Sale, ...]
    proceeds: Number | None = None
    result: Change | None = None
    next_date: date | None = None
    partial: bool = False
    completed_remainder: bool = False
    remaining_shares: Number | None = None
    retry_at: datetime | None = None
    globally_paused: bool = False
    earlier_sale_during_pause: bool = False


@dataclass(frozen=True, kw_only=True)
class LedgerRefusedFillFacts:
    strategy: Strategy
    side: Literal["buy", "sell"]
    symbol: str
    shares: Number | None
    amount: Number | None
    reason: Literal["cash", "shares", "reused", "unknown"] = "unknown"


@dataclass(frozen=True, kw_only=True)
class HalalListStaleFacts:
    now: datetime
    age_days: int
    limit_date: DateValue | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, kw_only=True)
class SleeveAutoPausedFacts:
    strategy: Strategy
    rule: Literal["drawdown", "underperformance", "comparison_missing", "valuation_missing"]
    now: datetime
    value: Number | None = None
    high: Number | None = None
    limit: Number | None = None
    drop_pct: Number | None = None
    gap: Number | None = None
    own_pct: Number | None = None
    market_pct: Number | None = None
    start_date: DateValue | None = None  # Latest lagging-rule restart, otherwise launch.
    holdings: int | None = None
    valuation_days: int | None = None
    symbols: tuple[str, ...] = ()
    fixed_list: bool = False


@dataclass(frozen=True, kw_only=True)
class SafetyEarlyWarningFacts:
    strategy: Strategy
    rule: Literal["drawdown", "underperformance"]
    now: datetime
    value: Number | None = None
    high: Number | None = None
    limit: Number | None = None
    drop_pct: Number | None = None
    gap: Number | None = None
    own_pct: Number | None = None
    market_pct: Number | None = None
    start_date: DateValue | None = None  # Same comparison period as the safety pause.
    check_start: DateValue | None = None
    summary: bool = False
    fixed_list: bool = False


@dataclass(frozen=True, kw_only=True)
class CryptoDailyRunFacts:
    now: datetime
    value: Number | None
    coins_held: int | None
    sales: tuple[Sale, ...] = ()
    purchases: tuple[Purchase, ...] = ()
    max_coins: int = 10
    purchase_total: Number | None = None
    late_at: datetime | None = None
    stopped: bool = False
    cause_code: str = "prices"
    entry_mode: Literal["top_coins", "fixed_list"] = "top_coins"


@dataclass(frozen=True, kw_only=True)
class CryptoDailyRunFailedFacts:
    nights: int
    cause_code: str = "unknown"
    value: Number | None = None
    coins_held: int | None = None
    recovered: bool = False
    mismatch_coins: tuple[str, ...] = ()
    foreign_orders: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class CryptoMonthlyCoinListFacts:
    month: date
    members: tuple[str, ...]
    previous_members: tuple[str, ...] | None = None
    held: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class CryptoFixedCoinListFacts:
    coins: tuple[str, ...]
    change_id: str


@dataclass(frozen=True, kw_only=True)
class CryptoUniverseGuardWarningFacts:
    coin: str
    month: date


@dataclass(frozen=True, kw_only=True)
class LaunchAnnouncementFacts:
    total: Number | None = None
    hold_money: Number | None = None
    crypto_money: Number | None = None
    hunting_money: Number | None = None
    hunting_enabled: bool = False
    holdings: int = 25
    old_stocks: int = 0
    stage: Literal["launched", "warning", "alarm"] = "launched"
    cause_code: Literal["old_stocks", "old_orders", "alpaca", "unknown"] = "unknown"


@dataclass(frozen=True, kw_only=True)
class BotRestartedFacts:
    now: datetime
    kind: Literal["first", "restart", "late", "missed", "pending", "unexpected", "stop", "paused", "pause_unknown", "loop"] = "restart"
    downtime: timedelta | None = None
    job: Literal["crypto", "halal", "rebalance", "close", "summary"] = "crypto"
    ran_at: datetime | None = None
    pause_at: datetime | None = None
    restart_count: int = 3
    next_job_at: datetime | None = None
    no_jobs_due: bool = False
    missed_at: datetime | None = None


@dataclass(frozen=True, kw_only=True)
class BotStuckFacts:
    minutes: int = 45
    crypto_since: datetime | None = None
    recovered: bool = False


@dataclass(frozen=True, kw_only=True)
class HealthCheckAlertFacts:
    check: Literal["broker", "internet", "database", "disk_space", "memory"]
    minutes: int = 15
    recovered: bool = False
    market_open: bool = True
    free_gb: Number | None = None
    late_job: Literal["crypto", "halal", "rebalance", "close", "summary"] | None = None
    no_jobs_due: bool = False
    ran_at: datetime | None = None


@dataclass(frozen=True, kw_only=True)
class GlobalPauseResumePushFacts:
    now: datetime
    paused: bool
    changed: bool = True
    source: Literal["dashboard", "telegram"] = "dashboard"
    hunting_enabled: bool = False
    halal_sales_continue: bool = True
    pause_persistent: bool = True
    next_halal: datetime | None = None
    next_crypto: datetime | None = None


@dataclass(frozen=True, kw_only=True)
class PauseClearedByRestartFacts:
    now: datetime
    pause_at: datetime
    restored: bool = False


@dataclass(frozen=True, kw_only=True)
class ProblemFixedFacts:
    problem_key: str
    kind: Literal["mismatch", "halal", "crypto", "halal_list", "stock_list", "prices", "alpaca", "orders", "refused", "close", "stuck", "records", "unknown"]
    announced: bool = True
    was_alarm: bool = False
    receipt_follows: bool = False
    duration: timedelta | None = None
    ran_at: datetime | None = None
    late_by: timedelta | None = None
    nights: int = 2
    nothing_to_sell: bool = True
    strategy: Strategy = "Hold"


def _fragment(text: str = "", severity: Literal["ok", "warning", "alarm", "paused"] = "ok") -> Message:
    return Message("\n".join(_bounded(line, 75) for line in text.splitlines()), kind="fragment", severity=severity)


def _visible(text: str) -> str:
    return unescape(text)


def _bounded(text: str, limit: int) -> str:
    plain = _visible(text)
    if len(plain) > limit:
        # Only the final slash can begin the command tail. A backwards scan avoids
        # retrying a greedy regex at every slash in an analyst's summary.
        start = plain.rfind("/")
        if 0 <= start < len(plain) - 1 and plain[start + 1] in "abcdefghijklmnopqrstuvwxyz_0123456789":
            if plain[max(0, start - 3):start] == " · ":
                start -= 3
            tail = plain[start:]
            if len(tail) < limit:
                return escape(cut(plain[:start], limit - len(tail)) + tail)
    return escape(cut(plain, limit))


def _push(mark: str, title: str, lines: Sequence[str], key: str, *, silent: bool | None = None,
          body_limit: int = 90, title_limit: int = 60) -> Message:
    # All callers pass independently escaped dynamic values, never finished HTML.
    # A pathological symbol can be long; cut only before (re-)escaping so entities survive.
    title = escape(cut(_visible(title), title_limit))
    body = [line for line in lines if line]
    if len(body) > 7:
        raise ValueError("A push cannot exceed eight lines")
    body = [_bounded(line, body_limit) for line in body]
    html = f"{mark} <b>{title}</b>" + ("\n" + "\n".join(body) if body else "")
    level = {"✅": "ok", "⚠️": "warning", "🚨": "alarm", "⏸️": "paused"}[mark]
    return Message(html, mark != "🚨" if silent is None else silent, key, severity=level)


def _date_key(now: datetime, zone: ZoneInfo = RIYADH) -> str:
    return _aware(now).astimezone(zone).date().isoformat()


def _instant_key(now: datetime) -> str:
    return _aware(now).astimezone(UTC).isoformat()


def _month_key(day: date) -> str:
    return day.strftime("%Y-%m")


def _strategy(value: Strategy) -> str:
    if value not in ("Hold", "Crypto", "Hunting"):
        raise ValueError("Unknown strategy")
    return value


def _resume(value: Strategy) -> str:
    return f"/resume_{_strategy(value).lower()}"


def _join(parts: Sequence[str | None]) -> str:
    return " · ".join(p for p in parts if p)


def _has_money(value: Number | None) -> bool:
    return value is not None and bool(money(value))


def _amount(value: Number | None, prefix: str = "", suffix: str = "") -> str:
    return prefix + money(value) + suffix if _has_money(value) else ""


def _value(label: str, value: Number | None) -> str:
    return _amount(value, label + " ")


def _result(sales: Sequence[Sale]) -> Change | None:
    if not sales or any(s.result is None or s.result.amount is None for s in sales):
        return None
    total = sum((_decimal(s.result.amount) for s in sales), Decimal(0))
    costs = [s.cost for s in sales]
    if all(c is not None for c in costs) and sum(_decimal(c) for c in costs):
        return Change(total, total / sum(_decimal(c) for c in costs) * 100)
    return Change(total, sales[0].result.pct if len(sales) == 1 else None)


def _total(values: Sequence[Number | None]) -> Number | None:
    return sum((_decimal(v) for v in values), Decimal(0)) if values and all(v is not None for v in values) else None


def _cause_title(prefix: str, cause: str) -> tuple[str, list[str]]:
    title = f"{prefix}: {cause}"
    return (title, []) if len(_visible(title)) <= 60 else (prefix, [f"Why: {cause}."])


def _summary_message(title: str, primary: list[str], context: list[str], extras: Sequence[SummaryExtra],
                     key: str, *, max_extras: int = 2, force_warning: bool = False, force_alarm: bool = False) -> Message:
    inbox = [extra.message.html for extra in extras
             if (extra.message.metadata or {}).get("owner_requests") and extra.message.html]
    if inbox:
        primary = inbox + primary
        extras = [extra for extra in extras if not (extra.message.metadata or {}).get("owner_requests")]
    ranked = sorted((extra for extra in extras if extra.message.html), key=lambda extra: extra.priority)
    alarm = force_alarm or any(extra.message.severity == "alarm" for extra in ranked)
    warning = force_warning or any(extra.message.severity == "warning" for extra in ranked)
    mark = "🚨" if alarm else "⚠️" if warning else "✅"
    # Preserve the holdings and the highest-priority problems; period context is expendable.
    ending = (["Your stocks, coins and cash are still yours.",
               "Details and next steps: /health" if alarm else NOTHING_LINE]
              if mark in ("⚠️", "🚨") else [])
    extra_lines = [line for extra in ranked for line in extra.message.html.splitlines()]
    visible = extra_lines[:max_extras]
    omitted = len(extra_lines) - len(visible)
    while len(primary) + len(context) + len(visible) + bool(omitted) + len(ending) > 7:
        if context:
            context.pop()
        elif visible:
            visible.pop()
            omitted += 1
        else:
            break
    lines = primary + context + visible
    if omitted:
        lines.append(f"+{omitted} more: /health")
    lines += ending
    lines = [_bounded(line, 75) for line in lines]
    return _push(mark, title, lines, key, silent=True)


def daily_summary(f: DailySummaryFacts) -> Message:
    """6.1 — one saved morning snapshot; changes already cover the stated period."""
    period = "since launch" if f.first_summary else "since yesterday"
    if f.previous_summary is not None and not f.first_summary and (_local_date(f.now) - _local_date(f.previous_summary)).days != 1:
        period = "since " + format_date(f.previous_summary, now=f.now)
    title = _join([_value("Total", f.total),
                   f"{f.day_change.render(words=True)} {period}" if f.day_change and f.day_change.amount is not None else None])
    title = title or "Morning update"
    hold_day = ("US market was closed" if f.us_market_closed else
                "yesterday's close wasn't saved" if f.hold_close_missing else
                f.hold.change.render() if f.hold.change else "")
    hold_note = f"{count(f.hold_bought_yesterday, 'stock')} bought yesterday" if f.hold_bought_yesterday else ""
    primary = [_join([_value("Hold", f.hold.value) or ("Hold" if hold_day or hold_note else ""), hold_day, hold_note])]
    if f.crypto_failed:
        crypto_day, trades = "didn't run last night", ""
    elif f.crypto_not_run:
        crypto_day, trades = "last night's check hasn't run yet", ""
    else:
        crypto_day = f.crypto.change.render() if f.crypto.change else ""
        if f.crypto_skipped:
            trades = f"paused, skipped {count(f.crypto_skipped, 'purchase')}"
        elif f.crypto_no_coins:
            trades = "no coins yet"
        elif f.crypto_sold or f.crypto_bought:
            use_counts = len(f.crypto_sold) + len(f.crypto_bought) > 3
            parts = []
            for verb, names in (("sold", f.crypto_sold), ("bought", f.crypto_bought)):
                if names:
                    parts.append(f"{verb} {len(names) if use_counts else join_list(names, coin=True)}")
            trades = ", ".join(parts)
        else:
            trades = "no trades"
    primary.append(_join([_value("Crypto", f.crypto.value) or ("Crypto" if crypto_day or trades else ""), crypto_day, trades]))
    if not f.hunting.enabled:
        primary.append(_join(["Hunting off", _amount(f.hunting.cash, suffix=" in cash")]))
    else:
        primary.append(_join([_value("Hunting", f.hunting.value) or "Hunting", f.hunting.change.render() if f.hunting.change else "",
                              count(f.hunting.ideas_open, "idea") + " open" if f.hunting.ideas_open is not None else ""]))
    context = []
    if not f.first_summary and f.launch_date is not None and f.since_change and f.since_change.amount is not None:
        context.append(f"Since {format_date(f.launch_date, now=f.now, weekday=False)}: {f.since_change.render()}")
    if f.hunting.enabled:
        mood = {
            "calm": "Market mood: calm",
            "mixed": "Market mood: mixed",
            "nervous": "Market mood: nervous",
        }.get(f.market_mood) if isinstance(f.market_mood, str) else None
        direction = {
            "up": "AI expects a rise over 5 trading days",
            "flat": "AI sees no clear direction",
            "down": "AI expects a fall over 5 trading days",
        }.get(f.market_direction) if isinstance(f.market_direction, str) else None
        if mood:
            context.append(_join([mood, direction]))
        elif direction:
            context.append("Market: " + direction)
    if _local_date(f.now).weekday() == 5 and f.week and f.week.html:
        context.append(f.week.html)
    return _summary_message(title, [x for x in primary if x], context, f.extras,
                            "daily:" + _date_key(f.now), force_warning=f.crypto_failed or f.hold_close_missing or any(snapshot.paused == "safety" for snapshot in (f.hold, f.crypto, f.hunting)),
                            force_alarm=any(snapshot.paused == "refused" for snapshot in (f.hold, f.crypto, f.hunting)))


def needs_you_reminder(f: NeedsYouReminderFacts) -> Message:
    items = [item for item in f.items if not item.resolved and not item.already_reminded]
    if not items:
        return _fragment()
    lines = []
    for item in items[:3]:
        if item.kind == "safety":
            when = f" at {format_time(item.at)}" if item.at else ""
            drop = f": down {percent(item.drop_pct)} from its high" if item.drop_pct is not None else ""
            lines += [f"{_strategy(item.strategy)} paused itself{when}{drop}.",
                      f"To restart buying: {_resume(item.strategy)} · or leave it paused."]
        elif item.kind == "crypto":
            lines += [f"Crypto hasn't run for {count(item.nights, 'night')}: {cause_phrase(item.cause_code, domain='crypto')}.", FIX_LINE]
        elif item.kind == "notice":
            # The centre supplies the accepted template's answer and action, never
            # raw errors; escaping again is safe because these are plain facts.
            lines += [escape(item.fact_line), escape(item.action_line)]
        else:
            lines += [f"Stock trading stopped: {cause_phrase(item.cause_code)}.", FIX_LINE]
    if len(items) > 3:
        lines.append(f"+{len(items) - 3} more: /health")
    title = f"{count(len(items), 'thing')} {'needs' if len(items) == 1 else 'need'} you since last night"
    return _push("🚨", title, lines, "remind:" + _date_key(f.now))


def _monthly_strategy(name: Strategy, facts: MonthlyStrategy) -> str:
    if name == "Hunting" and not facts.enabled:
        return _join(["Hunting off", _amount(facts.cash, suffix=" in cash")])
    parts = [f"{name} {facts.change.render()}" if facts.change and facts.change.amount is not None else name]
    if facts.paused:
        reason = {"manual": "you", "safety": "its safety rule", "refused": "a trade that didn't match my records"}[facts.paused]
        parts += [f"paused by {reason}", _resume(name) if facts.paused != "refused" else "/health"]
    elif facts.gap is not None:
        parts.append(comparison(facts.gap, _market(name)))
    elif name == "Hunting" and facts.ideas_closed is not None:
        details = f"{count(facts.ideas_closed, 'idea')} closed"
        if facts.profitable_ideas is not None:
            details += f", {facts.profitable_ideas} with a profit"
        parts.append(details)
    return _join(parts)


def monthly_report(f: MonthlyReportFacts) -> Message:
    month = f.month.strftime("%B")
    headline = f"{month}: {f.change.render(words=True)}" if f.change and f.change.amount is not None else month
    headline = _join([headline, _value("total", f.total)])
    primary = [_monthly_strategy(name, facts) for name, facts in (("Hold", f.hold), ("Crypto", f.crypto), ("Hunting", f.hunting))]
    if f.crypto_not_run:
        primary[1] = _join([primary[1], "last night's check hasn't run yet"])
    context = []
    if f.launch_date:
        context.append(f"Counted from the launch on {format_date(f.launch_date, now=f.now)}.")
    if f.yesterday and f.yesterday.amount is not None:
        context.append(f"Yesterday: {f.yesterday.render()}")
    if _local_date(f.now).weekday() == 5 and f.week and f.week.html:
        context.append(f.week.html)
    rebalance = ""
    if f.rebalance_date:
        if f.market_closed_today:
            rebalance = f"Monthly rebalance: {format_date(f.rebalance_date, now=f.now)} {ny_time(f.rebalance_date)} (US market is closed today)"
        else:
            rebalance = f"Today {ny_time(f.rebalance_date)}: monthly rebalance"
    # Rebalance is useful forward information; include it before other optional extras.
    extras = list(f.extras)
    if rebalance:
        extras.append(SummaryExtra(_fragment(rebalance), 4))
    return _summary_message(headline, [x for x in primary if x], context, extras,
                            "month:" + _month_key(f.month), max_extras=2 if rebalance else 1,
                            force_warning=any(x.paused for x in (f.hold, f.crypto, f.hunting)))


def weekly_summary(f: WeeklySummaryFacts) -> Message:
    prefix = "This week (since launch)" if f.since_launch else "This week"
    if f.earlier_snapshot is not None:
        prefix = "Since " + format_date(f.earlier_snapshot, now=f.now)
    return _fragment(f"{prefix}: {f.change.render()}" if f.change.amount is not None else "")


def _weekly_strategy(name: Strategy, facts: WeeklyStrategy) -> str:
    result = (facts.change.render() if facts.change and facts.change.amount is not None
              else "figures not saved for the full week")
    markets = {"Hold": "the halal list", "Hunting": "the S&P 500", "Crypto": "holding Bitcoin"}
    parts = [f"{name} {result}", comparison(facts.gap, markets[name])
             if facts.gap is not None else "no comparison yet"]
    if facts.paused:
        parts.append({"manual": "paused by you", "safety": "paused by its safety rule",
                      "refused": "paused after a trade didn't match my records"}[facts.paused])
    return _join(parts)


def _weekly_trades(name: Strategy, facts: WeeklyStrategy, *, names: bool = True) -> str:
    if not facts.bought and not facts.sold:
        return f"{name} trades: no trades"
    parts = []
    for values, singular in ((facts.bought, "buy"), (facts.sold, "sell")):
        text = count(len(values), singular) if values else f"no {singular}s"
        if values and names:
            # Repeated executions count as trades, but each symbol is named once.
            shown = tuple(dict.fromkeys(values))[:3]
            text += " (" + join_list(shown, coin=name == "Crypto") + ")"
        parts.append(text)
    return f"{name} trades: " + "; ".join(parts)


def weekly_report(f: WeeklyReportFacts) -> Message:
    """One saved-close report, bounded by dropping whole optional facts."""
    prefix = "This week"
    if f.launch_date is not None:
        prefix += " since launch on " + format_date(f.launch_date, now=f.now, weekday=False)
    result = (f.change.render(words=True) if f.change and f.change.amount is not None
              else "figures not saved for the full week")
    title = f"{prefix}: {result}"
    title += " · total " + (money(f.total) or "$0" if f.total is not None else "not saved")
    strategies = [(name, facts) for name, facts in
                  (("Hold", f.hold), ("Hunting", f.hunting), ("Crypto", f.crypto)) if facts.enabled]
    alarm = any(facts.paused == "refused" for _, facts in strategies)
    warning = any(facts.paused or facts.change is None or facts.change.amount is None
                  for _, facts in strategies) or (f.hunting.enabled and f.hunting_report is None)
    mark = "🚨" if alarm else "⚠️" if warning else "✅"
    # Priority zero is never removed: the total, strategy results and owner action.
    # Larger priorities yield first; alternatives remove names, never part of a number.
    lines: list[tuple[int, str, str | None]] = [(0, f"{mark} <b>{escape(title)}</b>", None)]
    lines.extend((0, _weekly_strategy(name, facts), None) for name, facts in strategies)
    lines.extend((1, _weekly_trades(name, facts), _weekly_trades(name, facts, names=False))
                 for name, facts in strategies)
    if f.hunting.enabled:
        report = f.hunting_report
        if report is None:
            lines.append((1, "Hunting report: not ready yet", None))
        else:
            closed = report.closed_count if report.closed_count is not None else len(report.closed_results)
            activity = f"Hunting ideas: {report.opened} opened · {closed} closed"
            results = " (" + ", ".join(percent(pct, signed=True) for pct in report.closed_results) + ")" if report.closed_results else ""
            open_now = f" · {f.ideas_open} open now" if f.ideas_open is not None else ""
            lines.append((1, activity + results + open_now, activity + open_now + " · results: /hunting" if results else None))
            if report.open_pct is not None:
                text = "Open ideas: " + percent(report.open_pct, signed=True) + " so far"
                if _has_money(report.open_amount):
                    stocks = join_list(report.open_symbols) if len(report.open_symbols) <= 3 else count(len(set(report.open_symbols)), "stock")
                    text += " (" + money(report.open_amount) + (" in " + stocks if stocks else "") + ")"
                lines.append((4, text, None))
            if report.closed_total == 0:
                lines.append((5, "No idea has been closed yet.", None))
            elif report.closed_total and report.analyst_test_summary:
                lines.append((5, escape(report.analyst_test_summary), None))
            elif report.closed_total is not None and report.beat_count is not None:
                lines.append((5, f"So far {report.beat_count} of {report.closed_total} closed ideas beat the S&amp;P 500.", None))
            analyst = count(report.ai_runs, "run") if report.ai_runs is not None else "runs not saved"
            cost = (money(report.ai_cost, ai_cost=True) or "$0.00") if report.ai_cost is not None else "cost not saved"
            lines.append((1, f"Analyst: {analyst} · {cost}", None))
            rises = sorted((move for move in report.moves
                            if move.reason not in ("hold", "hunting") and _decimal(move.pct) > 0),
                           key=lambda move: _decimal(move.pct), reverse=True)[:2]
            if (report.ai_runs or 0) >= 2 and rises:
                text = "Biggest rises it did not own: " + ", ".join(
                    f"{symbol(move.symbol)} {percent(move.pct, signed=True)}" for move in rises)
                lines.append((6, text, None))
    if f.requests_open:
        lines.append((0, requests_summary(f.requests_open).html, None))
    upcoming = []
    if f.hold.enabled and f.next_rebalance is not None:
        upcoming.append("Hold monthly rebalance " + format_date(f.next_rebalance, now=f.now))
    upcoming.extend("US market closed " + format_date(day, now=f.now) for day in f.holidays)
    upcoming.extend("US market closes early " + format_date(day, now=f.now) for day in f.early_closes)
    if upcoming:
        lines.append((3, "Next week: " + "; ".join(upcoming), None))
    rendered = [text for _, text, _ in lines]
    trim_order = sorted(range(len(lines)), key=lambda i: lines[i][0], reverse=True)
    for index in trim_order:
        if len("\n".join(text for text in rendered if text)) <= 1200:
            break
        if lines[index][0] > 1:
            rendered[index] = ""
    for index in trim_order:
        if len("\n".join(text for text in rendered if text)) <= 1200:
            break
        if lines[index][2] is not None:
            rendered[index] = lines[index][2]
    for index in reversed(trim_order):
        if len("\n".join(text for text in rendered if text)) <= 1200:
            break
        if lines[index][0]:
            rendered[index] = ""
    return Message("\n".join(text for text in rendered if text), silent=True,
                   key=f"week:{f.week_end.isoformat()}", severity="alarm" if alarm else "warning" if warning else "ok")


def rebalance_heads_up(f: RebalanceHeadsUpFacts) -> Message:
    if f.holiday_date is not None and _local_date(f.now) == f.holiday_date and f.holiday_date.day == 1 and f.holiday_date.weekday() < 5:
        return _fragment(f"Monthly rebalance moves to {format_date(f.rebalance_date, now=f.now)} (US holiday on {format_date(f.holiday_date, now=f.now)})")
    delta = (f.rebalance_date - _local_date(f.now)).days
    if delta not in (0, 1):
        return _fragment()
    when = "Today" if delta == 0 else "Tomorrow"
    if f.globally_paused:
        return _fragment(f"{when}'s monthly rebalance will wait: all buying is paused · /resume")
    text = f"{when} {ny_time(f.rebalance_date)}: "
    text += "rebalance sells only, Hold is paused · /resume_hold" if f.hold_paused else "monthly rebalance"
    return _fragment(text)


def paused_reminder(f: PausedReminderFacts) -> Message:
    name = _strategy(f.strategy) if f.strategy else "All buying"
    command = _resume(f.strategy) if f.strategy else "/resume"
    since = f" since {format_date(f.since, now=f.now)}" if f.since is not None else ""
    day = f" (day {f.days})" if f.days is not None else ""
    if f.reason == "manual":
        return _fragment(f"{name} is paused by you{since} · {command}")
    if f.reason in ("drawdown", "underperformance"):
        return _fragment(f"{name} is paused by its safety rule{day} · {command}",
                         "alarm" if f.first_morning and f.since is not None else "warning")
    return _fragment(f"{name} is paused after a trade didn't match my records{day} · /health", "alarm")


def close_not_recorded(f: CloseNotRecordedFacts) -> Message:
    name = _strategy(f.strategy)
    if f.days < 1:
        return _fragment()
    if f.days == 1:
        return _fragment(f"Yesterday's {name} close wasn't saved · tonight's close covers both days", "warning")
    return _push("🚨", f"{name}'s closing value wasn't saved for {count(f.days, 'day')}",
                 [f"Stock prices didn't load after the US close, so the safety rule can't check {name}." if f.cause_code == "prices" else f"The closing value wasn't saved, so the safety rule can't check {name}.",
                  "Your stocks are untouched.", FIX_LINE], f"close:{name.lower()}")


def stock_split(f: StockSplitFacts) -> Message:
    action = "split" if f.ratio_new >= f.ratio_old else "merged shares"
    return _fragment(f"{symbol(f.symbol)} {action} {f.ratio_new}-for-{f.ratio_old}: you now have {shares(f.new_shares)}, not {share_number(f.old_shares)} · same value")


def crypto_coin_data_missing(f: CryptoCoinDataMissingFacts) -> Message:
    if not f.held or f.data_restored or f.nights < 2:
        return _fragment()
    return _fragment(f"No price data for {symbol(f.coin, coin=True)} for {count(f.nights, 'night')} · sold tonight if still missing")


def _next_rebalance(day: date | None, now: datetime, *, details: bool = False) -> str:
    if day is None:
        return "Details: /trades" if details else ""
    result = f"Next rebalance: {format_date(day, now=now)}, {ny_time(day)}"
    return result + (" · details: /trades" if details else "")


def _hold_value(value: Number | None, cash: Number | None, *, first: bool = False) -> str:
    return _join([_value("Hold is now worth", value),
                  _amount(cash, suffix=" left in cash" if first else " in cash")])


def _sale_line(sales: Sequence[Sale], *, conjunction: bool = False, total: Number | None = None, result: Change | None = None) -> str:
    names = join_list([s.symbol for s in sales], conjunction=conjunction)
    total = total if total is not None else _total([s.proceeds for s in sales])
    result = result if result is not None else _result(sales)
    return _join([f"Sold {names}" + (f" for {money(total)}" if _has_money(total) else ""),
                  f"{result.render()} vs what they cost" if result is not None and result.amount is not None else ""])


def _sale_reason(n: int, keep_rank: int) -> str:
    return f"Why: {'it' if n == 1 else 'they'} dropped out of the top {keep_rank} picks."


def _resize(top_up: Sequence[str], trimmed: Sequence[str]) -> str:
    parts = []
    if top_up:
        parts.append(f"Topped up {join_list(top_up, conjunction=True)} ({'it had' if len(top_up) == 1 else 'they had'} shrunk)")
    if trimmed:
        text = f"trimmed {join_list(trimmed, conjunction=True)} ({'it had' if len(trimmed) == 1 else 'they had'} grown)"
        parts.append(text if parts else text.capitalize())
    return _join(parts)


RESOLVED_CAUSES = {"halal_list": "the halal list loaded", "price": "stock prices loaded", "prices": "stock prices loaded",
                   "alpaca": "Alpaca answered again", "other_orders": "the other orders cleared",
                   "order_unclear": "the order was checked", "partial": "the remaining trades went through",
                   "unknown": "the problem cleared"}


def hold_rebalance_report(f: HoldRebalanceReportFacts) -> Message:
    sold = f.sold_count if f.sold_count is not None else len(f.sold)
    bought = f.bought_count if f.bought_count is not None else len(f.bought)
    bought_total = f.bought_total if f.bought_total is not None else _total([p.amount for p in f.bought])
    key = "hold:rebalance:" + _month_key(f.month)
    if f.first_purchase:
        title = f"Bought {count(bought, 'halal stock')}" + (f" for {money(bought_total)}" if _has_money(bought_total) else "")
        lines = [_hold_value(f.hold_value, f.cash, first=True)]
        if f.whole_shares and f.cash is not None and f.hold_value is not None and _decimal(f.cash) > _decimal(f.hold_value) * Decimal("0.02"):
            lines.append("Cash is left because only whole shares were bought.")
        if f.delayed_at:
            lines.append(f"Done at {format_time(f.delayed_at)} after a delay: {RESOLVED_CAUSES.get(f.resolved_cause, RESOLVED_CAUSES['unknown'])}.")
        lines += [_next_rebalance(f.next_date, f.now), f"All {bought}: /trades"]
        return _push("✅", title, lines, key)
    resized = len(set(f.top_up) | set(f.trimmed))
    if not sold and not bought and not resized:
        stays = f"All {count(f.stock_count, 'stock')} stay" if f.stock_count is not None else ""
        return _push("✅", "Monthly rebalance: no changes needed",
                     [_join([stays, _value("Hold is worth", f.hold_value)]), _next_rebalance(f.next_date, f.now)], key)
    if sold and bought:
        title = f"Monthly rebalance: {count(sold, 'stock')} sold, {bought} bought"
    elif sold:
        title = f"Monthly rebalance: {count(sold, 'stock')} sold"
    elif bought:
        title = f"Monthly rebalance: {count(bought, 'stock')} bought"
    else:
        title = f"Monthly rebalance: {count(resized, 'stock')} resized"
    lines = []
    if sold:
        if f.halal_sold:
            total = f.sold_total if f.sold_total is not None else _total([sale.proceeds for sale in f.sold])
            result = f.sold_result if f.sold_result is not None else _result(f.sold)
            lines.append(_join([
                f"Sold {count(sold, 'stock')}" + _amount(total, " for "),
                f"{result.render()} vs what they cost" if result and result.amount is not None else "",
            ]))
            dropped = [sale.symbol for sale in f.sold if sale.symbol not in f.halal_sold]
            if dropped:
                lines.append(f"Why: {join_list(dropped)} dropped out of the top {f.keep_rank} picks.")
        else:
            lines.append(_sale_line(f.sold, total=f.sold_total, result=f.sold_result))
            if f.sold:
                lines.append(_sale_reason(len(f.sold), f.keep_rank))
    if bought:
        lines.append(f"Bought {join_list([p.symbol for p in f.bought])}" + (f" for {money(bought_total)}" if _has_money(bought_total) else ""))
    if f.halal_sold:
        lines.append(f"Sold {join_list(f.halal_sold)}: {'it' if len(f.halal_sold) == 1 else 'they'} left the halal list.")
    tail = [_hold_value(f.hold_value, f.cash), _next_rebalance(f.next_date, f.now, details=True)]
    if f.delayed_at:
        tail.insert(0, f"Done at {format_time(f.delayed_at)} after a delay: {RESOLVED_CAUSES.get(f.resolved_cause, RESOLVED_CAUSES['unknown'])}.")
    optional = [_resize(f.top_up, f.trimmed)]
    if f.trading_cost is not None and f.hold_value is not None and f.trading_cost > 0 and _decimal(f.trading_cost) >= _decimal(f.hold_value) * Decimal("0.001"):
        optional.append(f"Trading cost: {money(f.trading_cost)} (the gap between buying and selling prices)")
    optional = [x for x in optional if x]
    room = max(0, 7 - len(lines) - len([x for x in tail if x]))
    return _push("✅", title, lines + optional[:room] + tail, key)


def hold_rebalance_failed(f: HoldRebalanceFailedFacts) -> Message:
    cause = cause_phrase(f.cause_code, symbol_name=f.symbol)
    if not cause:
        return _fragment()
    key = f"problem:hold:{f.cause_code if f.cause_code in HOLD_CAUSES else 'unknown'}"
    if f.cause_code in ("mismatch", "foreign_holding", "refused"):
        return hold_offlist_check_failed(HoldOfflistCheckFailedFacts(now=f.now, cause_code=f.cause_code, symbol=f.symbol))
    if f.stage == "summary":
        return _fragment(f"Rebalance not done yet: {cause} · next try {ny_time(_aware(f.now).astimezone(NEW_YORK).date())}", "warning")
    if f.stage == "alarm":
        if f.cause_code == "partial":
            title = f"Hold still has an unfinished trade after {count(f.days, 'day')}"
            if f.partial_side == "sell":
                if f.filled_shares is not None and f.requested_shares is not None:
                    remaining = max(_decimal(f.requested_shares) - _decimal(f.filled_shares), Decimal(0))
                    detail = f"Sold {share_number(f.filled_shares)} of {shares(f.requested_shares)}; {shares(remaining)} are still held."
                else:
                    detail = "The sale has not finished; the remaining shares are still held."
            elif f.done_count and f.planned_count:
                detail = f"Shares were bought in {f.done_count} of {count(f.planned_count, 'planned stock')}."
            else:
                detail = "An order has not finished; I stopped further trading to be safe."
            return _push("🚨", title, [detail, "Your remaining shares and cash are safe.", FIX_LINE], key)
        if f.cause_code == "other_orders":
            title = "Rebalance blocked for 2 hours: an order I didn't place"
            lines = [f"Alpaca still has an open {symbol(f.symbol)} order that isn't mine." if f.symbol else "Alpaca still has an open order that isn't mine.",
                     "Nothing was bought or sold · your money is untouched.",
                     "To fix: cancel it in the Alpaca app, or paste this message into Claude."]
        else:
            title, lines = _cause_title(f"Hold blocked for {count(f.days, 'day')}", cause)
            since = " since " + format_date(f.since, now=f.now) if f.since is not None else ""
            lines += [f"No halal check and no rebalance{since}. Your stocks are untouched.", FIX_LINE]
        return _push("🚨", title, lines, key)
    if f.cause_code == "partial" and f.partial_side == "sell":
        title = "Rebalance half done: " + (f"{symbol(f.symbol)} sale partly filled" if f.symbol else "a sale partly filled")
        if f.filled_shares is not None and f.requested_shares is not None:
            remaining = max(_decimal(f.requested_shares) - _decimal(f.filled_shares), Decimal(0))
            detail = f"Sold {share_number(f.filled_shares)} of {shares(f.requested_shares)}; {shares(remaining)} are still held."
        else:
            detail = "Some shares were sold; the remaining shares are still held."
        cash = f"{money(f.cash)} is still in cash. Nothing is lost." if _has_money(f.cash) else "Your remaining shares and cash are safe."
        retry = format_time(f.retry_at, scheduled=True) if f.retry_at else "the next try"
        return _push("⚠️", title, [detail, cash, f"I finish the rest at {retry}. Nothing for you to do."], key)
    if f.cause_code == "partial" and f.done_count is not None and f.planned_count:
        title = f"Rebalance half done: {f.done_count} of {count(f.planned_count, 'stock')} bought"
        order = f"A {symbol(f.symbol)} order" if f.symbol else "An order"
        lines = [f"{order} only partly went through, so I stopped to be safe.",
                 f"{money(f.cash)} is still in cash. Nothing is lost." if _has_money(f.cash) else "Your shares and remaining cash are safe."]
        retry = format_time(f.retry_at, scheduled=True) if f.retry_at else "the next try"
        lines.append(f"I finish the rest at {retry}. Nothing for you to do.")
        return _push("⚠️", title, lines, key)
    if f.cause_code == "partial":
        return _push("⚠️", "Hold is waiting for an order to finish", [
            "An order has not finished; I stopped further trading to be safe.",
            "Your shares and remaining cash are safe.",
            "I check again on the next try. Nothing for you to do.",
        ], key)
    if f.cause_code == "other_orders":
        order = f"an open {symbol(f.symbol)} order" if f.symbol else "an open order"
        return _push("⚠️", "Rebalance is waiting: other orders are open at Alpaca",
                     [f"There is {order} that I didn't place, so I won't trade around it.",
                      "Nothing was bought or sold · your money is untouched.",
                      "If you placed it: cancel it or let it go through. I continue within 15 min.", NOTHING_LINE], key)
    title, lines = _cause_title("Rebalance delayed", cause)
    lines.append("Nothing was bought or sold · your stocks and cash are untouched.")
    if f.halal_check_waits:
        lines.append("Today's halal check waits too.")
    day = _aware(f.now).astimezone(NEW_YORK).date()
    close = get_market_close(day)
    lines += [f"I retry every 15 min until the US market closes at {ny_time(day, close.hour, close.minute, scheduled=False)}.",
              "Nothing for you to do. I'll message when it's done."]
    return _push("⚠️", title, lines, key)


def hold_offlist_check_failed(f: HoldOfflistCheckFailedFacts) -> Message:
    cause = cause_phrase(f.cause_code, symbol_name=f.symbol)
    if not cause:
        return _fragment()
    if f.mode == "missed_summary":
        return _fragment(f"Halal check didn't run yesterday: {cause}", "warning")
    if f.mode == "open_summary":
        return _fragment(f"Needs you (day {f.days}): {cause} · /health", "alarm")
    if f.cause_code == "mismatch":
        lines = []
        if f.mismatches:
            item = f.mismatches[0]
            line = f"Alpaca shows {share_number(item.alpaca)} {symbol(item.symbol)} {'share' if item.alpaca == 1 else 'shares'} · my records say {share_number(item.recorded)}."
            if len(f.mismatches) > 1:
                line += f" {count(len(f.mismatches) - 1, 'more stock')} {'differs' if len(f.mismatches) == 2 else 'differ'}."
            lines.append(line)
        lines += ["Your stocks stay as they are.",
                  "Hold and Hunting wait until this is fixed." if f.hunting_blocked else "The halal check and the rebalance wait until this is fixed.", FIX_LINE]
        return _push("🚨", "Stock trading stopped: share counts don't match", lines, "problem:stocks:mismatch")
    if f.cause_code in ("foreign_holding", "refused"):
        title = "Stock trading stopped: an unknown holding" if f.cause_code == "foreign_holding" else "Stock trading stopped: a trade didn't match my records"
        return _push("🚨", title, [cause + ".", "Your stocks and cash are untouched.", FIX_LINE], f"problem:hold:{f.cause_code}")
    if f.escalated:
        return hold_rebalance_failed(HoldRebalanceFailedFacts(now=f.now, cause_code=f.cause_code, symbol=f.symbol, stage="alarm", days=f.days, since=f.since))
    title, lines = _cause_title("Halal check delayed", cause)
    day = _aware(f.now).astimezone(NEW_YORK).date()
    close = get_market_close(day)
    lines += ["Nothing was sold · your stocks and cash are untouched.",
              f"I retry every 15 min until the US market closes at {ny_time(day, close.hour, close.minute, scheduled=False)}.", NOTHING_LINE]
    return _push("⚠️", title, lines, f"problem:hold:{f.cause_code if f.cause_code in HOLD_CAUSES else 'unknown'}")


def _limit(value: Number) -> str:
    return f"{_decimal(value):g}".rstrip("0").rstrip(".") if _decimal(value) != _decimal(value).to_integral_value() else str(int(value))


def _pause_line(reason: str, since: DateValue | None, now: datetime, limit: Number | None) -> str:
    since_text = " since " + format_date(since, now=now) if since is not None else ""
    if reason == "manual":
        return f"Paused by you{since_text}."
    if reason in ("drawdown", "underperformance"):
        detail = ""
        if limit is not None:
            detail = f" (it fell {_limit(limit)}% from its high)" if reason == "drawdown" else f" (it fell more than {_limit(limit)}% behind the halal market)"
        return f"Paused by its safety rule{since_text}{detail}."
    if reason == "refused":
        return f"Paused{since_text} after a trade didn't match my records."
    return f"Paused{since_text}."


def hold_rebalance_paused_noop(f: HoldRebalancePausedNoopFacts) -> Message:
    if f.globally_paused:
        return _fragment()
    pause = _pause_line(f.reason, f.since, f.now, f.limit)
    if f.sold:
        title = f"Hold is paused: {count(len(f.sold), 'stock')} sold, none bought"
        reason = _sale_reason(len(f.sold), f.keep_rank)
        if f.halal_sold or f.trimmed:
            names = {sale.symbol for sale in f.sold}
            halal = len(names.intersection(f.halal_sold))
            trimmed = len(names.intersection(f.trimmed) - set(f.halal_sold))
            dropped = len(names) - halal - trimmed
            reasons = []
            if halal:
                reasons.append(f"{halal} left the halal list")
            if dropped:
                reasons.append(f"{dropped} dropped out of the top {f.keep_rank}")
            if trimmed:
                reasons.append(f"{trimmed} had grown")
            reason = "Why: " + "; ".join(reasons) + "."
        lines = [_sale_line(f.sold, conjunction=True, total=f.sold_total, result=f.sold_result), reason, pause,
                 "The cash waits until you restart buying: /resume_hold"]
    else:
        title = "No stock buying this month: Hold is paused"
        lines = [pause, f"Your {count(f.stock_count, 'stock')} {'stays' if f.stock_count == 1 else 'stay'} · nothing needed selling." if f.stock_count is not None else "Your stocks stay · nothing needed selling.",
                 "To restart buying: /resume_hold"]
    return _push("⏸️", title, lines, "hold:rebalance:" + _month_key(f.month))


def global_pause_skipped_rebalance(f: GlobalPauseSkippedRebalanceFacts) -> Message:
    pause = "While paused, Hold buys nothing. A stock that leaves the halal list is still sold."
    holdings = "Your other stocks and cash stay in Hold."
    return _push("⏸️", "Monthly rebalance is waiting: all buying is paused", [pause, holdings,
                 "To run it: /resume · it starts within 15 min while the US market is open."], "hold:rebalance_waiting:" + _month_key(f.month))


def hold_offlist_exit(f: HoldOfflistExitFacts) -> Message:
    if not f.sales:
        return _fragment()
    first = f.sales[0]
    names = join_list([s.symbol for s in f.sales], conjunction=True)
    key_names = "+".join(sorted({s.symbol for s in f.sales}))
    key = f"hold:halal_sale:{key_names}:{_date_key(f.now, NEW_YORK)}"
    result = f.result if f.result is not None else _result(f.sales)
    proceeds = f.proceeds if f.proceeds is not None else _total([s.proceeds for s in f.sales])
    pause = "The bot is paused. This halal sale is the exception." if f.globally_paused else ""
    if not pause and f.earlier_sale_during_pause:
        pause = "The earlier halal sale was the exception while the bot was paused."
    if f.partial:
        title = f"Sold {share_number(first.shares)} of {share_number(first.original_shares)} {symbol(first.symbol)} shares: it left the halal list" if first.shares is not None and first.original_shares is not None else f"Partly sold {symbol(first.symbol)}: it left the halal list"
        other = f"The other {shares(f.remaining_shares)} are still held" if f.remaining_shares is not None else "The remaining shares are still held"
        if f.retry_at:
            other += f" · I try again at {format_time(f.retry_at, scheduled=True)}."
        else:
            other += "."
        return _push("⚠️", title, [other, pause, "Your other stocks are untouched. Nothing for you to do."], key)
    if f.completed_remainder:
        remaining = shares(f.remaining_shares) if f.remaining_shares is not None else "shares"
        title = f"Fixed: last {remaining} of {symbol(first.symbol)} sold · halal sale"
        detail = f"{symbol(first.symbol)} is fully sold" + (f": {money(proceeds)} in total" if _has_money(proceeds) else "")
        return _push("✅", title, [_join([detail, f"{result.render()} vs what they cost" if result and result.amount is not None else ""]), pause], key, silent=True)
    title = f"Sold {names}: {'it' if len(f.sales) == 1 else 'they'} left the halal list"
    if len(f.sales) == 1:
        detail = f"Sold {shares(first.shares)}" if first.shares is not None else "Sold"
        if _has_money(proceeds):
            detail += f" for {money(proceeds)}"
    else:
        detail = f"Sold for {money(proceeds)} together" if _has_money(proceeds) else "The sales are done"
    line = _join([detail, f"{result.render()} vs what they cost" if result and result.amount is not None else ""])
    cash = "The cash stays in Hold until the next rebalance" + (f", {format_date(f.next_date, now=f.now)}" if f.next_date else "") + "."
    return _push("✅", title, [line, pause, cash, NOTHING_LINE], key, silent=False)


def ledger_refused_fill(f: LedgerRefusedFillFacts) -> Message:
    strategy = _strategy(f.strategy)
    mismatch = {"cash": f"but my records showed less cash in {strategy}", "shares": "but my records showed fewer shares",
                "reused": "under an order number I had already used", "unknown": "and my records could not take it"}[f.reason]
    trade = f"Alpaca {'bought' if f.side == 'buy' else 'sold'} "
    trade += f"{share_number(f.shares)} {symbol(f.symbol)} {'share' if f.shares == 1 else 'shares'}" if f.shares is not None else f"{symbol(f.symbol)} shares"
    if _has_money(f.amount):
        trade += f" for {money(f.amount)}"
    trade += f", {mismatch}."
    assurance = f"The trade is real and the shares are yours. {strategy} stopped buying to be safe." if f.side == "buy" else f"The trade is real and the money is yours. {strategy} stopped buying to be safe."
    return _push("🚨", f"{strategy} paused: a trade didn't match my records", [trade, assurance, FIX_LINE], f"problem:{strategy.lower()}:refused")


def halal_list_stale(f: HalalListStaleFacts) -> Message:
    key = "problem:halal:stale"
    if f.updated_at:
        return _push("✅", "Fixed: the halal list is up to date again",
                     [f"Updated {relative_date(f.updated_at, now=f.now)} at {format_time(f.updated_at)}. Halal checks use the new list."], "fixed:" + key)
    if f.age_days < 9:
        return _fragment()
    limit = f" by {format_date(f.limit_date, now=f.now)}" if f.limit_date else ""
    if f.age_days >= 23:
        title = f"Halal list is {count(f.age_days, 'day')} old: one week left" if f.age_days == 23 else f"Halal list is {count(f.age_days, 'day')} old: update needed"
        return _push("🚨", title, [f"If no update works{limit}, Hold stops trading: no halal checks, no rebalance.", "Your stocks stay as they are.", FIX_LINE], key)
    return _push("⚠️", f"Halal list is {count(f.age_days, 'day')} old: the update keeps failing",
                 ["Halal checks use the last good list for now. Your stocks are untouched.",
                  f"If no update works{limit}, Hold stops trading until it is fixed.", "Nothing for you to do yet."], key)


def _market(strategy: Strategy, *, fixed_list: bool = False) -> str:
    if strategy == "Crypto" and fixed_list:
        return "the followed coins"
    return {"Crypto": "the top-20 coins", "Hunting": "the S&P 500"}.get(strategy, "the halal market")


def _continues(strategy: Strategy, holdings: int | None) -> str:
    if strategy == "Hold":
        stocks = count(holdings, "stock") if holdings is not None else "stocks"
        return f"Your {stocks} {'stays' if holdings == 1 else 'stay'}. Halal sales still happen. Only new buying stopped."
    if strategy == "Crypto":
        coins = count(holdings, "coin") if holdings is not None else "coins"
        return f"Your {coins} {'stays and is' if holdings == 1 else 'stay and are'} still sold when {'its' if holdings == 1 else 'their'} trend turns down. No new coins."
    return "Open ideas still close by their own rules. No new ideas."


def comparison_waiting(strategy: Strategy, *, recovered: bool = False) -> Message:
    name = _strategy(strategy)
    key = f"problem:{name.lower()}:comparison_waiting"
    if recovered:
        return _push("✅", f"{name}: the comparison with the market can start",
                     ["A complete daily value and market prices are now saved."], "fixed:" + key)
    return _push("⚠️", f"{name}: the comparison with the market cannot start",
                 ["The comparison with the market cannot start: market data has been incomplete for 14 days.",
                  "The comparison will start from the first complete saved close.",
                  "Nothing for you to do. I'll tell you when it can start."], key)


def valuation_unavailable(strategy: Strategy, days: int, symbols: Sequence[str], *,
                          recovered: bool = False, summary: bool = False) -> Message:
    name = _strategy(strategy)
    key = f"problem:{name.lower()}:valuation_unavailable"
    names = join_list(symbols, coin=name == "Crypto")
    period = count(days, "day" if name == "Crypto" else "trading day")
    if recovered:
        return _push("✅", f"{name}: the holding price problem is resolved",
                     [f"{names}: prices returned or no longer held." if names else
                      "The affected holdings have prices again or are no longer held."], "fixed:" + key)
    if summary:
        return _fragment(f"{name}: no usable price for {names or 'a holding'} for {period}", "warning")
    title = f"{name}: " + ("holdings have" if len(symbols) > 1 else "a holding has") + " no usable price"
    return _push("⚠️", title,
                 [f"{names or 'A holding'}: no usable price for {period}.",
                  "Its daily value cannot be fully checked. Protective sales are still attempted.",
                  "Nothing for you to do. I'll tell you when this clears."], key)


def sleeve_auto_paused(f: SleeveAutoPausedFacts) -> Message:
    name = _strategy(f.strategy)
    market = _market(name, fixed_list=f.fixed_list)
    key = f"problem:{name.lower()}:safety_pause"
    if f.rule == "valuation_missing":
        subject = "holdings" if len(f.symbols) > 1 else "a holding"
        period = (" for " + count(f.valuation_days, "day" if name == "Crypto" else "trading day")
                  if f.valuation_days is not None else "")
        names = join_list(f.symbols, coin=name == "Crypto")
        return _push("🚨", f"{name} paused for buying: {subject} could not be valued{period}",
                     [f"No usable price for {names}." if names else "A holding has no usable price.",
                      "The comparison with the market cannot be checked.",
                      "Protective sales continue. Only new buying stopped.",
                      f"To restart buying: {_resume(name)}",
                      "Or leave it paused: I'll remind you each morning."], key, title_limit=100)
    if f.rule == "comparison_missing":
        holdings = count(f.holdings, "coin") if f.holdings is not None else "coins"
        coins = "followed" if f.fixed_list else "top-20"
        return _push("🚨", f"{name} paused itself: its 6-month check couldn't run",
                     [f"Some {coins} coin prices were missing on the check day, so it stopped buying to be safe.",
                      f"This is not a loss. Your {holdings} {'keeps its' if f.holdings == 1 else 'keep their'} normal sell rule.",
                      f"To restart buying: {_resume(name)}"], key)
    if f.rule == "underperformance":
        title = f"{name} paused itself" + (f": {percent(abs(f.gap))} behind {market}" if f.gap is not None else ": behind its market")
        details = []
        if f.own_pct is not None:
            details.append(f"{name} {percent(f.own_pct, signed=True)}")
        if f.market_pct is not None:
            details.append(f"{market} {percent(f.market_pct, signed=True)}")
        line = _join(details)
        if line and f.start_date:
            line = f"Since {format_date(f.start_date, now=f.now, weekday=False)}: {line}"
        if line and f.limit is not None:
            line += f" (limit: {_limit(f.limit)}% behind)"
        action = f"To restart buying: {_resume(name)}"
    else:
        title = f"{name} paused itself" + (f": down {percent(f.drop_pct)} from its high" if f.drop_pct is not None else ": below its high")
        line = _join([_value(f"{name} is worth", f.value), _value("its high was", f.high)])
        if line and f.limit is not None:
            line += f" (limit: {_limit(f.limit)}% down)"
        action = f"To restart buying: {_resume(name)} · the limit then counts from today."
    lines = [line, _continues(name, f.holdings)]
    if name == "Hunting":
        lines.append("Your stocks and cash are untouched.")
    lines += [action, "Or leave it paused: I'll remind you each morning."]
    return _push("🚨", title, lines, key)


def safety_early_warning(f: SafetyEarlyWarningFacts) -> Message:
    name = _strategy(f.strategy)
    market = _market(name, fixed_list=f.fixed_list)
    noun = "coins" if name == "Crypto" else "stocks"
    if f.rule == "underperformance":
        title = f"{name} is {percent(abs(f.gap))} behind {market}" if f.gap is not None else f"{name} is behind {market}"
        if f.summary:
            return _fragment(title, "warning")
        details = _join([f"{name} {percent(f.own_pct, signed=True)}" if f.own_pct is not None else "",
                         f"{market} {percent(f.market_pct, signed=True)}" if f.market_pct is not None else ""])
        if details and f.start_date:
            details = f"Since {format_date(f.start_date, now=f.now, weekday=False)}: {details}"
        limit_line = ""
        if f.limit is not None:
            limit_line = f"{name} stops buying by itself while it is more than {_limit(f.limit)}% behind."
            if f.check_start:
                limit_line = f"From {format_date(f.check_start, now=f.now)}, " + limit_line
        return _push("⚠️", title, [details, limit_line, f"Your {noun} would stay. Nothing for you to do."], f"warn:{name.lower()}:{f.rule}")
    title = f"{name} is {percent(f.drop_pct)} below its high" if f.drop_pct is not None else f"{name} is below its high"
    if f.summary:
        return _fragment(title + (f" (pauses at {_limit(f.limit)}%)" if f.limit is not None else ""), "warning")
    if f.limit is not None:
        title += f" · pauses at {_limit(f.limit)}%"
    pause_line = f"Your {noun} would stay."
    if f.high is not None and f.limit is not None:
        pause_value = _decimal(f.high) * (1 - _decimal(f.limit) / 100)
        pause_line = f"If it falls to {money(pause_value)}, it stops buying by itself. " + pause_line
    return _push("⚠️", title, [_join([_value(f"{name} is worth", f.value), _value("its high was", f.high)]), pause_line, NOTHING_LINE],
                 f"warn:{name.lower()}:{f.rule}")


def _crypto_value(value: Number | None, held: int | None, maximum: int, *, details: bool = False) -> str:
    line = _join([_value("Crypto is worth", value), f"{count(held, 'coin')} held (max {maximum})" if held is not None else ""])
    return line + (" · details: /trades" if details else "")


def _crypto_sale_detail(sale: Sale) -> list[str]:
    parts = []
    if _has_money(sale.proceeds):
        parts.append(f"sold for {money(sale.proceeds)}")
    if sale.days is not None:
        parts.append(f"after {count(sale.days, 'day')}")
    detail = " ".join(parts)
    if _has_money(sale.cost):
        detail += (" " if detail else "") + f"(it cost {money(sale.cost)})"
    name = symbol(sale.symbol, coin=True)
    detail = f"{name}: {detail}" if detail else ""
    result = f"{sale.result.render()} vs what they cost" if sale.result and sale.result.amount is not None else ""
    if detail and result and len(_visible(_join([detail, result]))) <= 90:
        return [_join([detail, result])]
    return [line for line in (detail, f"{name}: {result}" if result else "") if line]


def crypto_daily_run(f: CryptoDailyRunFacts) -> Message:
    if not f.sales and not f.purchases:
        return _fragment()
    key = "crypto:trades:" + _aware(f.now).astimezone(UTC).date().isoformat()
    ns, nb = len(f.sales), len(f.purchases)
    total_result = _result(f.sales)
    total_bought = f.purchase_total if f.purchase_total is not None else _total([p.amount for p in f.purchases])
    first = f.sales[0] if ns else None
    forced_sales = [sale for sale in f.sales if sale.missing_nights > 0]
    forced = bool(forced_sales)
    if ns == 1:
        title = f"Crypto sold {symbol(first.symbol, coin=True)}"
        if first.result and first.result.amount is not None:
            title += f": {first.result.render()}"
    elif ns:
        title = f"Crypto sold {count(ns, 'coin')}"
        if total_result:
            title += f": {Change(total_result.amount).render()}"
    else:
        names = join_list([p.symbol for p in f.purchases], coin=True, conjunction=True) if nb <= 2 else count(nb, "coin")
        title = f"Crypto bought {names}" + _amount(total_bought, " for ")
    if ns:
        if f.stopped:
            title += " · then stopped"
        elif forced:
            title += " · no price data"
        elif nb:
            title += f" · bought {symbol(f.purchases[0].symbol, coin=True) if nb == 1 else nb}"
    mark = "⚠️" if forced or f.stopped else "✅"
    details = []
    if ns <= 3:
        for sale in f.sales:
            details.extend(_crypto_sale_detail(sale))
    if nb and (ns or nb > 1):
        if nb <= 3 and all(_has_money(p.amount) for p in f.purchases):
            details += [f"{symbol(p.symbol, coin=True)}: bought for {money(p.amount)}" for p in f.purchases]
        else:
            names = join_list([p.symbol for p in f.purchases], coin=True) if nb <= 3 else count(nb, "coin")
            details.append(f"Bought {names}" + _amount(total_bought, " for "))
    reasons = []
    if f.stopped:
        cause = cause_phrase(f.cause_code, domain="crypto") or "an unexpected error"
        if f.cause_code == "crypto_unfilled":
            reasons.append("Filled trades are kept. The remaining orders were stopped.")
        elif f.cause_code == "prices" and not nb:
            reasons.append("Coin prices stopped loading before the purchases. Nothing else was traded.")
        else:
            reasons.append(f"The check stopped: {cause}. Nothing else was traded.")
    elif forced:
        if len(forced_sales) == 1:
            sale = forced_sales[0]
            reasons.append(f"{symbol(sale.symbol, coin=True)}'s prices were missing {count(sale.missing_nights, 'night')} in a row, so it was sold to be safe.")
        else:
            reasons.append(f"{count(len(forced_sales), 'coin')} lost usable price data and were sold to be safe.")
    elif ns == 1 and nb == 1:
        entry = "is up" if f.entry_mode == "fixed_list" else "turned up"
        reasons.append(f"Why: {symbol(first.symbol, coin=True)}'s trend turned down · {symbol(f.purchases[0].symbol, coin=True)}'s {entry}.")
    elif ns == 0 and nb <= 2:
        if f.entry_mode == "fixed_list":
            reasons.append("Why: its trend is up." if nb == 1 else "Why: their trends are up.")
        else:
            reasons.append("Why: its trend turned up." if nb == 1 else "Why: their trends turned up.")
    elif ns == 1 and not nb:
        reasons.append("Why: its trend turned down, so the bot got out.")
    if f.late_at:
        reasons.append(f"Ran late, at {format_time(f.late_at)}: coin prices were slow to load.")
    value = _crypto_value(f.value, f.coins_held, f.max_coins, details=ns > 1 or nb > 2)
    tail = []
    if mark == "⚠️":
        tail.append("Your cash and coins are safe. It checks again tomorrow night about 3 am." if f.stopped else "Your remaining coins and cash are untouched.")
        ending = _join([value, NOTHING_LINE])
        tail += [ending] if len(_visible(ending)) <= 90 else [NOTHING_LINE, value]
    else:
        tail.append(value)
    available = 7 - len([line for line in tail if line])
    # Preserve trade facts before explanatory repetition; the full receipt is /trades.
    content = details + reasons
    if len(content) > available:
        if len(details) <= available:
            content = details + reasons[:available - len(details)]
        else:
            content = details[:max(0, available - 1)] + ["More trade details: /trades"]
    return _push(mark, title, content + tail, key)


def crypto_daily_run_failed(f: CryptoDailyRunFailedFacts) -> Message:
    if f.recovered or f.nights < 1:
        return _fragment()
    cause = cause_phrase(f.cause_code, domain="crypto")
    if not cause:
        return _fragment()
    if f.nights >= 2 and f.cause_code in {"crypto_keys", "crypto_account", "mismatch"}:
        title, lines = _cause_title("Crypto trading stopped", cause)
        if f.cause_code == "crypto_keys":
            lines.append("The separate Crypto practice account needs its own connection keys.")
        elif f.cause_code == "crypto_account":
            lines.append("Crypto needs a separate practice account from Hold and Hunting.")
        else:
            if f.mismatch_coins:
                lines.append(f"Alpaca and my records differ for {join_list(f.mismatch_coins, coin=True)}.")
            if f.foreign_orders:
                lines.append(f"Other orders are open for {join_list(f.foreign_orders, coin=True)}.")
            if not f.mismatch_coins and not f.foreign_orders:
                lines.append("Alpaca's coins or open orders differ from my records.")
        lines += ["No new orders were placed. Your coins and cash stay as they are.",
                  "Crypto waits until this is fixed.", FIX_LINE]
        return _push("🚨", title, lines, "problem:crypto:run")
    if f.nights == 1:
        first = _join([_value("Crypto", f.value), "didn't run last night"])
        return _fragment(first + f"\nCrypto check failed: {cause} · next try tonight about 3 am", "warning")
    title, lines = _cause_title(f"Crypto hasn't run for {count(f.nights, 'night')}", cause)
    if f.cause_code == "crypto_unfilled":
        title = "Crypto stopped: an order did not finish"
        lines = ["Filled trades are kept. The remaining orders were stopped.",
                 "Your remaining coins and cash are safe.", FIX_LINE]
        return _push("🚨", title, lines, "problem:crypto:run")
    coins = count(f.coins_held, "coin") if f.coins_held is not None else "coins"
    lines += ["Nothing is bought, and sales aren't being checked either.",
              f"Your {coins} {'is' if f.coins_held == 1 else 'are'} still held.", FIX_LINE]
    return _push("🚨", title, lines, "problem:crypto:run")


def _coin_names(names: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(name.split("/", 1)[0].split(":", 1)[0] for name in names))


def crypto_fixed_coin_list(f: CryptoFixedCoinListFacts) -> Message:
    members = _coin_names(f.coins)
    return _push("✅", f"Crypto now follows {count(len(members), 'coin')}: {join_list(members)}",
                 ["It buys each coin whenever its trend is up.", "Full list: /crypto"],
                 "crypto:fixed-coinlist:" + f.change_id)


def crypto_monthly_coin_list(f: CryptoMonthlyCoinListFacts) -> Message:
    members = _coin_names(f.members)
    previous = _coin_names(f.previous_members) if f.previous_members is not None else None
    month = f.month.strftime("%B")
    key = "crypto:coinlist:" + _month_key(f.month)
    if previous is None:
        return _push("✅", f"Crypto coin list set: {count(len(members), 'coin')} for {month}",
                     [f"Biggest: {join_list(members[:5])}", "Crypto only buys from these, when a coin's trend turns up.", "Full list: /crypto"], key)
    joined = [name for name in members if name not in previous]
    left = [name for name in previous if name not in members]
    if not joined and not left:
        return _fragment()
    many = len(joined) > 2 or len(left) > 2
    parts = []
    if joined:
        parts.append(f"{count(len(joined), 'coin') if many else join_list(joined, conjunction=True)} in")
    if left:
        parts.append(f"{len(left) if many else join_list(left, conjunction=True)} out")
    title = f"{month} coin list: " + ", ".join(parts)
    lines = []
    if many:
        lines.append(_join(["In: " + join_list(joined) if joined else "", "out: " + join_list(left) if left else ""]))
    lines.append(f"Crypto only buys from these {count(len(members), 'most-traded coin')}.")
    held_left = [name for name in left if name in _coin_names(f.held)]
    if held_left:
        lines.append(f"You hold {join_list(held_left, conjunction=True)}: {'it stays and is' if len(held_left) == 1 else 'they stay and are'} sold as usual when {'its' if len(held_left) == 1 else 'their'} trend turns down.")
    excluded = _coin_names(f.excluded)
    if excluded:
        lines.append(f"{join_list(excluded, conjunction=True)} {'was' if len(excluded) == 1 else 'were'} left out of {month}'s coin list: {'its' if len(excluded) == 1 else 'their'} price data was broken.")
    lines.append("Full list: /crypto")
    return _push("✅", title, lines, key)


def crypto_universe_guard_warning(f: CryptoUniverseGuardWarningFacts) -> Message:
    return _fragment(f"{symbol(f.coin, coin=True)} was left out of {f.month.strftime('%B')}'s coin list: its price data was broken")


LAUNCH_CAUSES = {"old_stocks": "the old bot's stocks are still being sold",
                 "old_orders": "old orders are still open at Alpaca", "alpaca": "Alpaca isn't answering",
                 "unknown": "an unexpected error"}


def launch_announcement(f: LaunchAnnouncementFacts) -> Message:
    if f.stage != "launched":
        cause = LAUNCH_CAUSES.get(f.cause_code, LAUNCH_CAUSES["unknown"])
        title = "The bot still hasn't started after 2 hours" if f.stage == "alarm" else "The bot hasn't started trading yet"
        action = FIX_LINE if f.stage == "alarm" else "I retry every minute while the US market is open. Nothing for you to do."
        return _push("🚨" if f.stage == "alarm" else "⚠️", title,
                     [f"The set-up at Alpaca isn't finished: {cause}.", "Nothing was bought · your money is untouched.", action], "launch")
    title = _value("The bot is live with", f.total) or "The bot is live"
    hunting = _value("Hunting", f.hunting_money)
    if hunting and not f.hunting_enabled:
        hunting += " (off, stays in cash)"
    lines = [_join([_value("Hold", f.hold_money), _value("Crypto", f.crypto_money), hunting])]
    if f.old_stocks:
        lines.append(f"First I sold the old bot's {count(f.old_stocks, 'leftover stock')}.")
    lines += [f"Hold buys its {count(f.holdings, 'halal stock')} in the next minutes. One message when it's done.",
              "Crypto makes its first check within 10 minutes, then every night about 3 am."]
    return _push("✅", title, lines, "launch", silent=False)


JOBS = {"crypto": "Crypto check", "halal": "halal check", "rebalance": "monthly rebalance",
        "close": "closing value", "summary": "morning summary"}


def bot_restarted(f: BotRestartedFacts) -> Message:
    key = "bot:start:" + _instant_key(f.now)
    downtime = duration(f.downtime, compact_days=True) if f.downtime is not None else None
    if f.downtime is not None and f.downtime < timedelta(minutes=1):
        downtime = "under a minute"
    if f.kind == "first":
        return _push("✅", "Bot started", [], key)
    if f.kind == "loop":
        return _push("🚨", f"Bot keeps restarting: {count(f.restart_count, 'time')} in an hour",
                     ["Trades and checks may not be running. Your money is untouched.", FIX_LINE], key)
    if f.kind == "stop":
        return _push("⏸️", f"Bot stopped at {format_time(f.now)}",
                     ["No trades or checks until it starts again. Your money stays as it is."], key)
    if f.kind == "pause_unknown":
        return _push("🚨", "Buying is paused", ["I could not read whether you had paused it.",
                     "To restart buying: /resume"], key)
    if f.kind == "paused":
        pause = f", as you set it on {format_date(f.pause_at, now=f.now)} at {format_time(f.pause_at)}" if f.pause_at else ""
        return _push("⏸️", "Bot restarted · your pause is still on", [f"All buying stays paused{pause}.", "To undo: /resume"], key)
    if f.kind == "unexpected":
        title = "Bot is back after an unexpected stop" if downtime == "under a minute" else "Bot is back after stopping unexpectedly"
        title += f" · off {downtime}" if downtime else ""
        return _push("⚠️", title, ["Nothing was due, so nothing was missed." if f.no_jobs_due else "", "Your money is untouched.", NOTHING_LINE], key)
    if f.kind == "pending":
        title = "Bot restarted" + (f" · was off for {downtime}" if downtime else "")
        return _push("⚠️", title, [f"The {JOBS[f.job]} is waiting for its next try.",
                     "Your money is untouched.", NOTHING_LINE], key)
    if f.kind in ("late", "missed"):
        title = f"Bot is back after {downtime} off" if downtime else "Bot is back"
        job = JOBS[f.job]
        if f.kind == "late":
            title += " · Crypto ran late" if f.job == "crypto" else f" · {job} ran late"
            line = f"The {job} ran" + (f" at {format_time(f.ran_at)}" if f.ran_at else " late")
            if f.job == "crypto":
                line += ", not at about 3 am"
            lines = [line + ". Nothing else was due.", "Your stocks, coins and cash are still yours.", NOTHING_LINE]
        else:
            missed_day = relative_date(f.missed_at, now=f.now) if f.missed_at else "yesterday"
            title += f" · missed {missed_day}'s {job}"
            line = "Nothing was traded while it was off."
            if f.next_job_at:
                day = relative_date(f.next_job_at, now=f.now)
                line += f" The {'check' if f.job in ('crypto', 'halal') else job} runs again {day} {format_time(f.next_job_at, scheduled=True)}."
            lines = [line, "Your money is untouched.", NOTHING_LINE]
        return _push("⚠️", title, lines, key)
    title = f"Bot restarted · was off for {downtime}, missed nothing" if downtime else "Bot restarted"
    return _push("✅", title, [], key)


def bot_stuck(f: BotStuckFacts) -> Message:
    key = "problem:bot:stuck"
    if f.recovered:
        return _push("✅", f"Fixed: the bot is running again after {duration(timedelta(minutes=f.minutes))}", [], "fixed:" + key)
    if f.minutes < 45:
        return _fragment()
    if f.crypto_since:
        return _push("🚨", f"The Crypto part of the bot is stuck since {format_time(f.crypto_since)}",
                     ["Your coins are still held, but sales aren't being checked.", FIX_LINE], key)
    return _push("🚨", f"Bot is stuck: nothing has run for {f.minutes} min",
                 ["Your money is untouched, but no trades or safety checks are running.", FIX_LINE], key)


def health_check_alert(f: HealthCheckAlertFacts) -> Message:
    key = f"problem:health:{f.check}"
    elapsed = duration(timedelta(minutes=f.minutes))
    if f.check == "memory":
        return _fragment()
    if f.check == "disk_space":
        if f.recovered or f.free_gb is None or f.free_gb >= 5:
            return _fragment()
        free = f"{f.free_gb:.1f}"
        if f.free_gb < 1:
            return _push("🚨", f"The bot's computer is full: {free} GB left",
                         ["The bot may stop saving its records at any moment. Your money is untouched.", FIX_LINE], key)
        return _push("⚠️", f"The bot's computer is almost full: {free} GB left",
                     ["The bot still runs.", "Below 1 GB it can no longer save its records.",
                      "Your money is untouched.", NOTHING_LINE], key)
    if f.minutes < 15:
        return _fragment()
    if f.check == "internet" and not f.recovered:
        return _fragment()
    if f.recovered:
        title = f"Back online after {elapsed} without internet" if f.check == "internet" else f"{'Alpaca' if f.check == 'broker' else 'The records'} is back after {elapsed}"
        if f.late_job:
            job = JOBS[f.late_job]
            when = f", at {format_time(f.ran_at)}" if f.ran_at else ""
            if f.late_job == "halal":
                line = f"Today's halal check ran late{when}. Nothing else was missed."
            else:
                line = f"The {job} ran late{when}. Nothing else was due."
            if f.check == "internet":
                return _push("⚠️", title, [line, "Your stocks, coins and cash are still yours.", NOTHING_LINE], "fixed:" + key)
            return _push("✅", title, [line], "fixed:" + key)
        return _push("✅", title, ["No jobs were due, so nothing was missed." if f.no_jobs_due else ""], "fixed:" + key)
    if f.check == "database":
        return _push("🚨", "The bot can't save its records", ["It can't trade until this is fixed · your money is untouched.", FIX_LINE], key)
    if not f.market_open:
        return _fragment()
    if f.minutes >= 120:
        return _push("🚨", f"Can't reach Alpaca for {count(f.minutes // 60, 'hour')}",
                     ["No halal check and no stock trades today so far. Your money is safe at Alpaca.", FIX_LINE], key)
    return _push("⚠️", f"Can't reach Alpaca for {f.minutes} min",
                 ["No stock trades can happen until it's back · your money is safe at Alpaca.", "Crypto is not affected.",
                  "Nothing for you to do. I'll tell you when it's back."], key)


def global_pause_resume_push(f: GlobalPauseResumePushFacts) -> Message:
    if not f.changed or f.source != "dashboard":
        return _fragment()
    key = "pause:dashboard:" + _instant_key(f.now)
    if f.paused:
        hold = "Hold buys nothing while paused. A stock that leaves the halal list is still sold."
        lines = ["Crypto still sells a coin when its trend turns down. No new coins.", hold]
        if f.hunting_enabled:
            lines.append("Hunting still closes its ideas. No new ideas.")
        if not f.pause_persistent:
            lines.append("Buying is paused, but it is not saved yet. It may not survive a bot restart until saved.")
        lines.append("To undo: /resume")
        return _push("⏸️", "All buying paused from the dashboard", lines, key)
    lines = []
    if f.next_halal:
        lines.append(f"Hold: halal check {relative_date(f.next_halal, now=f.now)} {format_time(f.next_halal, scheduled=True)}")
    if f.next_crypto:
        local = _aware(f.next_crypto).astimezone(RIYADH)
        tomorrow_morning = (local.date() - _local_date(f.now)).days == 1 and local.hour < 8
        when = "tonight" if tomorrow_morning else relative_date(f.next_crypto, now=f.now, night=True)
        lines.append(f"Crypto: next check {when} about 3 am")
    return _push("✅", "Buying is back on (from the dashboard)", lines, key)


def pause_cleared_by_restart(f: PauseClearedByRestartFacts) -> Message:
    if f.restored:
        return _fragment()
    return _push("🚨", "A restart cancelled your pause: buying is on again",
                 [f"You had paused all buying on {format_date(f.pause_at, now=f.now)} at {format_time(f.pause_at)}.",
                  "Nothing was bought or sold yet.", "Your money is untouched.", "To pause again: /pause"], "problem:pause:lost")


FIXED_CAUSES = {"mismatch": "share counts match again", "halal": "today's halal check is done",
                "crypto": "Crypto ran again last night", "halal_list": "the halal list is up to date again",
                "stock_list": "Hunting's stock list loads again",
                "prices": "stock prices load again", "alpaca": "Alpaca is answering again",
                "orders": "the order at Alpaca is clear", "refused": "the trade matches my records",
                "close": "the closing value was saved", "stuck": "the bot is running again",
                "records": "the bot can save its records again", "unknown": "the reported problem is over"}


def problem_fixed(f: ProblemFixedFacts) -> Message:
    if not f.announced or f.receipt_follows and not f.was_alarm:
        return _fragment()
    title = "Fixed: " + FIXED_CAUSES.get(f.kind, FIXED_CAUSES["unknown"])
    lines = []
    if f.kind == "crypto":
        line = f"It had not run for {count(f.nights, 'night')}."
        if f.nothing_to_sell:
            line += " No coins needed selling."
        lines.append(line)
    elif f.kind == "halal" and f.ran_at:
        line = f"It ran at {format_time(f.ran_at)}"
        if f.late_by:
            line += f", {duration(f.late_by)} late"
        line += ", and found nothing to sell." if f.nothing_to_sell else "."
        lines.append(line)
    else:
        if f.duration:
            lines.append(f"It was blocked for {duration(f.duration)}.")
        if f.ran_at:
            line = f"Today's halal check ran at {format_time(f.ran_at)}"
            line += " and found nothing to sell." if f.nothing_to_sell else "."
            lines.append(line)
    return _push("✅", title, lines, "fixed:" + f.problem_key)


# Sections 6.6–6.7. Delivery and command dispatch remain outside this module.
@dataclass(frozen=True, kw_only=True)
class HuntCycleReportFacts:
    now: datetime
    enabled: bool = False
    event: Literal["bought", "closed", "target_sale", "blocked", "budget", "ai_failed", "ending", "waiting_expired", "note"] = "bought"
    idea_id: int = 1
    title: str = ""
    amount: Number | None = None
    symbols: tuple[str, ...] = ()
    dropped_symbols: tuple[str, ...] = ()
    wrong_if: str = ""
    end_date: DateValue | None = None
    result: Change | None = None
    proceeds: Number | None = None
    close_reason: str = "unknown"
    max_days: int = 60
    sale: Sale | None = None
    cause_code: str = "stock_list"
    stage: Literal["warning", "alarm"] = "warning"
    budget: Number | None = None
    had_fills: bool = False


@dataclass(frozen=True, kw_only=True)
class HuntLimit:
    number: int
    kind: Literal["ideas", "sales"] = "ideas"
    limit: int
    period: Literal["run", "day"] = "run"


@dataclass(frozen=True, kw_only=True)
class HuntCapWarningFacts:
    limits: tuple[HuntLimit, ...] = ()
    consecutive_days: int = 1
    enabled: bool = False
    had_fills: bool = False


@dataclass(frozen=True, kw_only=True)
class HuntRecoveryAbortedFacts:
    symbol: str
    enabled: bool = False
    stage: Literal["warning", "alarm", "fixed"] = "warning"
    shares: Number | None = None
    side: Literal["bought", "sold"] = "bought"
    hold_waits: bool = False


@dataclass(frozen=True, kw_only=True)
class HuntingMove:
    symbol: str
    pct: Number
    reason: Literal["hold", "hunting", "unseen", "too_small", "not_chosen", "waiting"] = "unseen"


@dataclass(frozen=True, kw_only=True)
class HuntWeeklyReportFacts:
    week_end: date
    enabled: bool = False
    opened: int = 0
    closed_results: tuple[Number, ...] = ()
    closed_count: int | None = None
    open_pct: Number | None = None
    open_amount: Number | None = None
    open_symbols: tuple[str, ...] = ()
    closed_total: int | None = None
    beat_count: int | None = None
    analyst_test_summary: str | None = None
    ai_cost: Number | None = None
    ai_runs: int | None = None
    moves: tuple[HuntingMove, ...] = ()


@dataclass(frozen=True, kw_only=True)
class CommandAttention:
    kind: Literal["safety", "manual", "problem", "warning", "global"]
    strategy: Strategy = "Hold"
    drop_pct: Number | None = None
    since: DateValue | None = None
    cause_code: str = "unknown"


@dataclass(frozen=True, kw_only=True)
class CmdStatusFacts:
    now: datetime
    total: Number | None
    today: Change | None
    hold: StrategySnapshot
    crypto: StrategySnapshot
    hunting: StrategySnapshot
    launch_date: DateValue | None = None
    since: Change | None = None
    hold_gap: Number | None = None
    crypto_gap: Number | None = None
    market: Literal["open", "before_open", "closed"] = "open"
    market_open: datetime | None = None
    first_day: bool = False
    bought_today: int | None = None
    no_coins: bool = False
    prices_stale: bool = False
    crypto_prices_stale: bool = False
    attention: tuple[CommandAttention, ...] = ()


@dataclass(frozen=True, kw_only=True)
class HoldingRow:
    symbol: str
    value: Number | None
    pct: Number | None


@dataclass(frozen=True, kw_only=True)
class CmdPositionsFacts:
    now: datetime
    value: Number | None = None
    since: Change | None = None
    launch_date: DateValue | None = None
    holdings: tuple[HoldingRow, ...] = ()
    stock_count: int | None = None
    stocks_value: Number | None = None
    cash: Number | None = None
    next_rebalance: date | None = None
    first_purchase: datetime | None = None
    prices_stale: bool = False
    hunting_enabled: bool = False
    hunting_holdings: tuple[HoldingRow, ...] = ()
    hunting_value: Number | None = None


@dataclass(frozen=True, kw_only=True)
class CoinTrend:
    symbol: str
    trend: Literal["up", "down", "no_data"]
    days: int | None = None
    held: bool = False


@dataclass(frozen=True, kw_only=True)
class CoinNotBought:
    symbol: str
    cause_code: str = "unknown"


@dataclass(frozen=True, kw_only=True)
class CmdCryptoFacts:
    now: datetime
    value: Number | None = None
    since: Change | None = None
    launch_date: DateValue | None = None
    holdings: tuple[HoldingRow, ...] = ()
    coins_held: int | None = None
    cash: Number | None = None
    max_coins: int = 10
    gap: Number | None = None
    bitcoin_pct: Number | None = None
    trends: tuple[CoinTrend, ...] = ()
    up_count: int | None = None
    universe_count: int = 20
    next_check: datetime | None = None
    not_bought: tuple[CoinNotBought, ...] = ()
    paused: Literal["safety", "manual"] | None = None
    failed: bool = False
    cause_code: str = "prices"
    prices_stale: bool = False
    entry_mode: Literal["top_coins", "fixed_list"] = "top_coins"


@dataclass(frozen=True, kw_only=True)
class TradeRow:
    at: datetime
    group: Literal["rebalance", "halal", "Crypto", "Hunting"]
    side: Literal["Sold", "Bought"]
    symbol: str
    amount: Number | None
    pct: Number | None = None
    idea_id: int | None = None
    run_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class CmdTradesFacts:
    now: datetime
    trades: tuple[TradeRow, ...] = ()
    next_rebalance: date | None = None


@dataclass(frozen=True, kw_only=True)
class HealthProblem:
    kind: Literal["stock", "memory", "disk", "crypto", "other"]
    severity: Literal["warning", "alarm"] = "warning"
    since: datetime | None = None
    cause_code: str = "unknown"
    symbol: str | None = None
    symbols: tuple[str, ...] = ()
    days: int | None = None
    amount_gb: Number | None = None
    tries: int | None = None
    strategy: Strategy = "Hold"
    action: Literal["fix", "resume", "retry", "restart", "free_space"] = "fix"


@dataclass(frozen=True, kw_only=True)
class HealthJob:
    state: Literal["done", "blocked", "paused", "waiting", "missed", "next", "unknown"] = "unknown"
    at: datetime | None = None
    next_at: datetime | None = None


@dataclass(frozen=True, kw_only=True)
class CmdHealthFacts:
    now: datetime
    last_life: datetime | None = None
    running: bool = True
    problems: tuple[HealthProblem, ...] = ()
    crypto: HealthJob = HealthJob()
    halal: HealthJob = HealthJob()
    rebalance: HealthJob = HealthJob()
    alpaca_ok: bool | None = None
    internet_ok: bool | None = None
    records_ok: bool | None = None
    paused: bool = False
    paused_since: datetime | None = None
    summary_messages: tuple[Message, ...] = ()


@dataclass(frozen=True, kw_only=True)
class CmdPauseResumeReplyFacts:
    now: datetime
    action: Literal["pause", "resume"]
    changed: bool = True
    since: datetime | None = None
    hunting_enabled: bool = False
    halal_sales_continue: bool = True
    pause_persistent: bool = False
    pause_save_pending: bool = False
    hold_next: datetime | None = None
    hold_job: Literal["halal", "rebalance"] = "halal"
    hold_due: bool = False
    crypto_next: datetime | None = None
    superseded: bool = False
    timed_out: bool = False
    resume_paused: bool = True
    superseded_by_pause: bool = True
    in_progress: bool = False
    failed: bool = False


@dataclass(frozen=True, kw_only=True)
class CmdPauseSleeveFacts:
    now: datetime
    strategy: str | None = None
    started: bool = True
    hunting_enabled: bool = False
    already_paused: bool = False
    pause_reason: Literal["manual", "safety"] = "manual"
    since: DateValue | None = None
    holdings: int | None = None
    pause_persistent: bool = True
    superseded: bool = False
    paused: bool = True
    superseded_by_pause: bool = True
    in_progress: bool = False


@dataclass(frozen=True, kw_only=True)
class CmdResumeSleeveFacts:
    now: datetime
    strategy: str | None = None
    started: bool = True
    hunting_enabled: bool = False
    was_paused: bool = True
    value: Number | None = None
    limit_pct: Number | None = None
    next_at: datetime | None = None
    missing_symbol: str | None = None
    superseded: bool = False
    timed_out: bool = False
    resume_paused: bool = True
    superseded_by_pause: bool = True
    in_progress: bool = False
    failed: bool = False


@dataclass(frozen=True, kw_only=True)
class CmdHelpFacts:
    hunting_enabled: bool = False


@dataclass(frozen=True, kw_only=True)
class StartWelcomeFacts:
    hunting_enabled: bool = False
    account_type: Literal["paper", "live"] = "paper"
    crypto_enabled: bool = True
    crypto_mode: str = "paper"


@dataclass(frozen=True, kw_only=True)
class UnknownCommandFacts:
    command: str
    authorized: bool = True
    hunting_enabled: bool = False


@dataclass(frozen=True, kw_only=True)
class HuntingIdea:
    idea_id: int
    title: str
    waiting: bool = False
    result: Change | None = None
    days: int | None = None


@dataclass(frozen=True, kw_only=True)
class HuntingRejection:
    symbol: str = ""
    cause_code: str
    limit: int | None = None
    title: str | None = None
    idea_id: int | None = None


@dataclass(frozen=True, kw_only=True)
class CmdThesesFacts:
    enabled: bool = False
    value: Number | None = None
    cash: Number | None = None
    ideas: tuple[HuntingIdea, ...] = ()
    open_result: Change | None = None
    runs: int | None = None
    failed_runs: int = 0
    failure_code: str | None = None
    spent: Number | None = None
    budget: Number | None = None
    market_closed: bool = False
    next_run: datetime | None = None
    limits: tuple[HuntLimit, ...] = ()
    rejections: tuple[HuntingRejection, ...] = ()
    moves: tuple[HuntingMove, ...] = ()
    paused: bool = False


@dataclass(frozen=True, kw_only=True)
class IdeaHistoryEvent:
    at: datetime
    kind: Literal["bought", "sold", "kept", "extended"]
    symbol: str | None = None
    shares: Number | None = None
    amount: Number | None = None
    result: Change | None = None


@dataclass(frozen=True, kw_only=True)
class CmdThesisFacts:
    now: datetime
    idea_id: int
    enabled: bool = False
    found: bool = True
    cash: Number | None = None
    state: Literal["open", "waiting", "closed"] = "open"
    title: str = ""
    story: str = ""
    wrong_if: str = ""
    trigger: str = ""
    symbols: tuple[str, ...] = ()
    amount: Number | None = None
    proceeds: Number | None = None
    result: Change | None = None
    days: int | None = None
    end_date: DateValue | None = None
    days_left: int | None = None
    close_reason: str = "unknown"
    max_days: int = 60
    history: tuple[IdeaHistoryEvent, ...] = ()


@dataclass(frozen=True, kw_only=True)
class CmdUnauthorizedAndErrorsFacts:
    authorized: bool = True
    cause_code: str = "unknown"


def _plain_ai(text: str, limit: int | None = None, *, lower: bool = False) -> str:
    text = " ".join(text.split())
    if lower:
        text = text[:1].lower() + text[1:]
    return escape(cut(text, limit) if limit is not None else text)


def _reply(title: str, lines: Sequence[str] = (), *, mark: str | None = None) -> Message:
    title = escape(cut(_visible(title), 60))
    first = (mark + " " if mark else "") + f"<b>{title}</b>"
    severity = {"⚠️": "warning", "🚨": "alarm", "⏸️": "paused"}.get(mark, "ok")
    return Message("\n".join([first, *[line for line in lines if line]]),
                   silent=False, kind="reply", severity=severity)


def _pointer(title: str, tail: str = "") -> Message:
    return Message(f"<b>{escape(title)}</b>" + (" " + tail if tail else ""),
                   silent=False, kind="reply")


def _close_reason(code: str, max_days: int = 60) -> str:
    if code == "time_limit":
        return f"it reached the {max_days}-day limit"
    if code in ("proven_wrong", "deadline", "close_other", "expected_gain_reached", "loss_limit"):
        return cause_phrase(code, domain="hunting")
    return "it was closed after an interrupted order"


def _date_time(value: datetime, now: datetime, *, scheduled: bool = False) -> str:
    day = relative_date(value, now=now)
    return f"{day} {'at ' if day in ('today', 'tomorrow', 'yesterday') else ''}{format_time(value, scheduled=scheduled)}"


def _next_crypto(value: datetime | None, now: datetime) -> str:
    if value is None:
        return "tonight about 3 am"
    local = _aware(value).astimezone(RIYADH)
    tomorrow_morning = (local.date() - _local_date(now)).days == 1 and local.hour < 8
    when = "tonight" if tomorrow_morning else relative_date(value, now=now, night=True)
    return f"{when} about 3 am"


def hunt_cycle_report(f: HuntCycleReportFacts) -> Message:
    if not f.enabled or f.event in ("waiting_expired", "note"):
        return _fragment()
    key = f"hunt:idea:{f.idea_id}:{f.event}"
    detail = f"/idea_{f.idea_id}"
    if f.event == "budget":
        return _fragment("Hunting's AI used up yesterday's" + _amount(f.budget, " ") +
                         " budget · new ideas again today")
    if f.event == "ai_failed":
        return _fragment("Hunting's AI didn't answer yesterday · open ideas were still watched")
    if f.event == "ending":
        if f.end_date is None:
            return _fragment()
        result = (percent(f.result.pct, signed=True) + " so far"
                  if f.result and f.result.pct is not None else "")
        return _fragment(_join([f"Idea #{f.idea_id} ends on {relative_date(f.end_date, now=f.now)}", result, detail]))
    if f.event == "blocked":
        if f.cause_code == "mismatch":
            return hold_offlist_check_failed(HoldOfflistCheckFailedFacts(
                now=f.now, cause_code="mismatch", hunting_blocked=True))
        reason = cause_phrase(f.cause_code, domain="hunting")
        key = "problem:stocks:mismatch" if f.cause_code == "mismatch" else f"problem:hunt:{f.cause_code}"
        mark = "🚨" if f.stage == "alarm" or f.cause_code in ("mismatch", "ownership") else "⚠️"
        if f.cause_code == "stock_list":
            return _push(mark, f"Hunting can't open ideas: {reason}", [
                "No new ideas were bought. Open ideas still follow their sell rules.",
                "Your stocks and cash are still managed by Hunting.",
                "I retry every 15 min while the US market is open." if mark == "⚠️" else "",
                FIX_LINE if mark == "🚨" else NOTHING_LINE,
            ], key)
        return _push(mark, f"Hunting can't trade yet: {reason}", [
            ("Earlier completed trades stay recorded; the remaining work waits." if f.had_fills
             else "Nothing was bought or sold · its open ideas are untouched."),
            "I retry every 15 min while the US market is open." if mark == "⚠️" else "",
            FIX_LINE if mark == "🚨" else NOTHING_LINE,
        ], key)
    if f.event == "target_sale":
        if f.sale is None:
            return _fragment()
        sale = f.sale
        name = symbol(sale.symbol)
        sold = "Sold" + (" " + shares(sale.shares) if sale.shares is not None else "")
        sold += _amount(sale.proceeds, " for ")
        if sale.result and sale.result.amount is not None:
            sold += " · " + sale.result.render() + " vs what they cost"
        remains = join_list(f.symbols, conjunction=True)
        return _push("✅", f"Hunting sold {name}: expected gain reached", [
            "Why: expected gain reached, not renewed.", sold,
            f"Idea #{f.idea_id} stays open" + (f" with {remains}" if remains else "") + f" · details: {detail}",
        ], key + f":{sale.symbol}:{_date_key(f.now, NEW_YORK)}")
    if f.event == "closed":
        title = "Hunting closed an idea"
        if f.result and f.result.amount is not None:
            title += ": " + f.result.render(words=True)
        return _push("✅", title, [
            _plain_ai(f.title, 60), "Why: " + _close_reason(f.close_reason, f.max_days) + ".",
            "Result: " + f.result.render() + " vs what they cost" if f.result and f.result.amount is not None else "",
            _amount(f.proceeds, suffix=" is back in Hunting's cash · details: " + detail) or f"Details: {detail}",
        ], key)
    bought = "Bought " + join_list(f.symbols) if f.symbols else ""
    if f.dropped_symbols and bought:
        names = join_list(f.dropped_symbols, conjunction=True)
        noun = "order" if len(f.dropped_symbols) == 1 else "orders"
        bought += f" (the {names} {noun} didn't go through and {'was' if len(f.dropped_symbols) == 1 else 'were'} dropped)"
    return _push("✅", "Hunting bought a new idea" + _amount(f.amount, " for "), [
        _plain_ai(f.title, 60), bought,
        "Sells if: " + _plain_ai(f.wrong_if, 90, lower=True) if f.wrong_if else "",
        f"Or by {relative_date(f.end_date, now=f.now)} at the latest · details: {detail}" if f.end_date else f"Details: {detail}",
    ], key, body_limit=100)


def hunt_cap_warning(f: HuntCapWarningFacts) -> Message:
    if not f.enabled:
        return _fragment()
    if f.consecutive_days >= 3:
        return _push("⚠️", f"Hunting's AI asked for too much {f.consecutive_days} days in a row", [
            "The extra requests were held back by the limits. Nothing risky was traded.",
            ("Completed trades stay recorded; the extra requests spent no money." if f.had_fills
             else "Your stocks and cash are untouched."), NOTHING_LINE,
        ], "warn:hunt:limits")
    parts = []
    for item in f.limits:
        if item.number <= 0:
            continue
        noun = count(item.number, "new idea") if item.kind == "ideas" else count(item.number, "sale")
        limit = "the limit is" if len(f.limits) == 1 else "limit"
        period = "per run" if item.period == "run" else "a day"
        parts.append(f"{noun} ({limit} {item.limit} {period})")
    # This fragment belongs inside a command reply, so the summary's 75-character limit does not apply.
    return Message("Held back today: " + _join(parts), kind="fragment") if parts else _fragment()


def hunt_recovery_aborted(f: HuntRecoveryAbortedFacts) -> Message:
    if not f.enabled:
        return _fragment()
    name = symbol(f.symbol)
    if f.stage == "fixed":
        line = (f"{share_number(f.shares)} shares were {f.side} and are now in the records. "
                if f.shares is not None else "The order is now in the records. ")
        if f.shares == 1:
            line = line.replace("shares were", "share was")
        resumed = "Hunting and Hold can run again." if f.hold_waits else "Hunting trades again."
        return _push("✅", f"Fixed: Hunting's {name} order is sorted", [line + resumed], "fixed:problem:hunt:order")
    if f.stage == "alarm":
        return _push("🚨", f"Hunting still stuck after 2 hours: a {name} order", [
            ("I can't yet confirm the remaining order at Alpaca. Hold waits too." if f.hold_waits else
             "I can't tell whether the order went through at Alpaca. Your money is untouched."), FIX_LINE,
        ], "problem:hunt:order")
    return _push("⚠️", f"Hunting is stuck on an unfinished {name} order", [
        ("Hunting and Hold wait until it's sorted · Crypto keeps running." if f.hold_waits else
         "Hunting won't trade until it's sorted · Hold and Crypto are not affected."),
        "" if f.hold_waits else "Your stocks and cash are untouched.",
        "I retry every minute and will message when it's fixed.", NOTHING_LINE,
    ], "problem:hunt:order")


def hunt_weekly_report(f: HuntWeeklyReportFacts) -> Message:
    if not f.enabled:
        return _fragment()
    closed_count = f.closed_count if f.closed_count is not None else len(f.closed_results)
    if closed_count:
        closed = count(closed_count, "idea") + " closed"
        if closed_count == 1 and len(f.closed_results) == 1:
            closed += " at " + percent(f.closed_results[0], signed=True)
        headline = closed + (f", {f.opened} new" if f.opened else "")
    elif f.opened:
        headline = count(f.opened, "new idea")
    else:
        headline = "nothing bought, nothing closed"
    lines = []
    if f.open_pct is not None:
        line = "Open ideas: " + percent(f.open_pct, signed=True) + " so far"
        if _has_money(f.open_amount):
            names = join_list(f.open_symbols) if len(f.open_symbols) <= 5 else count(len(set(f.open_symbols)), "stock")
            line += " (" + money(f.open_amount) + (" in " + names if names else "") + ")"
        lines.append(line)
    if f.closed_total == 0:
        lines.append("No idea has been closed yet.")
    elif f.closed_total and f.analyst_test_summary:
        lines.append(escape(f.analyst_test_summary))
    elif f.closed_total is not None and f.beat_count is not None:
        lines.append(f"So far {f.beat_count} of {f.closed_total} closed ideas beat the S&P 500.")
    if _has_money(f.ai_cost):
        line = "AI cost this week: " + money(f.ai_cost, ai_cost=True)
        if f.ai_runs is not None:
            line += f" ({count(f.ai_runs, 'run')})"
        lines.append(line)
    missed = sorted((m for m in f.moves if m.reason not in ("hold", "hunting")), key=lambda m: abs(_decimal(m.pct)), reverse=True)[:2]
    if missed:
        lines.append("Biggest moves it missed: " + ", ".join(f"{symbol(m.symbol)} {percent(m.pct, signed=True)}" for m in missed) + " · more: /hunting")
    return _push("✅", "Hunting this week: " + headline, lines, f"hunt:week:{f.week_end.isoformat()}")


def _snapshot_line(name: Strategy, value: StrategySnapshot, note: str = "") -> str:
    if not value.enabled:
        return f"{name} off" + _amount(value.cash, " · ", " in cash")
    return _join([_value(name, value.value) or name, note])


def _attention(item: CommandAttention, now: datetime) -> str:
    name = _strategy(item.strategy)
    if item.kind == "global":
        return "All buying is paused by you · /resume"
    if item.kind == "safety":
        line = f"{name} paused itself"
        if item.drop_pct is not None:
            line += f": down {percent(item.drop_pct)} from its high"
        return line + " · " + _resume(item.strategy)
    if item.kind == "manual":
        line = f"{name} is paused by you"
        if item.since:
            line += " since " + relative_date(item.since, now=now)
        return line + " · " + _resume(item.strategy)
    return ("Heads-up: " if item.kind == "warning" else "Needs you: ") + cause_phrase(item.cause_code, domain=name.lower()) + " · /health"


def cmd_status(f: CmdStatusFacts) -> Message:
    if f.prices_stale:
        lines = ["Stock prices aren't loading right now, so Hold shows last night's value."]
        parts = [_value("Hold", f.hold.value), _value("Crypto", f.crypto.value)]
        parts.append(_value("Hunting", f.hunting.value) if f.hunting.enabled else "Hunting off" + _amount(f.hunting.cash, ", ", " in cash"))
        lines.extend([_join(parts), "Try again in a few minutes."])
        if f.attention:
            lines.append(f"{len(f.attention)} things are open: /health" if len(f.attention) > 1 else _attention(f.attention[0], f.now))
        mark = "🚨" if any(item.kind in ("safety", "problem") for item in f.attention) else "⚠️"
        return _reply(_join([_value("Total", f.total) or "Your money", "as of last night's close"]), lines, mark=mark)
    period = "since launch" if f.first_day else "today"
    title = _join([_value("Total", f.total) or "Your money", f.today.render(words=True) + " " + period if f.today and f.today.amount is not None else ""])
    hold_note = ""
    if f.first_day and f.bought_today is not None:
        hold_note = count(f.bought_today, "stock") + " bought today"
    elif f.market == "closed":
        hold_note = "US market is closed today"
    elif f.market == "before_open" and f.market_open:
        hold_note = "US market opens at " + format_time(f.market_open)
    elif f.hold.change and f.hold.change.amount is not None:
        hold_note = f.hold.change.render() + " " + period
    crypto_note = "no coins yet" if f.no_coins else (f.crypto.change.render() + " " + period if f.crypto.change and f.crypto.change.amount is not None else "")
    hunt_note = f.hunting.change.render() + " " + period if f.hunting.change and f.hunting.change.amount is not None else ""
    lines = [_snapshot_line("Hold", f.hold, hold_note), _snapshot_line("Crypto", f.crypto, crypto_note), _snapshot_line("Hunting", f.hunting, hunt_note)]
    if not f.first_day and f.since and f.since.amount is not None and f.launch_date:
        lines.append(f"Since {format_date(f.launch_date, now=f.now, weekday=False)}: {f.since.render()}")
    if f.first_day and f.hold_gap is None and f.crypto_gap is None:
        lines.append("Comparisons with the market start after the first full day.")
    else:
        for name, gap in (("Hold", f.hold_gap), ("Crypto", f.crypto_gap)):
            if gap is not None:
                lines.append(f"{name} is {comparison(gap, _market(name))}")
    mark = "✅"
    if f.crypto_prices_stale:
        lines.append("Coin prices aren't loading right now. Crypto uses its last saved value.")
        mark = "⚠️"
    if f.attention:
        mark = "🚨" if any(item.kind in ("safety", "problem") for item in f.attention) else "⚠️" if any(item.kind == "warning" for item in f.attention) else "⏸️"
        lines.append(f"{len(f.attention)} things are open: /health" if len(f.attention) > 1 else _attention(f.attention[0], f.now))
    lines.append("More: /stocks /crypto /trades")
    return _reply(title, lines, mark=mark)


def cmd_today(f: CmdStatusFacts) -> Message:
    return cmd_status(f)


def cmd_performance(f: CmdStatusFacts) -> Message:
    return cmd_status(f)


def cmd_sleeves(f: CmdStatusFacts) -> Message:
    return cmd_status(f)


def _holdings_sorted(rows: Sequence[HoldingRow]) -> list[HoldingRow]:
    return sorted(rows, key=lambda row: (row.pct is not None, _decimal(row.pct) if row.pct is not None else Decimal(0)), reverse=True)


def _holding_table(rows: Sequence[HoldingRow], *, coin: bool = False) -> str:
    lines = []
    for row in _holdings_sorted(rows):
        if not _has_money(row.value):
            continue
        name = row.symbol.split("/", 1)[0].split(":", 1)[0] if coin else row.symbol
        name = " ".join(name.split())[:6]
        amount = money(row.value)
        pct = percent(row.pct, signed=True) if row.pct is not None else ""
        line = f"{name:<6}{amount:>8}" + (f"{pct:>8}" if pct else "")
        if len(line) > 30:
            # Preserve every digit; an exceptionally large amount goes in its own row.
            line = f"{name} {amount}" + (f" {pct}" if pct and len(name + amount + pct) <= 28 else "")
        if len(line) > 30:
            raise ValueError("A holding amount cannot fit in a 30-character table")
        lines.append(escape(line))
    return "<pre>" + "\n".join(lines) + "</pre>" if lines else ""


def _since_title(name: str, value: Number | None, result: Change | None, launch: DateValue | None, now: datetime) -> str:
    result_text = result.render(words=True) if result and result.amount is not None else ""
    if result_text and launch:
        result_text += " since " + format_date(launch, now=now, weekday=False)
    return _join([_value(name, value) or name, result_text])


def cmd_positions(f: CmdPositionsFacts) -> Message:
    if not f.holdings:
        when = format_time(f.first_purchase, scheduled=True) if f.first_purchase else "about 6 pm"
        lines = [f"Hold buys its 25 halal stocks on the first US trading day, {when}."]
        if f.hunting_enabled and f.hunting_holdings:
            lines += ["Hunting · " + count(len(f.hunting_holdings), "stock") + _amount(f.hunting_value, " worth "), _holding_table(f.hunting_holdings)]
        return _reply("No Hold stocks yet" if f.hunting_enabled and f.hunting_holdings else "No stocks yet", lines, mark="⏸️")
    title = _since_title("Hold", f.value, f.since, f.launch_date, f.now)
    lines = []
    if f.prices_stale:
        title = _join([_value("Hold", f.value) or "Hold", "as of last night's close"])
        lines.append("Stock prices aren't loading right now. The table shows last night's values.")
    else:
        n = f.stock_count if f.stock_count is not None else len(f.holdings)
        lines.append(_join([count(n, "stock") + _amount(f.stocks_value, " worth "), _amount(f.cash, suffix=" in cash")]))
        known = [row for row in _holdings_sorted(f.holdings) if row.pct is not None]
        if known:
            best, worst = known[0], known[-1]
            lines.append(f"Best {symbol(best.symbol)} {percent(best.pct, signed=True)} · worst {symbol(worst.symbol)} {percent(worst.pct, signed=True)}")
        lines.append("Each stock: worth now · change since it was bought")
    lines.append(_holding_table(f.holdings))
    if f.hunting_enabled and f.hunting_holdings:
        lines.append("Hunting · " + count(len(f.hunting_holdings), "stock") + _amount(f.hunting_value, " worth "))
        lines.append(_holding_table(f.hunting_holdings))
    if f.next_rebalance:
        lines.append(f"Next rebalance: {relative_date(f.next_rebalance, now=f.now)}, {ny_time(f.next_rebalance)}")
    return _reply(title, lines, mark="⚠️" if f.prices_stale else "✅")


def _collapsed(title: str, lines: Sequence[str]) -> str:
    return "<blockquote expandable>" + escape(title) + "\n" + "\n".join(lines) + "</blockquote>" if lines else ""


def cmd_crypto(f: CmdCryptoFacts) -> Message:
    title = _since_title("Crypto", f.value, f.since, f.launch_date, f.now)
    mark = "✅"
    if f.paused:
        title = _join([_value("Crypto", f.value) or "Crypto", "paused by its safety rule" if f.paused == "safety" else "paused by you"])
        mark = "⏸️"
    elif f.failed:
        title = _join([_value("Crypto", f.value) or "Crypto", "last night's check didn't run"])
        mark = "⚠️"
    held = f.coins_held if f.coins_held is not None else len(f.holdings)
    holding_line = (count(held, "coin") + " held" if held else "No coins held") + f" (max {f.max_coins})"
    lines = [_join([holding_line, _amount(f.cash, suffix=" in cash")]), _holding_table(f.holdings, coin=True)]
    if f.prices_stale:
        lines.append("Coin prices aren't loading right now. Values are from the last saved check.")
        mark = "⚠️"
    if f.paused:
        lines.extend(["Coins are still sold when their trend turns down. No new coins.", "To restart buying: /resume_crypto"])
        return _reply(title, lines, mark=mark)
    if f.failed:
        reason = "Coin prices wouldn't load." if f.cause_code == "prices" else cause_phrase(f.cause_code, domain="crypto").capitalize() + "."
        lines.append(reason + " Next try " + _next_crypto(f.next_check, f.now))
        return _reply(title, lines, mark=mark)
    if not held:
        lines.append("It buys a coin whenever its trend is up." if f.entry_mode == "fixed_list"
                     else "It buys a coin on the night its trend turns up.")
    comparisons = []
    if f.gap is not None:
        comparisons.append(comparison(f.gap, "the followed coins" if f.entry_mode == "fixed_list"
                                      else "the top-20 coins"))
    if f.bitcoin_pct is not None:
        comparisons.append("Bitcoin " + percent(f.bitcoin_pct, signed=True))
    if comparisons and f.launch_date:
        lines.append(f"Since {format_date(f.launch_date, now=f.now, weekday=False)}: " + _join(comparisons))
    up = f.up_count if f.up_count is not None else (sum(t.trend == "up" for t in f.trends) if f.trends else None)
    if up is not None:
        lines.append(f"{up} of the {f.universe_count} followed coins are trending up"
                     if f.entry_mode == "fixed_list"
                     else f"{up} of this month's {f.universe_count} coins are trending up")
    if f.not_bought:
        lines.append("Not bought last night: " + ", ".join(f"{symbol(item.symbol, coin=True)} ({cause_phrase(item.cause_code, domain='crypto_skip')})" for item in f.not_bought))
    lines.append("Next check: " + _next_crypto(f.next_check, f.now))
    trends = []
    for item in f.trends:
        text = "no data" if item.trend == "no_data" else item.trend
        if item.trend != "no_data" and item.days is not None:
            text += " for " + count(item.days, "day")
        trends.append(f"{symbol(item.symbol, coin=True)} · {text}" + (" · held" if item.held else ""))
    lines.append(_collapsed(f"The {f.universe_count} followed coins" if f.entry_mode == "fixed_list"
                            else f"This month's {f.universe_count} coins", trends))
    return _reply(title, lines, mark=mark)


def cmd_trades(f: CmdTradesFacts) -> Message:
    start = _local_date(f.now) - timedelta(days=29)
    rows = sorted((row for row in f.trades if start <= _local_date(row.at) <= _local_date(f.now) and _aware(row.at) <= _aware(f.now)), key=lambda row: _aware(row.at), reverse=True)
    if not rows:
        next_line = "Hold trades next on " + relative_date(f.next_rebalance, now=f.now) + " · " if f.next_rebalance else ""
        return _reply("Recent trades", ["No trades in the last 30 days.", next_line + "Crypto checks every night about 3 am."])
    groups: dict[tuple[date, str, int | None, str | None], list[TradeRow]] = {}
    for row in rows[:40]:
        groups.setdefault((_local_date(row.at), row.group, row.idea_id, row.run_id), []).append(row)
    lines = []
    for (day, group, idea_id, _), trades in groups.items():
        group_name = {"rebalance": "monthly rebalance", "halal": "halal sale", "Crypto": "Crypto", "Hunting": "Hunting"}[group]
        if group == "Hunting" and idea_id is not None:
            group_name += f" · idea #{idea_id}"
        lines.append(relative_date(day, now=f.now) + " · " + group_name)
        table = []
        for row in sorted(trades, key=lambda row: (row.side != "Sold", -(row.amount or 0), row.symbol)):
            if not _has_money(row.amount):
                continue
            name = row.symbol.split("/", 1)[0].split(":", 1)[0] if group == "Crypto" else row.symbol
            # Side and symbol together form the first logical column.
            first = f"{row.side:<6} {' '.join(name.split())[:6]:<6}"
            text = first + f"{money(row.amount):>8}"
            if row.side == "Sold" and row.pct is not None:
                text += f"{percent(row.pct, signed=True):>7}"
            if len(text) > 30:
                raise ValueError("A trade amount cannot fit in a 30-character table")
            table.append(escape(text))
        if table:
            lines.append("<pre>" + "\n".join(table) + "</pre>")
    lines.append("For sales: what it brought · result against what it cost.")
    if len(rows) > 40:
        lines.append("Older trades are on the dashboard.")
    return _reply("Recent trades", lines)


def _problem_lines(problem: HealthProblem, now: datetime) -> list[str]:
    prefix = f"Since {relative_date(problem.since, now=now)}, {format_time(problem.since)}: " if problem.since else ""
    if problem.cause_code == "valuation_unavailable":
        names = join_list(problem.symbols, coin=problem.strategy == "Crypto") or "a holding"
        period = (" for " + count(problem.days, "day" if problem.strategy == "Crypto" else "trading day")
                  if problem.days is not None else "")
        return [prefix + f"{problem.strategy}: no usable price for {names}{period}.",
                "Its daily value cannot be fully checked. Protective sales are still attempted."]
    if problem.kind == "memory":
        amount = f" ({_rounded(problem.amount_gb, 1):.1f} GB)" if problem.amount_gb is not None else ""
        return [prefix + f"Memory use is high{amount}. A restart clears it."]
    if problem.kind == "disk":
        fact = f"The computer has {_rounded(problem.amount_gb, 1):.1f} GB of disk left." if problem.amount_gb is not None else "The computer is almost full."
        return [prefix + fact + " Please free some space."]
    if problem.kind == "crypto":
        text = "Coin prices wouldn't load" if problem.cause_code == "prices" else cause_phrase(problem.cause_code, domain="crypto").capitalize()
        if problem.tries is not None:
            text += f" on all {problem.tries} tries"
        return [prefix + text + ". Next try tonight about 3 am. " + (FIX_LINE if problem.severity == "alarm" else NOTHING_LINE)]
    reason = cause_phrase(problem.cause_code, domain="hold" if problem.kind == "stock" else "health")
    if problem.symbol:
        reason += " (" + symbol(problem.symbol) + ")"
    actions = {"fix": FIX_LINE, "resume": "To restart buying: " + _resume(problem.strategy),
               "retry": NOTHING_LINE, "restart": "Please restart the bot.", "free_space": "Please free some space."}
    action = actions[problem.action]
    if problem.kind == "stock":
        return [prefix + reason, f"{problem.strategy} can't trade until it's fixed. " + action]
    return [prefix + reason + ". " + action]


def _health_job(name: str, job: HealthJob, now: datetime) -> str:
    if job.state == "unknown":
        return ""
    if job.state == "blocked":
        return name + ": blocked"
    if job.state == "paused":
        return name + ": not today (all buying is paused)"
    if job.state == "waiting":
        return name + ": waiting for /resume"
    if name == "Crypto check":
        if job.at is None:
            text = "didn't run last night" if job.state == "missed" else ""
        elif job.state == "missed":
            text = f"last ran {relative_date(job.at, now=now)} at {format_time(job.at)}"
        else:
            text = "ran at " + format_time(job.at)
        if job.next_at:
            text = _join([text, "next " + _next_crypto(job.next_at, now)])
    elif name == "Halal check":
        text = "didn't finish today" if job.state == "missed" else f"done {relative_date(job.at, now=now)} at {format_time(job.at)}" if job.at else ""
        if job.next_at:
            text = _join([text, "next " + relative_date(job.next_at, now=now) + " " + format_time(job.next_at, scheduled=True)])
    else:
        text = "done " + relative_date(job.at, now=now) if job.at else ""
        if job.next_at:
            text = _join([text, "next " + relative_date(job.next_at, now=now)])
    return name + ": " + text if text else ""


def cmd_health(f: CmdHealthFacts) -> Message:
    alarms = sum(item.severity == "alarm" for item in (*f.problems, *f.summary_messages))
    warnings = sum(item.severity == "warning" for item in f.summary_messages)
    missed = any(job.state == "missed" for job in (f.crypto, f.halal, f.rebalance))
    mark = "🚨" if alarms or not f.running else "⚠️" if f.problems or warnings or missed else "⏸️" if f.paused else "✅"
    status = "Bot is running" if f.running else "Bot is not running"
    if alarms:
        title = status + f" · {alarms} {'thing needs' if alarms == 1 else 'things need'} you"
    elif len(f.problems) == 1 and f.problems[0].kind == "crypto":
        title = status + " · Crypto didn't run last night"
    elif f.problems or warnings:
        title = status + " · " + count(len(f.problems) + warnings, "heads-up", "heads-ups")
    elif f.crypto.state == "missed":
        title = status + " · Crypto didn't run last night"
    elif missed:
        title = status + " · a check didn't finish today"
    elif f.paused:
        title = status + " · buying is paused"
    elif f.running:
        title = status + " · everything on time"
    else:
        title = status
    problems = [line for item in f.problems for line in _problem_lines(item, f.now)]
    lines = []
    if len(problems) > 5:
        inside, outside = [], []
        for line in problems:
            if "/" in line:
                outside.append(line)
            else:
                inside.append(line)
        lines.append(_collapsed("Open problems", inside))
        lines.extend(outside)
    else:
        lines.extend(problems)
    lines.extend(item.html for item in f.summary_messages if item.html)
    if f.last_life:
        lines.append("Last sign of life: " + duration(_aware(f.now) - _aware(f.last_life)) + " ago")
    lines.extend([_health_job("Crypto check", f.crypto, f.now), _health_job("Halal check", f.halal, f.now), _health_job("Monthly rebalance", f.rebalance, f.now)])
    connections = []
    for name, ok in (("Alpaca", f.alpaca_ok), ("internet", f.internet_ok), ("records", f.records_ok)):
        if ok is not None:
            connections.append(name + (" OK" if ok else " not working"))
    if connections:
        lines.append("Connections: " + _join(connections))
    if f.paused:
        text = "Buying: paused by you"
        if f.paused_since:
            text += f" since {relative_date(f.paused_since, now=f.now)}, {format_time(f.paused_since)}"
        lines.append(text + " · /resume")
    else:
        lines.append("Buying: on")
    return _reply(title, lines, mark=mark)


def cmd_pause_resume_reply(f: CmdPauseResumeReplyFacts) -> Message:
    if f.in_progress:
        lines = ["The request is still being carried out."]
        if f.action == "pause":
            lines.append("Buying is paused while it is saved.")
        return _reply("Pause still in progress" if f.action == "pause" else "Resume still in progress",
                      lines, mark="⏸️" if f.action == "pause" else "⚠️")
    if f.superseded:
        return _reply("Buying stays paused" if f.resume_paused else "Buying is on",
                      ["A newer pause arrived." if f.superseded_by_pause else "A newer request replaced this one."],
                      mark="⏸️" if f.resume_paused else "✅")
    if f.action == "resume" and (f.timed_out or f.failed):
        return _reply("Couldn't restart buying right now",
                      ["It stays paused. Try again in a few minutes." if f.resume_paused else "Buying is already on."], mark="⚠️")
    if f.action == "pause":
        if not f.changed:
            since = "Since " + _date_time(f.since, f.now) + ". " if f.since else ""
            lines = [since + "Nothing changed."]
            if not f.pause_persistent:
                lines.append("Buying is paused, but it is not saved yet. Saving is being retried."
                             if f.pause_save_pending else "A bot restart cancels this pause.")
            lines.append("To undo: /resume")
            return _reply("Buying was already paused", lines, mark="⏸️")
        hold = "Hold buys nothing. A stock that leaves the halal list is still sold."
        lines = ["Crypto still sells a coin when its trend turns down. No new coins.", hold]
        if f.hunting_enabled:
            lines.append("Hunting still closes its ideas. No new ideas.")
        lines.append("Protective sales continue while buying is paused.")
        if not f.pause_persistent:
            lines.append("Buying is paused, but it is not saved yet. Saving is being retried."
                         if f.pause_save_pending else "A bot restart cancels this pause.")
        lines.append("To undo: /resume")
        return _reply("All buying is paused", lines, mark="⏸️")
    if not f.changed:
        return _reply("Buying was already on", ["Nothing changed."], mark="✅")
    lines = []
    job = "this month's rebalance" if f.hold_job == "rebalance" else "halal check"
    if f.hold_due:
        lines.append(f"Hold: {job} starts within 15 min")
    elif f.hold_next:
        lines.append(f"Hold: {job} {relative_date(f.hold_next, now=f.now)} {format_time(f.hold_next, scheduled=True)}")
    lines.append("Crypto: next check " + _next_crypto(f.crypto_next, f.now))
    return _reply("Buying is back on", lines, mark="✅")


def _strategy_input(value: str | None) -> Strategy | None:
    if value is None:
        return None
    choices = {"hold": "Hold", "crypto": "Crypto", "hunting": "Hunting"}
    return choices.get(value.strip().lower())


def _strategy_pointer(action: str, hunting: bool) -> Message:
    commands = f"/{action}_hold · /{action}_crypto"
    if hunting:
        commands += f" · /{action}_hunting"
    return _pointer("Which one?", commands + f" · everything: /{action}")


def _strategy_unstarted(action: str) -> Message:
    return Message(f"<b>The strategies haven't started yet</b>, so there is nothing to {action}.", silent=False, kind="reply")


def _hunting_off_pointer(action: str) -> Message:
    return Message(f"<b>Hunting is switched off</b>, so there is nothing to {action}.", silent=False, kind="reply")


def cmd_pause_sleeve(f: CmdPauseSleeveFacts) -> Message:
    if not f.started:
        return _strategy_unstarted("pause")
    name = _strategy_input(f.strategy)
    if name is None:
        return _strategy_pointer("pause", f.hunting_enabled)
    if name == "Hunting" and not f.hunting_enabled:
        return _hunting_off_pointer("pause")
    if f.in_progress:
        return _reply(f"{name} pause still in progress",
                      ["The request is still being carried out. New buying is paused while it is saved."], mark="⏸️")
    if f.superseded:
        return _reply(f"{name} stays paused" if f.paused else f"{name} is buying again",
                      ["A newer pause arrived." if f.superseded_by_pause else "A newer request replaced this one."],
                      mark="⏸️" if f.paused else "✅")
    if f.already_paused:
        reason = "By you" if f.pause_reason == "manual" else "By its safety rule"
        if f.since:
            reason += ", since " + relative_date(f.since, now=f.now)
        lines = [reason + ". Nothing changed."]
        if not f.pause_persistent:
            lines.append("It is paused, but it is not saved yet. Saving is being retried.")
        return _reply(f"{name} was already paused", lines + ["To undo: " + _resume(name)], mark="⏸️")
    persistence = ("This pause stays on after a restart." if f.pause_persistent else
                   "It is paused, but it is not saved yet. Saving is being retried.")
    if name == "Hold":
        stocks = count(f.holdings, "stock") if f.holdings is not None else "stocks"
        lines = [f"Your {stocks} {'stays' if f.holdings == 1 else 'stay'}. A stock that leaves the halal list or the top 40 is still sold.", "The monthly buying is skipped. " + persistence]
        stops = "no new buying"
    elif name == "Crypto":
        coins = count(f.holdings, "coin") if f.holdings is not None else "coins"
        lines = [f"Your {coins} {'stays' if f.holdings == 1 else 'stay'}. Each is still sold when its trend turns down.", persistence]
        stops = "no new coins"
    else:
        lines = ["Open ideas still close by their own rules.", persistence]
        stops = "no new ideas"
    lines.append("To undo: " + _resume(name))
    return _reply(f"{name} is paused: {stops}", lines, mark="⏸️")


def cmd_resume_sleeve(f: CmdResumeSleeveFacts) -> Message:
    if not f.started:
        return _strategy_unstarted("resume")
    name = _strategy_input(f.strategy)
    if name is None:
        return _strategy_pointer("resume", f.hunting_enabled)
    if name == "Hunting" and not f.hunting_enabled:
        return _hunting_off_pointer("resume")
    if f.in_progress:
        return _reply(f"{name} resume still in progress", ["The request is still being carried out."], mark="⚠️")
    if f.superseded:
        return _reply(f"{name} stays paused" if f.resume_paused else f"{name} is buying again",
                      ["A newer pause arrived." if f.superseded_by_pause else "A newer request replaced this one."],
                      mark="⏸️" if f.resume_paused else "✅")
    if f.timed_out or (f.failed and not f.missing_symbol):
        return _reply(f"Couldn't restart {name} right now",
                      ["It stays paused. Try again in a few minutes." if f.resume_paused else "Buying is already on."], mark="⚠️")
    if not f.was_paused:
        return _reply(f"{name} wasn't paused", ["Nothing changed."], mark="✅")
    if f.missing_symbol:
        return _reply(f"Couldn't restart {name}: no price for {symbol(f.missing_symbol, coin=name == 'Crypto')} right now", ["It stays paused. Try again in a few minutes."], mark="⚠️")
    lines = []
    if _has_money(f.value) and f.limit_pct is not None:
        lines.append(f"Its safety limit now counts from today's value, {money(f.value)}: it pauses again {_limit(f.limit_pct)}% below its next high.")
    if name == "Crypto":
        lines.append("Next check: " + _next_crypto(f.next_at, f.now))
    elif f.next_at:
        when = relative_date(f.next_at, now=f.now) + " " + format_time(f.next_at, scheduled=True)
        lines.append("Next buying: at the monthly rebalance, " + when if name == "Hold" else "Next AI run: " + when)
    return _reply(f"{name} is buying again", lines, mark="✅")


_MARK_LEGEND = "✅ fine · ⚠️ heads-up, nothing to do · 🚨 needs you · ⏸️ paused or off"
_SOUND_LINE = "Only 🚨, halal sales and the launch make a sound, outside 11 pm to 8 am."


def cmd_help(f: CmdHelpFacts | None = None) -> Message:
    f = f or CmdHelpFacts()
    lines = ["/money · your total, today, since launch", "/stocks · the stocks you own, best to worst",
             "/crypto · your coins and this month's coin list", "/trades · recent buys and sells",
             "/health · is the bot running, did today's jobs run", "/pause · stop all buying · /resume · start it again"]
    if f.hunting_enabled:
        lines.append("/hunting · the AI's ideas, open and waiting")
    lines += ["/inbox · things that need you · /done_7 · finish request 7. Urgent requests ring at night."]
    # The blank separator and explanatory marks are deliberate help-text exceptions.
    lines += [_MARK_LEGEND, _SOUND_LINE, "One silent summary every day at 8 am.",
              'All times are Riyadh time. "Today" means since the 8 am summary.']
    message = _reply("What you can ask me", lines)
    return Message(message.html.replace("\n" + _MARK_LEGEND, "\n\n" + _MARK_LEGEND), silent=False, kind="reply")


def start_welcome(f: StartWelcomeFacts | None = None) -> Message:
    f = f or StartWelcomeFacts()
    live = f.account_type == "live"
    crypto = ("Crypto is switched off." if not f.crypto_enabled else
              "Crypto trades in its separate Alpaca paper account." if f.crypto_mode == "alpaca_paper" else
              "Crypto is practice money I keep track of myself.")
    return _reply("I trade your live account with real money." if live else "I trade a practice account for you.", [
        "Hold: 25 halal stocks. Once a month I rebalance them: I sell the ones that fell out of my top picks and buy the new ones.",
        "Crypto: up to 10 of the 20 most-traded coins, checked every night about 3 am."
        if f.crypto_enabled else "Crypto: switched off.",
        "Hunting: ideas an AI finds in the news." + (" Switched on." if f.hunting_enabled else " Switched off for now."),
        f"Hold and Hunting trade in your Alpaca {f.account_type} account. {crypto}",
        _MARK_LEGEND, _SOUND_LINE, "One silent summary every day at 8 am.",
        "Start with /money · everything else: /help",
    ])


def _one_edit(left: str, right: str) -> bool:
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        differences = [i for i, (a, b) in enumerate(zip(left, right, strict=True)) if a != b]
        return len(differences) == 1 or (len(differences) == 2 and differences[1] == differences[0] + 1 and left[differences[0]] == right[differences[1]] and left[differences[1]] == right[differences[0]])
    short, long = (left, right) if len(left) < len(right) else (right, left)
    return any(short == long[:i] + long[i + 1:] for i in range(len(long)))


def unknown_command(f: UnknownCommandFacts) -> Message:
    if not f.authorized:
        return _fragment()
    command = " ".join(f.command.split())
    shown = escape(cut(command, 80))
    names = ["money", "stocks", "crypto", "trades", "health", "pause", "resume", "help"]
    if f.hunting_enabled:
        names.append("hunting")
    typed = command.removeprefix("/").split("@", 1)[0].lower()
    matches = [name for name in names if len(typed) >= 3 and _one_edit(typed, name)]
    tail = f"{shown}. Did you mean /{matches[0]}?" if len(matches) == 1 else f"{shown}. Try /money or /help."
    return _pointer("I don't know", tail)


def cmd_signals() -> Message:
    return _pointer("That command is retired.", "Which coins are trending up or down is in /crypto.")


def _hunting_off(cash: Number | None) -> Message:
    return _reply("Hunting is switched off for now", [
        _amount(cash, "Its ", " stays in cash and is not invested."),
        "Switching it on is a settings change: ask Claude.",
    ], mark="⏸️")


def _move_line(move: HuntingMove) -> str:
    reasons = {"hold": "Hold owns it", "hunting": "Hunting owns it", "unseen": "the AI never looked at it",
               "too_small": "an idea existed, too small to buy", "not_chosen": "looked at, not chosen",
               "waiting": "an idea is waiting for its trigger"}
    return f"{symbol(move.symbol)} {percent(move.pct, signed=True)} · {reasons[move.reason]}"


def cmd_theses(f: CmdThesesFacts) -> Message:
    if not f.enabled:
        return _hunting_off(f.cash)
    title = _value("Hunting", f.value) or "Hunting"
    if f.ideas:
        title += " · " + count(len(f.ideas), "idea")
        if f.open_result and f.open_result.amount is not None:
            title += " · " + f.open_result.render(words=True) + " on the open ones"
    else:
        title += " · no open ideas"
    lines = []
    for idea in f.ideas:
        line = f"#{idea.idea_id} {_plain_ai(idea.title, 40)}"
        if idea.waiting:
            line += " · waiting for its trigger"
        else:
            if idea.result and idea.result.amount is not None:
                line += " · " + idea.result.render()
            elif idea.result and idea.result.pct is not None:
                line += " · " + percent(idea.result.pct, signed=True)
            if idea.days is not None:
                line += f" · day {idea.days}"
        lines.append(line + f" · /idea_{idea.idea_id}")
    if f.market_closed:
        lines.append("AI today: no runs (US market is closed)")
    else:
        ai = count(f.runs, "run") if f.runs is not None else ""
        if f.failed_runs:
            ai += (", " if ai else "") + f"{f.failed_runs} failed"
            if f.failure_code:
                ai += ": " + cause_phrase(f.failure_code, domain="hunting")
        cost = ""
        if _has_money(f.spent):
            cost = money(f.spent, ai_cost=True)
            if _has_money(f.budget):
                cost += " of " + money(f.budget)
            cost += " used"
        ai = _join([ai, cost])
        if f.next_run:
            ai = _join([ai, "next run " + format_time(f.next_run, scheduled=True)])
        if ai:
            lines.append("AI today: " + ai)
    held = hunt_cap_warning(HuntCapWarningFacts(limits=f.limits, enabled=True))
    if held.html:
        lines.append(held.html)
    secondary = []
    secondary_title = ""
    if f.rejections:
        rejected = []
        for item in f.rejections:
            if item.cause_code in ("cap_run", "cap_day") and item.limit is not None:
                reason = f"the limit of {item.limit} ideas is reached"
            else:
                reason = cause_phrase(item.cause_code, domain="hunting", limit=item.limit)
            label = symbol(item.symbol) if item.symbol else f"Idea #{item.idea_id}" if item.idea_id is not None else _plain_ai(item.title, 40) if item.title else "An idea"
            rejected.append(f"{label} ({reason})")
        if len(rejected) <= 3:
            lines.append("Not bought today: " + ", ".join(rejected))
        else:
            secondary_title = "Not bought today"
            secondary.extend(rejected)
    if f.moves:
        if secondary:
            secondary.append("Biggest moves this week")
        else:
            secondary_title = "Biggest moves this week"
        secondary.extend(_move_line(item) for item in sorted(f.moves, key=lambda m: abs(_decimal(m.pct)), reverse=True))
    if secondary:
        lines.append(_collapsed(secondary_title, secondary))
    if f.paused:
        lines.append("To restart buying: /resume_hunting")
    return _reply(title, lines, mark="⏸️" if f.paused else "✅")


def _history_line(event: IdeaHistoryEvent, now: datetime) -> str:
    first = relative_date(event.at, now=now) + ", " + format_time(event.at) + " · "
    if event.kind == "kept":
        return first + "the AI checked it and kept it"
    if event.kind == "extended":
        return first + "the AI extended it once"
    line = event.kind
    if event.shares is not None:
        line += " " + share_number(event.shares)
    if event.symbol:
        line += " " + symbol(event.symbol)
    line += _amount(event.amount, " for ")
    if event.kind == "sold" and event.result and event.result.amount is not None:
        line += " · " + event.result.render() + " vs what they cost"
    return first + line


def cmd_thesis(f: CmdThesisFacts) -> Message:
    if not f.enabled:
        return _hunting_off(f.cash)
    if not f.found:
        return _pointer(f"I can't find idea #{f.idea_id}.", "Your ideas: /hunting")
    lines = [_plain_ai(f.title)]
    if f.state == "waiting":
        if f.trigger:
            lines.append("Waits for: " + _plain_ai(f.trigger, 200, lower=True))
        if f.symbols:
            lines.append("Then buys: " + ", ".join(symbol(item) for item in dict.fromkeys(f.symbols)))
        if f.end_date:
            lines.append("Gives up on " + relative_date(f.end_date, now=f.now) + " if that hasn't happened")
        return _reply(f"Idea #{f.idea_id}: waiting, nothing bought yet", lines, mark="✅")
    title = f"Idea #{f.idea_id}: "
    if f.state == "closed":
        title += "closed"
        if f.result and f.result.amount is not None:
            title += ", " + f.result.render(words=True)
    else:
        title += f.result.render(words=True) if f.result and f.result.amount is not None else "open"
    if f.days is not None:
        title += " after " + count(f.days, "day")
    names = ", ".join(symbol(item) for item in dict.fromkeys(f.symbols))
    if f.state == "closed":
        lines.append("Why it was closed: " + _close_reason(f.close_reason, f.max_days) + ".")
        lines.append(_join(["Held " + names if names else "", _amount(f.amount, suffix=" put in"), _amount(f.proceeds, suffix=" came back")]))
        if f.result and f.result.amount is not None:
            lines.append("Result: " + f.result.render() + " vs what they cost")
    else:
        if f.story:
            lines.append("Why: " + _plain_ai(f.story, 200, lower=True))
        lines.append(_join(["Holds " + names if names else "", _amount(f.amount, suffix=" put in")]))
        if f.wrong_if:
            lines.append("Sells if: " + _plain_ai(f.wrong_if, 120, lower=True))
        if f.end_date:
            end = "Ends by " + relative_date(f.end_date, now=f.now)
            if f.days_left is not None:
                end += " (" + count(f.days_left, "day") + " left)"
            lines.append(end)
    if f.history:
        lines.append(_collapsed("History", [_history_line(event, f.now) for event in sorted(f.history, key=lambda item: _aware(item.at))]))
    return _reply(title, lines, mark="✅")


def cmd_judge(f: CmdThesesFacts) -> Message:
    return cmd_theses(f)


def cmd_unauthorized_and_errors(f: CmdUnauthorizedAndErrorsFacts) -> Message:
    if not f.authorized:
        return _fragment()
    reasons = {"alpaca": "Alpaca didn't answer.", "prices": "Prices wouldn't load.",
               "records": "I couldn't read my records.", "network": "The connection didn't answer."}
    known = f.cause_code in reasons
    reason = reasons.get(f.cause_code, "Something went wrong on my side.")
    action = "If it keeps happening: /health" if known else "If it keeps happening: paste this message into Claude."
    return _reply("Couldn't get that right now", [reason + " Try again in a minute.", action], mark="⚠️")


# Owner console messages are separate from the existing trading catalogue.
def owner_request(row: dict) -> Message:
    """An owner-authored plain-text action, escaped only at the HTML boundary."""
    lines = ["Needs you: " + escape(row["title"])]
    if row.get("detail"):
        lines.append(escape(row["detail"]))
    lines.extend(f"{number}. {escape(step)}" for number, step in enumerate(row.get("steps", ()), 1))
    lines.append(f"/done_{row['id']} when finished")
    urgent = row.get("urgency") == "urgent"
    return Message("\n".join(lines), silent=not urgent, key=f"owner-request:{row['id']}",
                   severity="alarm" if urgent else "warning",
                   metadata={"owner_request": row["id"], "urgent_request": urgent})


def cmd_inbox(rows: Sequence[dict]) -> Message:
    if not rows:
        return Message("Nothing needs you.", kind="reply")
    lines = [f"{number}. {escape(row['title'])} · /done_{row['id']}"
             for number, row in enumerate(rows, 1)]
    return Message("<b>Things that need you</b>\n" + "\n".join(lines), kind="reply")


def cmd_request_done(row: dict | None, *, already_closed: bool = False) -> Message:
    if row is None:
        text = "That request wasn't found. Open requests: /inbox"
    elif already_closed:
        text = f"Request {row['id']} is already {row['status']}."
    else:
        text = "Done: " + escape(row["title"]) + "."
    return Message(text, kind="reply")


def requests_summary(requests_open: int) -> Message:
    """Reserve a primary summary line so optional context yields its space."""
    if not requests_open:
        return Message("", kind="fragment")
    return Message(f"{count(requests_open, 'thing')} {'needs' if requests_open == 1 else 'need'} you: /inbox", kind="fragment",
                   metadata={"owner_requests": True})


def backup_problem(*, recovered: bool = False) -> Message:
    if recovered:
        return _push("✅", "The daily backup is saved", [], "backup:fixed", silent=True)
    return _push("⚠️", "The daily backup couldn't be saved", [
        "Your stocks, coins and cash are untouched.",
        "I'll try again in an hour.", NOTHING_LINE,
    ], "backup:failed", silent=True)
