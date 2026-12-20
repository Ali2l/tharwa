"""Read-only attribution of Hunting's ledger holdings to recorded idea fills."""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

from mrmrktkt.core.scheduler import ET, get_market_close, is_trading_day


def utc(value):
    try:
        value = datetime.fromisoformat(value) if isinstance(value, str) else value
        if not isinstance(value, datetime):
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def holding_dates(bought_at, as_of, minimum):
    """Completed sessions for display; eligibility follows Hunting's date-count rule."""
    bought, now = utc(bought_at), utc(as_of)
    if bought is None or now is None:
        return None, None
    first, end = bought.astimezone(ET).date(), now.astimezone(ET).date()
    day, completed, elapsed = first, 0, 0
    minimum = max(0, minimum)
    eligible = first if not minimum else None
    while day < end or eligible is None:
        day += timedelta(days=1)
        if not is_trading_day(datetime.combine(day, time(12), ET)):
            continue
        elapsed += 1
        if day <= end and datetime.combine(day, get_market_close(day), ET) <= now:
            completed += 1
        # Hunt._days counts the current trading date even before its close. Its
        # discretionary-close rule therefore permits this date, not the next one.
        if elapsed >= minimum and eligible is None:
            eligible = day
    return completed, eligible.isoformat()


def _positive(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def owned_positions(theses, events, transactions):
    """Replay incremental fills; an ambiguous ownership history stays unattributed."""
    known = {row["id"] for row in theses}
    ledger_fills = {row["id"]: row for row in transactions
                    if row.get("sleeve") == "hunt" and row.get("id") is not None}
    owned, invalid, seen = {}, set(), {}
    ordered = sorted(events, key=lambda event: (utc(event.get("at")) or datetime.min.replace(tzinfo=UTC),
                                               event.get("id", 0)))
    for event in ordered:
        if event.get("kind") != "fill" or event.get("thesis_id") not in known:
            continue
        detail = event.get("detail") or {}
        if not isinstance(detail, dict):
            continue
        symbol, owner = detail.get("symbol"), event["thesis_id"]
        if not isinstance(symbol, str) or not symbol:
            continue
        transaction_id = detail.get("transaction_id")
        if transaction_id is not None:
            if transaction_id in seen:
                previous_owner, previous_symbol = seen[transaction_id]
                if (owner, symbol) != (previous_owner, previous_symbol):
                    invalid.update((symbol, previous_symbol))
                continue
            seen[transaction_id] = owner, symbol
        transaction = ledger_fills.get(transaction_id)
        if transaction is not None:
            if transaction["symbol"] != symbol or transaction["side"] != detail.get("side"):
                invalid.add(symbol)
                continue
            shares, price, at = transaction["quantity"], transaction["price"], transaction["at"]
        else:
            shares, price, at = detail.get("shares"), detail.get("average_price"), event.get("at")
        if not _positive(shares) or not _positive(price) or utc(at) is None:
            invalid.add(symbol)
            continue
        lot = owned.setdefault((symbol, owner), {"idea_id": owner, "quantity": Decimal(0),
                                                "cost": 0.0, "bought_at": None})
        amount = Decimal(str(shares))
        if detail.get("side") == "buy":
            lot["quantity"] += amount
            lot["cost"] += shares * price
            if lot["bought_at"] is None:
                lot["bought_at"] = utc(at)
        elif detail.get("side") == "sell" and amount <= lot["quantity"]:
            lot["cost"] *= float((lot["quantity"] - amount) / lot["quantity"])
            lot["quantity"] -= amount
        else:
            invalid.add(symbol)
    result = defaultdict(list)
    for (symbol, _), lot in sorted(owned.items()):
        if symbol not in invalid and lot["quantity"] > 0 and math.isfinite(lot["cost"]):
            result[symbol].append({**lot, "quantity": float(lot["quantity"])})
    return result


def reconcile_position(position, lots):
    """Keep ledger quantity/cost authoritative without losing known idea ownership."""
    quantity, cost = position["quantity"], position["quantity"] * position["avg_cost"]
    orphan = {"idea_id": None, "quantity": quantity, "cost": cost, "bought_at": None}
    if not lots:
        return [orphan]
    attributed = sum((Decimal(str(lot["quantity"])) for lot in lots), Decimal(0))
    remaining = Decimal(str(quantity)) - attributed
    # Permit only binary arithmetic roundoff, never a missing fractional share.
    tolerance = 4 * max(math.ulp(quantity), *(math.ulp(lot["quantity"]) for lot in lots))
    if float(remaining) < -tolerance:
        return [orphan]
    raw_cost = math.fsum(lot["cost"] for lot in lots)
    if abs(float(remaining)) <= tolerance:
        if raw_cost <= 0:
            return [orphan]
        # The ledger blends a stock across ideas and retains that average after
        # sales. Allocate its remaining basis in proportion to owned fill costs.
        scale = cost / raw_cost
        reconciled = [{**lot, "cost": lot["cost"] * scale} for lot in lots]
        reconciled[-1]["quantity"] += float(remaining)
        reconciled[-1]["cost"] = cost - math.fsum(lot["cost"] for lot in reconciled[:-1])
        return reconciled
    residual_cost = cost - raw_cost
    if residual_cost <= 0 or not math.isfinite(residual_cost):
        return [orphan]
    return [*lots, {**orphan, "quantity": float(remaining), "cost": residual_cost}]
