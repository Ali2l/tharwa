"""Measurement-only analyst test, pre-registered on 2026-11-28.

These fixed thresholds describe evidence; no trading code consumes the verdict.
Returns are fractions, while pick percentiles are on a 0--100 scale.
"""
from __future__ import annotations

import math
from datetime import UTC, date, datetime, time, timedelta
from numbers import Integral, Real

import pandas as pd

from mrmrktkt.core.scheduler import ET, is_trading_day

REGISTERED = "2026-11-28"
MIN_IDEAS = 10
MIN_COMPARABLES = 100
PERCENTILE_PASS = 55
PERCENTILE_FAIL = 45
ASSUMED_COST_BPS = 5.0


def finite(value) -> bool:
    try:
        return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        return False


def finite_sum(values):
    """Overflow is unavailable evidence, never a decisive measurement."""
    try:
        result = math.fsum(values)
        return result if finite(result) else None
    except (OverflowError, ValueError):
        return None


def json_safe(value):
    """Optional reporting data must always survive strict JSON serialization."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, Real):
        return (int(value) if isinstance(value, Integral) else float(value)) if finite(value) else None
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    return None


def daily_frame(closes: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(closes, pd.DataFrame):
        return pd.DataFrame()
    frame = closes.copy()
    index = pd.DatetimeIndex(frame.index)
    frame.index = (index.tz_convert(ET) if index.tz is not None else index).date
    if frame.index.has_duplicates:
        raise ValueError("Duplicate daily close dates")
    return frame.sort_index()


def trading_day(day: date) -> bool:
    return is_trading_day(datetime.combine(day, time(12), ET))


def prior_session(day: date) -> date:
    while not trading_day(day):
        day -= timedelta(days=1)
    return day


def _sessions(start: date, end: date) -> list[date]:
    days = []
    while start <= end:
        if trading_day(start):
            days.append(start)
        start += timedelta(days=1)
    return days


def _window_return(frame, symbol, start, end, *, full=False):
    if end < start or symbol not in frame or start not in frame.index or end not in frame.index:
        return None
    days = _sessions(start, end) if full else [start, end]
    values = frame[symbol].reindex(days)
    if not len(values) or any(not finite(value) or value <= 0 for value in values):
        return None
    result = float(values.iloc[-1] / values.iloc[0] - 1)
    return result if finite(result) else None


def pick_percentile(closes, listed, start, end, actual_return, *,
                    min_comparables=MIN_COMPARABLES, membership="current") -> dict:
    """Share of all listed stocks beaten over exact, fully covered US sessions.

    The chosen stocks stay in the population. Ties within 1e-12 count half.
    The adjustable minimum exists for small arithmetic fixtures; production is 100.
    """
    symbols = sorted(set(listed))
    try:
        frame = daily_frame(closes)
        returns = [_window_return(frame, symbol, start, end, full=True) for symbol in symbols]
    except (TypeError, ValueError, KeyError):
        returns = [None] * len(symbols)
    comparable = [value for value in returns if value is not None]
    result = {"value": None, "included": len(comparable),
              "excluded": len(symbols) - len(comparable), "membership": membership,
              "reason": None}
    if len(comparable) < min_comparables:
        result["reason"] = "too_few_comparables"
    elif not finite(actual_return):
        result["reason"] = "return_unavailable"
    else:
        wins = math.fsum(.5 if math.isclose(actual_return, value, rel_tol=1e-12, abs_tol=1e-12)
                         else float(actual_return > value) for value in comparable)
        result["value"] = wins / len(comparable) * 100
    return result


def fill_totals(events) -> tuple[float | None, float | None, dict]:
    """Replay one owned round trip in UTC order, including recorded cash fees.

    Timestamp-free arithmetic callers retain their supplied order. Evidence with
    timestamps must provide a valid timestamp for every fill.
    """
    if not isinstance(events, list):
        return None, None, {}
    fills = []
    for event in events:
        if not isinstance(event, dict):
            return None, None, {}
        if event.get("kind") == "fill":
            fills.append(event)
    if any("at" in event for event in fills):
        def timestamp(event):
            value = event["at"]
            value = datetime.fromisoformat(value) if isinstance(value, str) else value
            if not isinstance(value, datetime):
                raise TypeError("Invalid fill timestamp")
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

        try:
            fills = sorted(fills, key=timestamp)
        except (ValueError, TypeError, KeyError, OverflowError):
            return None, None, {}
    buys, sells, held, quantities = [], [], {}, {}
    completed = False
    for event in fills:
        if completed:
            return None, None, {}
        fill = event.get("detail")
        if not isinstance(fill, dict):
            return None, None, {}
        shares, price, fees = fill.get("shares"), fill.get("average_price"), fill.get("fees", 0)
        if (not finite(shares) or shares <= 0 or not finite(price) or price <= 0
                or not finite(fees) or fees < 0 or fill.get("side") not in ("buy", "sell")):
            return None, None, {}
        symbol = fill.get("symbol")
        if not isinstance(symbol, str) or not symbol:
            return None, None, {}
        buying = fill["side"] == "buy"
        if not buying and symbol not in quantities:
            return None, None, {}
        owned = quantities.get(symbol, 0.0)
        tolerance = 4 * max(math.ulp(owned), math.ulp(shares))
        if not buying and shares - owned > tolerance:
            return None, None, {}
        value = shares * price + fees if buying else shares * price - fees
        if not finite(value):
            return None, None, {}
        (buys if buying else sells).append(value)
        held.setdefault(symbol, []).append(shares if buying else -shares)
        amounts = held[symbol]
        quantity = finite_sum(amounts)
        if quantity is None:
            return None, None, {}
        if not buying and abs(quantity) <= tolerance:
            quantity = 0.0
        if quantity < 0:
            return None, None, {}
        if quantity > 0:
            quantities[symbol] = quantity
        else:
            quantities.pop(symbol, None)
        completed = bool(buys) and not quantities
    bought, sold = finite_sum(buys), finite_sum(sells)
    return (bought, sold, quantities) if bought is not None and sold is not None else (None, None, {})


def excess_after_cost(excess, events, intents, assumed_cost_bps=ASSUMED_COST_BPS):
    """Subtract estimated executed-side costs, weighted by actual fill dollars.

    A cumulative intent can own several incremental fill events. Applying its
    bps to each incremental notional charges the executed quantity only once.
    Existing real fees in the original return remain untouched.
    """
    invested, _, _ = fill_totals(events)
    if (not finite(excess) or not invested or not finite(assumed_cost_bps)
            or assumed_cost_bps < 0):
        return None
    costs = []
    for event in events:
        if event.get("kind") != "fill":
            continue
        fill = event["detail"]
        order_id = fill.get("client_order_id")
        intent = intents.get(order_id, {}) if isinstance(intents, dict) and isinstance(order_id, str) else {}
        cost = intent.get("cost") if isinstance(intent, dict) else None
        bps = cost.get("expected_real_cost_bps") if isinstance(cost, dict) else None
        bps = bps if finite(bps) and bps >= 0 else assumed_cost_bps
        costs.append(fill["shares"] * fill["average_price"] * bps / 10_000)
    total_cost = finite_sum(costs)
    if total_cost is None:
        return None
    result = float(excess - total_cost / invested)
    return result if finite(result) else None


def wait_value(closes, symbols, start, end, actual_return) -> dict:
    """Equal-weight distinct proposal picks, prior close on nontrading boundaries."""
    result = {"buy_at_once_return": None,
              "actual_return": float(actual_return) if finite(actual_return) else None,
              "wait_value": None}
    symbols = sorted(set(symbols))
    if not symbols or end < start:
        return result
    try:
        frame = daily_frame(closes)
        start, end = prior_session(start), prior_session(end)
        returns = [_window_return(frame, symbol, start, end) for symbol in symbols]
    except (TypeError, ValueError, KeyError):
        return result
    if any(value is None for value in returns):
        return result
    total = finite_sum(returns)
    if total is None:
        return result
    result["buy_at_once_return"] = total / len(returns)
    if result["actual_return"] is not None:
        value = result["actual_return"] - result["buy_at_once_return"]
        result["wait_value"] = value if finite(value) else None
    return result


def analyst_summary(verdict: str, facts: dict) -> str:
    """One or two plain-English sentences, using only the available facts."""
    def money(amount):
        return f"${amount:,.2f}" if abs(amount) < 10 else f"${amount:,.0f}"

    def sane_count(value):
        return isinstance(value, Integral) and not isinstance(value, bool) and value >= 0

    prefix = {"too_early": "Too early to say", "adds_value": "The analyst adds value",
              "worse": "The analyst did worse",
              "no_evidence": "No evidence that the analyst adds value yet"}[verdict]
    count = facts.get("closed_ideas")
    count = count if sane_count(count) else None

    def coverage(key):
        value = facts.get(key)
        return value if count is not None and sane_count(value) and value <= count else None

    def qualifier(measured):
        if measured is None:
            return " (coverage unknown)"
        return f" (measured for {measured} of {count} ideas)" if measured < count else ""

    percentile_count, excess_count = coverage("percentile_count"), coverage("excess_count")
    percentile = facts.get("mean_pick_percentile")
    dollars = facts.get("dollars_above_sp500")
    mean_excess = facts.get("mean_excess_after_cost")
    incomplete = verdict == "no_evidence" and count is not None and count >= MIN_IDEAS and (
        percentile_count != count or excess_count != count
        or not all(finite(value) for value in
                   (percentile, dollars, facts.get("mean_excess_after_cost")))
    )
    if incomplete:
        prefix = "No verdict yet: measurements are incomplete"
    if count is not None and count >= 10 ** 400:
        return f"{prefix}."  # The count alone cannot fit, even with shorter wording.
    if verdict == "too_early":
        beginning = (f"Too early to say: {count} of the {MIN_IDEAS} finished ideas needed."
                     if count else f"Too early to say: no idea has finished yet ({MIN_IDEAS} are needed).")
    else:
        beginning = f"{prefix}: {count} finished ideas."
    if count is None:
        beginning = ("Too early to say" if verdict == "too_early" else "No verdict yet") + \
            ": the number of finished ideas is unknown."
    elif incomplete:
        beginning = f"No verdict yet: {count} finished ideas, but measurements are incomplete."
    has_percentile = count != 0 and percentile_count != 0 and (
        percentile_count is not None or finite(percentile))
    has_excess = count != 0 and excess_count != 0 and (
        excess_count is not None or finite(dollars) or finite(mean_excess))

    def measured_ideas(measured):
        return f"{measured} of {count} ideas" if measured is not None else "its ideas"

    def comparison(measured, action, available):
        result = f"{measured_ideas(measured)} {action}"
        if measured is None:
            result += qualifier(measured)
        return result if available else result + ", but the result is not available"

    measurements, compact = [], []
    if has_percentile:
        ranked = comparison(percentile_count, "could be ranked against the stock list", finite(percentile))
        measurements.append(
            f"its picks beat {percentile:.0f}% of the stocks it could have chosen" + qualifier(percentile_count)
            if finite(percentile) else ranked)
        compact.append(ranked)
    elif percentile_count == 0 and has_excess:
        missing = "its picks could not yet be ranked against the stock list"
        measurements.append(missing)
        compact.append(missing)
    earned = None
    if has_excess:
        compared = comparison(excess_count, "were compared with the S&P 500",
                              finite(dollars) or finite(mean_excess))
        if finite(dollars):
            earned = ("it matched the S&P 500" if dollars == 0 else
                      f"it earned {money(abs(dollars))} {'more' if dollars > 0 else 'less'} than the S&P 500")
            earned += qualifier(excess_count)
            measurements.append(earned)
        elif finite(mean_excess) and finite(points := abs(mean_excess) * 100):
            relative = ("its ideas were level with the S&P 500" if mean_excess == 0 else
                        f"its ideas were {'ahead of' if mean_excess > 0 else 'behind'} the S&P 500 "
                        f"by {points:.1f} percentage points on average")
            measurements.append(relative + qualifier(excess_count))
        else:
            measurements.append(compared)
        compact.append(compared)
    elif excess_count == 0 and has_percentile:
        missing = "no idea could yet be compared with the S&P 500"
        measurements.append(missing)
        compact.append(missing)

    if count and not measurements:
        unmeasured = f"None of the {count} finished ideas could be measured yet."
        beginning = f"{beginning} {unmeasured}" if len(beginning) + len(unmeasured) < 400 else unmeasured
    if len(beginning) > 400:
        beginning = f"{prefix}."
    spend = facts.get("api_spend_usd")

    def sentence(included, *, paid=False, short=False):
        summary = beginning
        if included:
            detail = ", and ".join(included)
            if short:
                detail = detail.replace("of the stocks it could have chosen", "of available stocks")
            detail = f"So far {detail}" if verdict == "too_early" else detail[0].upper() + detail[1:]
            summary += f" {detail}."
        if paid:
            if included:
                connector = " against" if earned in included else ", with"
                summary = f"{summary[:-1]}{connector} {money(spend)} paid for the analyst."
            else:
                summary += f" The analyst has cost {money(spend)} so far."
        return summary

    paid = finite(spend)
    for short in (False, True):
        candidate = sentence(measurements, paid=paid, short=short)
        if len(candidate) <= 400:
            return candidate
    alternatives = [measurements]
    for index, measurement in enumerate(compact):
        alternative = measurements.copy()
        alternative[index] = measurement
        alternatives.append(alternative)
    alternatives.append(compact)
    for included in alternatives:
        for with_cost in (paid, False):
            for short in (False, True):
                candidate = sentence(included, paid=with_cost, short=short)
                if len(candidate) <= 400:
                    return candidate
    # Preserve both measurement counts before the longer verdict or analyst bill.
    beginning = f"{prefix}."
    candidate = sentence(compact)
    return candidate if len(candidate) <= 400 else beginning


def analyst_verdict(ideas, api_spend_usd) -> dict:
    """Evaluate the fixed rule on all finished ideas that actually bought.

    Callers supply that cohort; explicitly provisional rows are ignored. Missing
    measurements remain visible in counts and cannot establish a pass or failure.
    """
    rows = [row for row in ideas if isinstance(row, dict) and not row.get("provisional", False)]
    excesses = [float(row["excess_after_cost"]) for row in rows if finite(row.get("excess_after_cost"))]
    percentiles = [float(row["pick_percentile"]) for row in rows
                   if finite(row.get("pick_percentile")) and 0 <= row["pick_percentile"] <= 100]
    waits = [float(value) for row in rows
             if isinstance(row.get("wait_value"), dict)
             and finite(value := row["wait_value"].get("wait_value"))]

    def mean(values):
        total = finite_sum(values)
        return total / len(values) if values and total is not None else None

    money_complete = all(finite(row.get("invested_usd")) and row["invested_usd"] > 0
                         and finite(row.get("excess_after_cost")) for row in rows)
    dollars = finite_sum(row["invested_usd"] * row["excess_after_cost"] for row in rows) if money_complete else None
    spend = float(api_spend_usd) if finite(api_spend_usd) and api_spend_usd >= 0 else None
    count = len(rows)
    facts = {"closed_ideas": count, "ideas_needed": max(0, MIN_IDEAS - count),
             "excess_count": len(excesses), "percentile_count": len(percentiles), "wait_count": len(waits),
             "mean_excess_after_cost": mean(excesses), "mean_pick_percentile": mean(percentiles),
             "mean_wait_value": mean(waits), "dollars_above_sp500": dollars, "api_spend_usd": spend,
             "net_usd": finite_sum([dollars, -spend]) if dollars is not None and spend is not None else None}
    waits_complete = all(row.get("wait_value") is None or (
        isinstance(row["wait_value"], dict) and all(finite(row["wait_value"].get(key))
            for key in ("buy_at_once_return", "actual_return", "wait_value"))) for row in rows)
    complete = (money_complete and waits_complete and dollars is not None and len(excesses) == count
                and len(percentiles) == count and facts["mean_excess_after_cost"] is not None
                and facts["mean_pick_percentile"] is not None)
    verdict = "no_evidence"
    if count < MIN_IDEAS:
        verdict = "too_early"
    elif complete:
        if facts["mean_excess_after_cost"] > 0 and facts["mean_pick_percentile"] >= PERCENTILE_PASS \
                and spend is not None and dollars > spend:
            verdict = "adds_value"
        elif facts["mean_excess_after_cost"] < 0 and facts["mean_pick_percentile"] < PERCENTILE_FAIL:
            verdict = "worse"
    return {"verdict": verdict, "summary": analyst_summary(verdict, facts), "facts": facts}
