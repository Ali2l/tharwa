"""Read-only estimates of stock fill costs against an observed market quote."""
from __future__ import annotations

import math
from collections.abc import Mapping

# IEX is one exchange: sparse quotes such as EOG's 144.92/162.75 on
# 2026-12-01 can imply an 11.6% spread that is not a real market cost.
MAX_PLAUSIBLE_SPREAD_BPS = 100


def quote_usability(bid, ask, age_seconds) -> dict:
    """Classify a saved quote at intent creation, without affecting execution."""
    result = {"usable": False, "reason": "invalid_quote", "spread_bps": None}
    if bid is None and ask is None:
        return {**result, "reason": "no_quote"}
    try:
        if any(not isinstance(value, (int, float)) or isinstance(value, bool)
               for value in (bid, ask)):
            return result
        bid, ask = float(bid), float(ask)
        if any(not math.isfinite(value) or value <= 0 for value in (bid, ask)) or ask < bid:
            return result
        mid = bid / 2 + ask / 2
        if mid <= 0:
            return result
        spread_bps = (ask - bid) / mid * 10_000
    except (TypeError, ValueError, OverflowError):
        return result
    try:
        if (not isinstance(age_seconds, (int, float)) or isinstance(age_seconds, bool)
                or not math.isfinite(float(age_seconds)) or age_seconds > 60):
            return {**result, "reason": "stale_quote"}
        return {"usable": spread_bps <= MAX_PLAUSIBLE_SPREAD_BPS,
                "reason": "wide_quote" if spread_bps > MAX_PLAUSIBLE_SPREAD_BPS else None,
                "spread_bps": spread_bps}
    except (TypeError, ValueError, OverflowError):
        return {**result, "reason": "stale_quote"}


def trade_cost(side: str, fill_price, quantity, ref) -> dict[str, float | None]:
    """Return signed paper slippage and an unsigned half-spread cost estimate.

    Missing or invalid observations never become zero-cost measurements.
    This function has no influence on sizing, order submission or accounting.
    """
    empty = dict.fromkeys(("spread_bps", "cost_vs_mid_bps", "cost_vs_mid_usd",
                           "beyond_quote_bps", "expected_real_cost_bps"))
    try:
        if not isinstance(ref, Mapping) or ref.get("usable") is not True:
            return empty
        quote = quote_usability(ref.get("bid"), ref.get("ask"), ref.get("age_seconds"))
        if not quote["usable"]:
            return empty
        values = (ref["bid"], ref["ask"], fill_price, quantity)
        if any(not isinstance(value, (int, float)) or isinstance(value, bool) for value in values):
            return empty
        bid, ask, price, qty = map(float, values)
        mid = bid / 2 + ask / 2
        if (side not in ("buy", "sell") or ask < bid
                or any(not math.isfinite(n) or n <= 0 for n in (bid, ask, mid, price, qty))):
            return empty
        difference = price - mid if side == "buy" else mid - price
        beyond = max(0.0, price - ask if side == "buy" else bid - price)
        spread = quote["spread_bps"]
        result = {"spread_bps": spread, "cost_vs_mid_bps": difference / mid * 10_000,
                  "cost_vs_mid_usd": difference * qty, "beyond_quote_bps": beyond / mid * 10_000,
                  "expected_real_cost_bps": spread / 2}
        return result if all(math.isfinite(value) for value in result.values()) else empty
    except (KeyError, TypeError, ValueError, OverflowError):
        return empty
