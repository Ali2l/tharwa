"""Pure, reconciled intraday valuations from incremental ledger fills and bars."""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from numbers import Real

from mrmrktkt.core.scheduler import ET, get_market_close, is_trading_day

SLEEVES = ("hold", "hunt", "crypto")
RESOLUTION_MINUTES = {"5Min": 5, "15Min": 15, "1Hour": 60}


def utc(value) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise TypeError("Missing timestamp")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def number(value) -> float | None:
    try:
        if isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value):
            return float(value)
    except (OverflowError, TypeError, ValueError):
        pass
    return None


@dataclass
class IntradayPlan:
    start: datetime
    now: datetime
    launch: datetime
    resolution: str = "5Min"
    budgets: dict[str, float] = field(default_factory=dict)
    transactions: list[dict] = field(default_factory=list)
    symbols: dict[str, set[str]] = field(default_factory=lambda: {name: set() for name in SLEEVES})
    reason: str | None = None

    def response(self, points=None) -> dict:
        return {"resolution": self.resolution, "from": self.start.isoformat(),
                "as_of": self.now.isoformat(), "points": points or [], "reason": self.reason}


def _apply(transaction, cash, holdings, purchases=None):
    name, symbol = transaction["sleeve"], transaction["symbol"]
    key = (name, symbol)
    quantity, price = transaction["quantity"], transaction["price"]
    held = holdings.get(key, 0.0)
    if transaction["side"] == "buy":
        cash[name] -= quantity * price + transaction["fees"]
        holdings[key] = held + quantity
        if purchases is not None:
            purchases[key] = (transaction["at"], price)
    else:
        if quantity - held > 1e-6:
            raise ValueError("Saved sales exceed the rebuilt holdings.")
        cash[name] += quantity * price - transaction["fees"]
        # Fractional fills can sum just above a complete sale (0.1 + 0.2 > 0.3).
        # A relative-only tolerance preserves genuinely small absolute positions.
        holdings[key] = 0.0 if math.isclose(held, quantity, rel_tol=1e-12, abs_tol=0) else max(0.0, held - quantity)
    if number(cash[name]) is None or number(holdings[key]) is None:
        raise ValueError("Saved transactions contain invalid financial values.")


def prepare_intraday(accounts, positions, transactions, *, now) -> IntradayPlan:
    """Validate the full ledger and identify instruments held inside the window."""
    now = utc(now)
    plan = IntradayPlan(now, now, now)
    try:
        if not accounts:
            raise ValueError("Strategy starting balances are unavailable.")
        starts, recorded_cash = [], {}
        for account in accounts:
            name = account.get("name")
            budget, cash = number(account.get("budget")), number(account.get("cash"))
            if (name not in SLEEVES or name in plan.budgets or budget is None or budget < 0
                    or cash is None):
                raise ValueError("Strategy balances contain invalid financial values.")
            started = utc(account.get("started_at"))
            if started > now:
                raise ValueError("A strategy start is later than the current time.")
            starts.append(started)
            plan.budgets[name], recorded_cash[name] = budget, cash
        plan.launch = min(starts)
        plan.start = max(plan.launch, now - timedelta(days=30))
        window = now - plan.start
        plan.resolution = "5Min" if window <= timedelta(days=5) else (
            "15Min" if window <= timedelta(days=15) else "1Hour")
        for row in transactions:
            quantity, fees = number(row.get("quantity")), number(row.get("fees", 0))
            if quantity == 0 and fees == 0:
                continue
            if row.get("side") not in ("buy", "sell"):
                raise ValueError("Saved quantity adjustments cannot be valued reliably.")
            price, at = number(row.get("price")), utc(row.get("at"))
            if (row.get("sleeve") not in plan.budgets or not isinstance(row.get("symbol"), str)
                    or not row["symbol"] or quantity is None or quantity <= 0
                    or price is None or price <= 0 or fees is None or fees < 0
                    or at < plan.launch or at > now):
                raise ValueError("Saved transactions contain invalid financial values or dates.")
            plan.transactions.append({**row, "quantity": quantity, "price": price,
                                      "fees": fees, "at": at})
        plan.transactions.sort(key=lambda row: (row["at"], row.get("id") or 0))
        cash, holdings, opened = dict(plan.budgets), {}, {}
        for transaction in plan.transactions:
            key = transaction["sleeve"], transaction["symbol"]
            before = holdings.get(key, 0.0)
            _apply(transaction, cash, holdings)
            if before <= 0 < holdings[key]:
                opened[key] = transaction["at"]
            if before > 0 and holdings[key] <= 0:
                if transaction["at"] >= plan.start and opened[key] <= now:
                    plan.symbols[key[0]].add(key[1])
                opened.pop(key, None)
        for name, symbol in opened:
            plan.symbols[name].add(symbol)
        recorded = {}
        for position in positions:
            key = position.get("sleeve"), position.get("symbol")
            quantity = number(position.get("quantity"))
            if key in recorded or key[0] not in plan.budgets or quantity is None or quantity < 0:
                raise ValueError("Recorded holdings contain invalid quantities.")
            recorded[key] = quantity
        if any(abs(cash[name] - value) > 1 for name, value in recorded_cash.items()):
            raise ValueError("Saved transactions do not match the recorded cash balances.")
        if any(abs(holdings.get(key, 0) - recorded.get(key, 0)) > 1e-6
               for key in holdings.keys() | recorded.keys()):
            raise ValueError("Saved transactions do not match the recorded holdings.")
    except (ValueError, TypeError, OverflowError, KeyError) as exc:
        plan.reason = str(exc) if isinstance(exc, ValueError) else "Saved ledger data is incomplete."
    return plan


def value_intraday(plan: IntradayPlan, bars: dict, daily_values=()) -> dict:
    """Value closes and transactions; malformed bars are absent, never zero prices.

    ``bars`` maps symbols to records with ``at`` (UTC close time) and ``close``.
    Purchase prices bridge the interval before a first available bar. An entirely
    missing instrument history remains unknown instead of inventing a flat curve.
    """
    if plan.reason:
        return plan.response()
    saved_closes = {
        (row["sleeve"], row["date"]): value
        for row in daily_values
        if row.get("sleeve") in ("hold", "hunt")
        and isinstance(row.get("date"), str)
        and (value := number(row.get("value"))) is not None
    }
    stock_symbols = plan.symbols["hold"] | plan.symbols["hunt"]
    saved_close_times = set()
    prices, bar_symbols = {}, {}
    for symbol, rows in bars.items():
        values = {}
        for row in rows:
            try:
                at, price = utc(row.get("at")), number(row.get("close"))
            except (ValueError, TypeError, AttributeError):
                continue
            if price is not None and price > 0 and at <= plan.now:
                values[at] = price
                if plan.start <= at:
                    bar_symbols.setdefault(at, set()).add(symbol)
        times = sorted(values)
        prices[symbol] = (times, [values[at] for at in times])
    cash, holdings, purchases = dict(plan.budgets), {}, {}
    transactions = iter(plan.transactions)
    pending = next(transactions, None)
    transaction_times = {row["at"] for row in plan.transactions if plan.start <= row["at"]}
    interval_minutes = RESOLUTION_MINUTES[plan.resolution]

    def interval(at):
        return at.replace(minute=at.minute // interval_minutes * interval_minutes,
                          second=0, microsecond=0)

    last_transactions = {}
    for at in sorted(transaction_times):
        last_transactions[interval(at)] = at
    last_bars, bar_point_times = {}, set()
    points = []
    for at in sorted({plan.start, plan.now, *bar_symbols, *transaction_times}):
        while pending is not None and pending["at"] <= at:
            _apply(pending, cash, holdings, purchases)
            pending = next(transactions, None)
        cash_endpoint = at == plan.now and not any(quantity > 0 for quantity in holdings.values())
        bar_point = any(
            quantity > 0 and key[1] in bar_symbols.get(at, ())
            for key, quantity in holdings.items()
        )
        if at != plan.start and at not in transaction_times and not cash_endpoint and not bar_point:
            continue
        if bar_point:
            bar_point_times.add(at)
            last_bars[interval(at)] = at
        values = {name: cash.get(name) for name in SLEEVES}
        for key, quantity in holdings.items():
            if quantity <= 0:
                continue
            name, symbol = key
            times, closes = prices.get(symbol, ([], []))
            index = bisect_right(times, at) - 1
            _, purchase_price = purchases[key]
            price = closes[index] if index >= 0 else (
                purchase_price if times else None)
            if price is None or values[name] is None:
                values[name] = None
            else:
                values[name] = number(values[name] + quantity * price)
        local = at.astimezone(ET)
        if (local.time() == get_market_close(local.date()) and is_trading_day(at)
                and stock_symbols.intersection(bar_symbols.get(at, ()))):
            for name in ("hold", "hunt"):
                saved = saved_closes.get((name, local.date().isoformat()))
                if values[name] is not None and saved is not None:
                    values[name] = saved
                    saved_close_times.add(at)
        total = number(sum(values.values())) if all(value is not None for value in values.values()) else None
        points.append({"at": at.isoformat(), "total": total, "sleeves": values})
    # A burst contributes only its final fill, unless an emitted bar already
    # values that interval at the same or a later time. Replay above still uses
    # every fill, and launch, bars, saved closes, and the cash endpoint survive.
    transaction_times = {
        at for bucket, at in last_transactions.items()
        if bucket not in last_bars or last_bars[bucket] < at
    }
    retained_times = {at.isoformat() for at in {
        plan.start, plan.now, *transaction_times, *bar_point_times, *saved_close_times,
    }}
    points = [point for point in points if point["at"] in retained_times]
    if len(points) > 2000:
        required_times = {at.isoformat() for at in transaction_times | saved_close_times}
        required = {0, len(points) - 1} | {
            index for index, point in enumerate(points) if point["at"] in required_times
        }
        optional = [index for index in range(len(points)) if index not in required]
        available = max(0, 2000 - len(required))
        if available and optional:
            stride = math.ceil(len(optional) / available)
            required.update(optional[::stride])
        # Transactions and saved closes survive even if these exceed the cap.
        points = [points[index] for index in sorted(required)]
    return plan.response(points)


def build_intraday(accounts, positions, transactions, bars, *, now, daily_values=()) -> dict:
    """Return the public response without I/O or mutation of any ledger input."""
    return value_intraday(prepare_intraday(accounts, positions, transactions, now=now),
                          bars, daily_values)
