"""Pure projections of v2 ledger rows and durable reporting snapshots."""
from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from statistics import median

from mrmrktkt.core.scheduler import ET, is_trading_day
from mrmrktkt.crypto_swing.positions import is_dust
from mrmrktkt.dashboard.hold_why import hold_whys
from mrmrktkt.sleeves.costs import quote_usability, trade_cost

SLEEVE_NAMES = ("hold", "hunt", "crypto")


def _number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return value if math.isfinite(float(value)) else None
    except (OverflowError, TypeError, ValueError):
        return None


def _positive(value):
    value = _number(value)
    return value if value is not None and value > 0 else None


def _sum(values):
    values = [_number(value) for value in values]
    if not values or any(value is None for value in values):
        return None
    try:
        return _number(math.fsum(values))
    except OverflowError:
        return None


def _return(value, baseline):
    value, baseline = _number(value), _positive(baseline)
    return _number((value / baseline - 1) * 100) if value is not None and baseline else None


def _iso(value):
    if isinstance(value, datetime):
        value = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return _iso(datetime.fromisoformat(value)) if "T" in value or " " in value else value
        except ValueError:
            return value
    return None


def _clean(value):
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_clean(item) for item in value]
    if isinstance(value, (datetime, date)):
        return _iso(value)
    if isinstance(value, float):
        return _number(value)
    return value


def _payload(row, *, strict=False):
    value = row.get("content_snippet", row.get("detail", {}))
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            if strict:
                raise
            return {}
    return value if isinstance(value, dict) else {}


def _cost_summary(orders, *, unreadable_orders=0):
    referenced = [row for row in orders if row["spread_bps"] is not None]
    reference_value = _sum(row["traded_usd"] for row in referenced)
    expected_dollars = _sum(row["traded_usd"] * row["expected_real_cost_bps"] / 10000
                            for row in referenced)
    widest = {}
    for row in referenced:
        widest[row["symbol"]] = max(widest.get(row["symbol"], 0), row["spread_bps"])
    wide_quotes = [row for row in orders if row["ref"]["reason"] == "wide_quote"]
    rejected_widest = {}
    for row in wide_quotes:
        spread = quote_usability(row["ref"]["bid"], row["ref"]["ask"], 0)["spread_bps"]
        rejected_widest[row["symbol"]] = max(rejected_widest.get(row["symbol"], 0), spread)
    return {
        "orders": len(orders), "orders_with_reference": len(referenced),
        "orders_wide_quote": len(wide_quotes),
        "wide_quotes": [{"symbol": symbol, "spread_bps": spread}
                        for symbol, spread in sorted(rejected_widest.items(),
                                                     key=lambda item: (-item[1], item[0]))[:5]],
        "unreadable_orders": unreadable_orders,
        "traded_usd": _sum(row["traded_usd"] for row in orders) if orders else 0,
        "median_spread_bps": median(row["spread_bps"] for row in referenced) if referenced else None,
        "value_weighted_expected_real_cost_bps": (
            expected_dollars / reference_value * 10000
            if reference_value and expected_dollars is not None else None),
        "expected_real_cost_usd": expected_dollars,
        "paper_cost_vs_mid_usd": _sum(row["cost_vs_mid_usd"] for row in referenced),
        "worst": [{"symbol": symbol, "spread_bps": spread}
                  for symbol, spread in sorted(widest.items(), key=lambda item: (-item[1], item[0]))[:5]],
    }


def costs(events, *, as_of):
    """Measure booked stock orders using their saved pre-submission references only."""
    orders = []
    unreadable = {"hold": 0, "hunt": 0}
    for event in sorted(events, key=lambda row: (_iso(row.get("created_at")) or "",
                                                _number(row.get("id")) or 0), reverse=True):
        if event.get("source") not in ("v2-hold", "v2-hunt") or event.get("event_type") != "order_intent":
            continue
        try:
            data = _payload(event, strict=True)
        except (ValueError, TypeError):
            unreadable[event["source"].removeprefix("v2-")] += 1
            continue
        quantity, price = _positive(data.get("filled_quantity")), _positive(data.get("filled_price"))
        symbol, side = data.get("symbol"), data.get("side")
        if not quantity or not price or side not in ("buy", "sell") or not isinstance(symbol, str) or not symbol:
            continue
        traded_usd = _positive(quantity * price)
        if traded_usd is None:
            continue
        reference = data.get("ref")
        reference = reference if isinstance(reference, dict) else {}
        age_seconds = reference.get("age_seconds")
        if "age_seconds" not in reference:
            # Legacy references predate saved evaluation age. The event records
            # intent creation; taken_at only records the shared batch fetch.
            try:
                created_at = datetime.fromisoformat(_iso(event.get("created_at")))
                quote_at = datetime.fromisoformat(_iso(reference.get("quote_at")))
                age_seconds = (created_at - quote_at).total_seconds()
            except (TypeError, ValueError, OverflowError):
                age_seconds = None
        bid, ask = reference.get("bid"), reference.get("ask")
        if bid is None and ask is None and reference.get("reason") == "invalid_quote":
            # JSON-safe storage turns nonfinite prices into nulls. Preserve the
            # invalid observation marker rather than mistaking it for no quote.
            bid = math.nan
        usability = quote_usability(bid, ask, age_seconds)
        ref = {"bid": _number(reference.get("bid")), "ask": _number(reference.get("ask")),
               "mid": _number(reference.get("mid")), "usable": usability["usable"],
               "reason": usability["reason"]}
        # Recompute from durable facts: a malformed cost object must not invent coverage.
        cost = trade_cost(side, price, quantity, {**ref, "age_seconds": age_seconds})
        if ref["usable"] and cost["spread_bps"] is None:
            ref.update(usable=False, reason="invalid_quote")
        orders.append({
            "at": _iso(event.get("created_at")), "strategy": event["source"].removeprefix("v2-"),
            "symbol": symbol, "side": side, "quantity": quantity, "fill_price": price,
            "traded_usd": traded_usd, "ref": ref, **cost,
        })
    summary = {"overall": _cost_summary(orders, unreadable_orders=sum(unreadable.values()))}
    summary.update({name: _cost_summary([row for row in orders if row["strategy"] == name],
                                       unreadable_orders=unreadable[name])
                    for name in ("hold", "hunt")})
    return _clean({"as_of": _iso(as_of), "summary": summary, "orders": orders[:200]})


def _daily_rows(daily):
    grouped = defaultdict(dict)
    for row in daily:
        day = _iso(row.get("date"))
        if day and row.get("sleeve"):
            grouped[row["sleeve"]][day[:10]] = {**row, "date": day[:10]}
    return {name: sorted(rows.values(), key=lambda r: r["date"])
            for name, rows in grouped.items()}


def _crypto_metadata(events):
    result = {}
    for event in sorted(events, key=lambda e: (e.get("id") or 0, _iso(e.get("created_at")) or "")):
        if event.get("source") == "v2-monitor" and event.get("event_type") == "crypto_benchmark":
            day = str(event.get("headline") or "").removeprefix("crypto:")
            result[day] = _payload(event)
    return result


def _index(row, name, metadata, field="benchmark_index"):
    if name == "crypto":
        key = "btc_complete" if field == "btc_index" else "benchmark_complete"
        if row["date"] in metadata and not metadata[row["date"]].get(key):
            return None
    return _positive(row.get(field))


def _valuation(positions, prices, cash):
    values = [_number(cash)]
    for position in positions:
        price, quantity = _positive(prices.get(position.get("symbol"))), _number(position.get("quantity"))
        values.append(_number(quantity * price) if quantity is not None and price else None)
    return _sum(values)


def _unused_allocations(accounts, grouped, positions, transactions):
    """Only identify untouched cash, never infer an old value for a traded sleeve."""
    held = {row.get("sleeve") for row in positions if _number(row.get("quantity")) != 0}
    traded = {row.get("sleeve") for row in transactions}
    return {account["name"] for account in accounts
            if not grouped.get(account["name"]) and account["name"] not in held | traded
            and _number(account.get("cash")) is not None
            and _number(account.get("cash")) == _number(account.get("budget"))}


def overview(accounts, daily, positions, prices, config, *, as_of, paused=False,
             market_phase=None, events=(), transactions=()):
    """Use recorded closes for performance and mark unrecorded holdings when possible."""
    grouped, metadata = _daily_rows(daily), _crypto_metadata(events)
    unused = _unused_allocations(accounts, grouped, positions, transactions)
    by_name = {row["name"]: row for row in accounts}
    sleeves = []
    for name in sorted(by_name, key=lambda n: (SLEEVE_NAMES.index(n) if n in SLEEVE_NAMES else 3, n)):
        account, rows = by_name[name], grouped.get(name, [])
        held = [p for p in positions if p.get("sleeve") == name and _positive(p.get("quantity"))]
        value = _number(rows[-1].get("value")) if rows else _valuation(
            held, prices.get(name, {}), account.get("cash"))
        returns = _return(value, account.get("budget")) if rows else None
        benchmark = _return(_index(rows[-1], name, metadata),
                            _index(rows[0], name, metadata)) if len(rows) >= 2 else None
        comparable_return = _return(value, rows[0].get("value")) if len(rows) >= 2 else None
        peak = _positive(account.get("peak_value"))
        from_peak = _return(value, peak) if rows else None
        drawdown = max(0.0, -from_peak) if from_peak is not None else None
        sleeve_config = config.get("crypto_swing" if name == "crypto" else name) or {}
        sleeves.append({
            "name": name, "enabled": bool(sleeve_config.get("enabled", False)),
            "state": account.get("state"), "state_reason": account.get("state_reason") or "",
            "value": value, "cash": _number(account.get("cash")), "share_pct": None,
            "return_pct": returns, "benchmark_return_pct": benchmark,
            "relative_pts": comparable_return - benchmark
            if comparable_return is not None and benchmark is not None else None,
            "drawdown_pct": drawdown, "positions_count": len(held),
            "sparkline": [_number(row.get("value")) for row in rows[-60:]],
        })
    total = _sum(row["value"] for row in sleeves)
    weighted = []
    for row in sleeves:
        row["share_pct"] = row["value"] / total * 100 if total and row["value"] is not None else None
        weighted.append(0.0 if row["name"] in unused
                        else row["share_pct"] * row["benchmark_return_pct"] / 100
                        if row["share_pct"] is not None and row["benchmark_return_pct"] is not None else None)
    recorded = [row["total"] for row in history(accounts, daily, events=events,
                                               positions=positions, transactions=transactions)["points"]
                if row["total"] is not None]
    change = recorded[-1] - recorded[-2] if len(recorded) >= 2 else None
    started = [_iso(account.get("started_at")) for account in accounts if account.get("started_at")]
    return _clean({
        "as_of": _iso(as_of),
        "bot": {"state": "paused" if paused else "running", "market_phase": market_phase,
                "v2_enabled": bool(config.get("enabled", False))},
        "total": {"value": total, "day_change": change,
                  "day_change_pct": _return(recorded[-1], recorded[-2]) if change is not None else None,
                  "return_pct_since_start": _return(total, _sum(a.get("budget") for a in accounts)),
                  "benchmark_return_pct": _sum(weighted)
                  if any(row["benchmark_return_pct"] is not None for row in sleeves) else None,
                  "started_at": min(started) if started else None},
        "sleeves": sleeves,
    })


def hunt_view(rows, prices, *, as_of, price_dates=None):
    """Project owned stocks using the overview's official valuation and ledger basis."""
    from mrmrktkt.dashboard.hunt_positions import (
        holding_dates,
        owned_positions,
        reconcile_position,
    )
    from mrmrktkt.hunt.store import thesis_gain_state

    config = rows["config"].get("hunt", {})
    account = next((row for row in rows["accounts"] if row["name"] == "hunt"), {})
    positions = [row for row in rows["positions"]
                 if row.get("sleeve") == "hunt" and _positive(row.get("quantity"))]
    daily = _daily_rows(rows["daily"]).get("hunt", [])
    cash = _number(account.get("cash"))
    value = (_number(daily[-1].get("value")) if daily else
             _valuation(positions, prices, cash))
    theses = {row["id"]: row for row in rows.get("theses", [])}
    histories = defaultdict(list)
    for event in rows.get("thesis_events", []):
        histories[event["thesis_id"]].append({**event, "at": _iso(event.get("at")) or ""})
    gains = {identity: thesis_gain_state(idea.get("proposal") or {}, histories[identity])
             for identity, idea in theses.items()}
    observed = defaultdict(set)
    for identity, events in histories.items():
        for event in events:
            detail = event.get("detail") or {}
            if event.get("kind") == "gain_mark":
                observed[identity].update(symbol for symbol, gain in detail.get("gains", {}).items()
                                          if _number(gain) is not None)
            elif (event.get("kind") == "fill" and detail.get("side") == "sell"
                  and _positive(detail.get("shares")) and _positive(detail.get("average_price"))):
                observed[identity].add(detail.get("symbol"))
    owners = owned_positions(theses.values(), rows.get("thesis_events", []), rows.get("transactions", []))
    holdings = []
    basis = []
    for position in sorted(positions, key=lambda row: row["symbol"]):
        symbol, price = position["symbol"], _positive(prices.get(position["symbol"]))
        for lot in reconcile_position(position, owners.get(symbol, [])):
            quantity, cost = lot["quantity"], _number(lot["cost"])
            position_value = _number(quantity * price) if price is not None else None
            pnl = _number(position_value - cost) if position_value is not None and cost is not None else None
            idea = theses.get(lot["idea_id"])
            proposal = (idea.get("proposal") or {}) if idea else {}
            state = gains[idea["id"]] if idea else {}
            gain = next((item for item in state.get("position_gains", []) if item["symbol"] == symbol), {})
            gain_known = idea is not None and symbol in observed[idea["id"]]
            days, eligible = holding_dates(lot["bought_at"], as_of, config.get("min_hold_days", 5))
            holdings.append({
                "symbol": symbol, "quantity": quantity,
                "avg_cost": cost / quantity if cost is not None else None,
                "last_price": price, "price_date": (price_dates or {}).get(symbol),
                "value": position_value,
                "weight_pct": position_value / value * 100
                if position_value is not None and _positive(value) else None,
                "pnl": pnl, "pnl_pct": pnl / cost * 100 if pnl is not None and _positive(cost) else None,
                "idea_id": idea["id"] if idea else None,
                "idea_title": proposal.get("title"), "idea_status": idea.get("status") if idea else None,
                "conviction": proposal.get("conviction"),
                "learning_period": rows.get("learning_periods", {}).get(idea.get("run_id")) if idea else None,
                "bought_at": _iso(lot["bought_at"]), "days_held": days, "may_sell_from": eligible,
                "highest_gain_pct": gain.get("highest_gain_pct") if gain_known else None,
                "expected_gain_pct": state.get("expected_gain_pct"),
                "target_reached": symbol in state.get("target_reached_symbols", [])
                if state.get("expected_gain_pct") is not None and gain and gain_known else None,
            })
            basis.append(cost)
    invested = _sum(row["value"] for row in holdings) if holdings else 0.0
    cost_basis = _sum(basis) if basis else 0.0
    pnl = invested - cost_basis if invested is not None and cost_basis is not None else None
    return _clean({
        "as_of": _iso(as_of), "value": value, "cash": cash, "invested_value": invested,
        "cost_basis": cost_basis, "pnl": pnl,
        "pnl_pct": pnl / cost_basis * 100 if pnl is not None and _positive(cost_basis) else None,
        "positions": holdings,
        "ideas": {"open": sum(idea.get("status") in ("pending_entry", "open", "closing") for idea in theses.values()),
                  "waiting": sum(idea.get("status") == "waiting" for idea in theses.values()),
                  "closed": sum(idea.get("status") in ("closed", "rejected") for idea in theses.values())},
        "rule": {"min_hold_days": config.get("min_hold_days", 5),
                 "max_hold_days": config.get("max_hold_days", 60),
                 "max_open": config.get("max_open_theses", 8),
                 "conviction_pct": config.get("conviction_pct", {"low": 1.0, "medium": 2.0, "high": 3.0})},
    })


def sleeve_history(name, daily, *, events=()):
    metadata = _crypto_metadata(events)
    return {"name": name, "points": [
        {"date": row["date"], "value": _number(row.get("value")),
         "cash": _number(row.get("cash")), "benchmark_index": _index(row, name, metadata),
         "btc_index": _index(row, name, metadata, "btc_index") if name == "crypto" else None}
        for row in _daily_rows(daily).get(name, [])
    ]}


def history(accounts, daily, *, events=(), positions=(), transactions=()):
    grouped, metadata = _daily_rows(daily), _crypto_metadata(events)
    unused = _unused_allocations(accounts, grouped, positions, transactions)
    by_name = {account["name"]: account for account in accounts}
    names = [account["name"] for account in accounts]
    by_date = {name: {row["date"]: row for row in grouped.get(name, [])} for name in names}
    dates = sorted({day for rows in by_date.values() for day in rows})
    funding = _sum(_number(a.get("budget")) for a in accounts)
    points, carried = [], {}
    for day in dates:
        values = {name: _number(by_date[name].get(day, {}).get("value")) for name in names}
        for name in names:
            if day in by_date[name]:
                carried[name] = by_date[name][day]
        effective = {name: _number(carried[name].get("value")) if name in carried
                     else _number(by_name[name].get("cash")) if name in unused else None
                     for name in names}
        total, weighted = _sum(effective.values()), []
        for name in names:
            row, first = carried.get(name), next(iter(by_date[name].values()), None)
            benchmark = 0.0 if name in unused else _return(
                _index(row, name, metadata), _index(first, name, metadata)) if row and first else None
            weighted.append(0.0 if effective[name] == 0 else effective[name] / total * benchmark
                            if total and effective[name] is not None and benchmark is not None else None)
        benchmark = _sum(weighted)
        points.append({"date": day, "total": total, "sleeves": values,
                       "benchmark_value": _number(funding * (1 + benchmark / 100))
                       if points and funding is not None and benchmark is not None else None})
    return {"points": points}


def next_rebalance_date(today, month_complete):
    """Return the scheduled session, including an overdue current-month session."""
    today = date.fromisoformat(_iso(today)[:10])
    day = today.replace(day=1)
    if month_complete:
        day = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    while not is_trading_day(datetime.combine(day, time(12), ET)):
        day += timedelta(days=1)
    return day.isoformat()


def _snapshot_order(snapshot):
    return (snapshot.get("date") or "", _iso(snapshot.get("_created_at")) or "",
            snapshot.get("_event_id") or 0)


def _derived_rebalance(transactions, events):
    runs = [item for item in activity(transactions, (), events,
                                     limit=len(transactions) + len(events))
            if item["sleeve"] == "hold" and item["kind"] == "rebalance"
            and item["detail"]["transactions"]]
    if not runs:
        return None

    def run_date(item):
        run = item["detail"]["run_id"]
        try:
            return datetime.strptime(run, "%Y%m%d").date().isoformat()
        except (ValueError, TypeError):
            at = datetime.fromisoformat(item["at"])
            return at.astimezone(ET).date().isoformat()

    latest = max(runs, key=lambda item: (run_date(item), item["at"] or ""))
    grouped, intents = defaultdict(list), {}
    for event in events:
        if event.get("source") == "v2-hold" and event.get("event_type") == "order_intent":
            intents[event.get("headline")] = _payload(event)
    for row in latest["detail"]["transactions"]:
        grouped[(row["side"], row["symbol"])].append(row)
    fills = []
    for (side, symbol), rows in sorted(grouped.items()):
        quantity = _sum(row["quantity"] for row in rows)
        cost = _sum(row["quantity"] * row["price"] if _number(row.get("price")) is not None
                    else None for row in rows)
        ids = {row.get("client_order_id") for row in rows}
        reasons = {intents.get(row.get("client_order_id"), {}).get("reason") or row.get("note") or ""
                   for row in rows}
        fills.append({"symbol": symbol, "side": side, "quantity": quantity,
                      "price": cost / quantity if cost is not None and quantity else None,
                      "client_order_id": next(iter(ids)) if len(ids) == 1 else None,
                      "reason": next(iter(reasons)) if len(reasons) == 1 else ""})
    return {"date": run_date(latest), "bought": [row for row in fills if row["side"] == "buy"],
            "sold": [row for row in fills if row["side"] == "sell"], "unfilled": [], "notes": []}


def hold_view(positions, prices, snapshot, *, today, month_complete, cash=None,
              ranking_snapshot=None, transactions=(), events=(), cfg=None):
    from mrmrktkt.core.config import HoldSleeveConfig

    settings = HoldSleeveConfig().model_dump()
    settings.update(cfg.model_dump() if hasattr(cfg, "model_dump") else cfg or {})
    scheduled = next_rebalance_date(today, month_complete)
    rule = {"group_size": settings["size_group"], "holdings": settings["holdings"],
            "keep_rank": settings["keep_rank"], "keep_size_rank": settings["keep_size_rank"],
            "quality": "return on equity",
            "trend": "price change over 12 months, ignoring the latest month", "next_rebalance": scheduled}
    snapshot = snapshot or {}
    ranking_snapshot = ranking_snapshot or {}
    latest = ranking_snapshot if _snapshot_order(ranking_snapshot) > _snapshot_order(snapshot) else snapshot
    selection = latest.get("selection") or {}
    rebalance_selection, report = snapshot.get("selection") or {}, snapshot.get("report") or {}
    held = {p.get("symbol") for p in positions if _positive(p.get("quantity"))}
    candidates = {row["symbol"]: row for row in selection.get("candidates") or [] if row.get("symbol")}
    whys = hold_whys(positions, latest, snapshot, transactions, events, rule)
    value = _valuation(positions, prices, cash)
    holdings = []
    for position in positions:
        symbol = position.get("symbol")
        quantity, cost, price = (_number(position.get("quantity")), _number(position.get("avg_cost")),
                                 _positive(prices.get(symbol)))
        marked = _number(quantity * price) if quantity is not None and price else None
        candidate = candidates.get(symbol, {})
        holdings.append({"symbol": symbol, "quantity": quantity, "avg_cost": cost,
                         "last_price": price, "value": marked,
                         "weight_pct": marked / value * 100 if marked is not None and value else None,
                         "pnl": _number(quantity * (price - cost))
                         if quantity is not None and cost is not None and price else None,
                         "pnl_pct": _return(price, cost), "rank": candidate.get("rank"),
                         "roe": _number(candidate.get("roe")), "momentum": _number(candidate.get("momentum")),
                         "flags": candidate.get("flags") or [], "why": whys[symbol]})
    last = _derived_rebalance(transactions, events) if not snapshot else None
    if snapshot:
        fills = report.get("fills") or []
        notes = list(rebalance_selection.get("notes") or [])
        if report.get("aborted_reason"):
            notes.append(report["aborted_reason"])
        last = {"date": snapshot.get("date"),
                "bought": [fill for fill in fills if fill.get("side") == "buy"],
                "sold": [fill for fill in fills if fill.get("side") == "sell"],
                "unfilled": report.get("unfilled") or [], "notes": notes}
    return _clean({"positions": holdings, "rule": rule,
                   "next_rebalance_date": scheduled,
                   "last_rebalance": last, "ranking_as_of": latest.get("date"), "ranking": [
                       {"rank": row.get("rank"), "symbol": row["symbol"],
                        "weight_pct": _number(row.get("weight_pct")), "roe": _number(row.get("roe")),
                        "momentum": _number(row.get("momentum")), "flags": row.get("flags") or [],
                        "held": row["symbol"] in held}
                       for row in candidates.values()]})


def crypto_view(positions, prices, state, report, *, enabled, mode="paper", assets=None, reserved_cash=None,
                account=None, cfg=None):
    settings = cfg.model_dump() if hasattr(cfg, "model_dump") else cfg or {}
    coins = list(settings.get("coins") or [])
    rule = {"mode": "fixed_list" if coins else "top_coins", "coins": coins,
            "max_positions": settings.get("max_positions", len(coins) or 10),
            "slot_pct": settings.get("slot_pct", 100 / len(coins) if coins else 10.0),
            "entry": "whenever the trend is up" if coins else "on the day the trend turns up"}
    holdings, held = [], set()
    for position in positions:
        pair = position.get("symbol", position.get("pair"))
        price, quantity = _positive(prices.get(pair)), _number(position.get("quantity"))
        if is_dust(pair, quantity, mode=mode, assets=assets):
            continue
        cost = _number(position.get("avg_cost"))
        if quantity is not None and quantity > 0:
            held.add(pair)
        holdings.append({"pair": pair, "quantity": quantity, "avg_cost": cost, "last_price": price,
                         "value": _number(quantity * price) if price and quantity is not None else None,
                         "pnl_pct": _return(price, cost)})
    universe_rows = (state or {}).get("universe") or []
    if coins:
        saved = {row.get("pair"): row for row in universe_rows}
        universe_rows = [dict(saved.get(f"{coin}/USDT", {}), pair=f"{coin}/USDT", volume_rank=None)
                         for coin in coins]
    universe = [{"pair": row.get("pair"),
                 "state": row.get("state") if row.get("state") in ("bull", "bear") else None,
                 "days_since_flip": _number(row.get("days_since_flip")),
                 "held": row.get("pair") in held, "volume_rank": _number(row.get("volume_rank"))}
                for row in universe_rows]
    last = {"date": report.get("date"), "sells": report.get("sells") or [],
            "buys": report.get("buys") or [], "skipped": report.get("skipped") or {},
            "unfilled": report.get("unfilled") or [],
            "attempts": report.get("attempts", 1),
            "universe_skipped": report.get("universe_skipped") or {"count": 0, "examples": {}},
            "aborted_reason": report.get("aborted_reason")} if report else None
    return _clean({"enabled": bool(enabled), "rule": rule,
                   "execution": "alpaca_paper" if mode == "alpaca_paper" else "simulated",
                   "account": account if mode == "alpaca_paper" else None,
                   **({"reserved_cash": _number(reserved_cash)} if reserved_cash is not None else {}),
                   "positions": holdings, "universe": universe, "last_run": last})


def _crypto_account_orders(events, transactions):
    """Join only real-account intents to incremental fills; never show simulated trades."""
    intents, fills = {}, defaultdict(list)
    for event in events:
        if event.get("source") == "v2-crypto" and event.get("event_type") == "order_intent":
            intents[event.get("headline")] = (event, _payload(event))
    for row in transactions:
        if row.get("sleeve") == "crypto" and row.get("side") in ("buy", "sell"):
            fills[row.get("client_order_id")].append(row)
    orders = []
    for client_id, (event, data) in intents.items():
        if data.get("side") not in ("buy", "sell") or not data.get("symbol"):
            continue
        booked = fills.get(client_id, [])
        booking = data.get("booking") or {}
        status = str(booking.get("status") or data.get("status") or "").lower()
        quantity = _sum(row.get("quantity") for row in booked) if booked else _number(booking.get("quantity"))
        filled = _number(booking.get("filled_quantity")) or quantity or 0
        if filled > 0:
            plain = "filled" if status == "filled" else "partly filled"
        elif status == "rejected":
            plain = "rejected"
        elif status in ("not_submitted", "not_accepted", "cancelled", "canceled", "expired"):
            plain = "not sent"
        else:
            plain = "waiting"
        note = {"rejected": "Rejected by Alpaca", "not_submitted": "Order was not submitted",
                "not_accepted": "No accepted order was found",
                "cancelled": "Cancelled without a fill", "canceled": "Cancelled without a fill",
                "expired": "Expired without a fill"}.get(status, "")
        if plain == "partly filled":
            note = "Unfilled remainder cancelled" if status in ("cancelled", "canceled") else "Part of the order filled"
        elif plain == "waiting":
            note = "Waiting for confirmation"
        if data.get("booking_problem"):
            note = "Recorded fill needs attention"
        if booked:
            value = _sum((_number(row.get("quantity")) or 0) * (_number(row.get("price")) or 0)
                         for row in booked)
            price = value / quantity if value is not None and quantity else None
            fee = _sum(row.get("fees") for row in booked)
        elif quantity:
            price, fee = _positive(booking.get("price")), _number(booking.get("fees"))
            value = quantity * price if price else None
        else:
            quantity, price, value, fee = _number(data.get("quantity")), None, _number(data.get("notional")), None
        at = data.get("at") or event.get("created_at")
        orders.append({"at": _iso(at), "symbol": data["symbol"], "side": data["side"],
                       "status": plain, "quantity": quantity, "price": price,
                       "value": value, "fee": fee, "note": note})
    return sorted(orders, key=lambda row: row["at"] or "", reverse=True)[:20]


def crypto_account_view(accounts, positions, prices, events, transactions, summary, *, assets=None):
    """Public account data and strategy bookkeeping share no account identifiers."""
    summary = summary or {}
    strategy = next((row for row in accounts if row.get("name") == "crypto"), {})
    cash = _number(strategy.get("cash"))
    values, dust = [cash], []
    for position in positions:
        if position.get("sleeve") != "crypto":
            continue
        symbol, quantity = position.get("symbol"), _number(position.get("quantity"))
        price = _positive(prices.get(symbol))
        value = quantity * price if quantity is not None and price else None
        values.append(value)
        if is_dust(symbol, quantity, mode="alpaca_paper", assets=assets):
            dust.append({"symbol": symbol, "quantity": quantity, "value": value})
    match = {"ok": None, "checked_at": None, "differences": []}
    for event in events:
        if event.get("source") == "v2-crypto" and event.get("event_type") == "account_reconciliation":
            result = _payload(event)
            match = {"ok": result.get("ok") if isinstance(result.get("ok"), bool) else None,
                     "checked_at": _iso(result.get("checked_at")),
                     "differences": [{"symbol": row.get("symbol"),
                                      "recorded": _number(row.get("recorded")),
                                      "account": _number(row.get("account"))}
                                     for row in result.get("differences") or []]}
    return _clean({"cash": _number(summary.get("cash")), "equity": _number(summary.get("equity")),
                   "stale": bool(summary.get("stale", True)), "strategy_cash": cash,
                   "strategy_value": _sum(values), "match": match,
                   "orders": _crypto_account_orders(events, transactions), "dust": dust})


def _client_run(client_id, sleeve, symbol):
    """Strip the known symbol first: run identifiers and stock symbols may have hyphens."""
    prefix = f"v2-{sleeve}-"
    if not isinstance(client_id, str) or not client_id.startswith(prefix):
        return None
    suffix = f"-{symbol.split('/')[0] if sleeve == 'crypto' else symbol}"
    if not client_id.endswith(suffix):
        return None
    run, separator, sequence = client_id[len(prefix):-len(suffix)].rpartition("-")
    return run if separator and sequence.isdigit() and not re.fullmatch(r"[0-9a-f]{16}", run) else None


def activity(transactions, thesis_events, events, *, theses=(), accounts=(), limit=30):
    """Merge durable facts, counting orders rather than incremental partial fills."""
    items, runs, intents, snapshots = [], {}, {}, {}
    titles = {row.get("id"): (row.get("proposal") or {}).get("title") for row in theses}
    for event in thesis_events:
        if event.get("kind") in ("entry_plan", "close_plan"):
            operation = "entry" if event["kind"] == "entry_plan" else "close"
            for order in (event.get("detail") or {}).get("orders") or []:
                runs[order.get("client_order_id")] = f"{event.get('thesis_id')}-{operation}"
    for event in events:
        kind, data = event.get("event_type"), _payload(event)
        source = event.get("source", "")
        if kind == "order_intent":
            intents[event.get("headline")] = (event, data)
            if data.get("run_id"):
                runs[event.get("headline")] = str(data["run_id"])
        if source == "v2-hold" and kind == "rebalance_snapshot":
            run = str(data.get("run_id") or data.get("date") or event.get("headline"))
            snapshots[("hold", run)] = (event, data)
            for fill in (data.get("report") or {}).get("fills") or []:
                if fill.get("client_order_id"):
                    runs[fill["client_order_id"]] = run
        if source == "v2-crypto" and kind == "daily_report":
            run = str(data.get("date") or event.get("headline")).replace("-", "")
            snapshots[("crypto", run)] = (event, data)
            for fill in [*(data.get("buys") or []), *(data.get("sells") or [])]:
                if fill.get("client_order_id"):
                    runs[fill["client_order_id"]] = run
    grouped = defaultdict(list)
    for tx in transactions:
        if tx.get("side") not in ("buy", "sell") or not _positive(tx.get("quantity")):
            continue
        sleeve, coid, symbol = tx.get("sleeve"), tx.get("client_order_id"), tx.get("symbol", "")
        run = str(tx["run_id"]) if tx.get("run_id") else runs.get(coid)
        run = run or _client_run(coid, sleeve, symbol)
        if run is None:
            intent, data = intents.get(coid, ({}, {}))
            # Old hashed orders lack run metadata; their original intent day is the
            # best available grouping, rather than the later recovery fill day.
            run = (_iso(intent.get("created_at") or tx.get("at")) or "unknown")[:10].replace("-", "")
        grouped[(sleeve, run)].append(tx)
    for key in sorted(set(grouped) | set(snapshots)):
        sleeve, run = key
        txs = grouped.get(key, [])
        event, data = snapshots.get(key, ({}, {}))
        report = data.get("report") or data
        buys = {tx.get("client_order_id") or tx.get("symbol") for tx in txs if tx.get("side") == "buy"}
        sells = {tx.get("client_order_id") or tx.get("symbol") for tx in txs if tx.get("side") == "sell"}
        for side, orders in (("buy", buys), ("sell", sells)):
            fills = (report.get("buys" if side == "buy" else "sells") or []) if sleeve == "crypto" else [
                fill for fill in report.get("fills") or [] if fill.get("side") == side]
            orders.update(fill.get("client_order_id") or fill.get("symbol") for fill in fills)
        if sleeve == "crypto" and not buys and not sells:
            continue
        reasons = [intents.get(tx.get("client_order_id"), ({}, {}))[1].get("reason")
                   or tx.get("note") for tx in txs]
        off_list = bool(reasons) and all(reason == "exit_off_list" for reason in reasons) and not data
        label = ("Off-list exit" if off_list else "Monthly rebalance" if sleeve == "hold"
                 else "Daily crypto run" if sleeve == "crypto" else "Hunting trades")
        at = max([_iso(tx.get("at")) or "" for tx in txs]
                 + [_iso(event.get("created_at")) or data.get("date") or ""])
        items.append({"at": at or None, "sleeve": sleeve,
                      "kind": "off_list_exit" if off_list else "rebalance" if sleeve == "hold"
                      else "daily_run" if sleeve == "crypto" else "trades",
                      "text": f"{label}: bought {len(buys)}, sold {len(sells)}.",
                      "detail": {"run_id": run, "transactions": txs, "report": data or None}})
    for event in thesis_events:
        detail, kind = event.get("detail") or {}, event.get("kind")
        status, previous = detail.get("to"), detail.get("from")
        action = None
        if kind == "status" and status != previous:
            action = {"open": "opened", "closed": "closed", "rejected": "rejected"}.get(status)
            if previous == "waiting" and status == "pending_entry":
                action = "triggered"
        elif kind in ("opened", "closed", "rejected", "triggered"):
            action = kind
        if action:
            title = titles.get(event.get("thesis_id")) or f"#{event.get('thesis_id')}"
            reason = detail.get("reason")
            text = f"Thesis {title} {action}" + (f": {reason}" if reason else "") + "."
            items.append({"at": _iso(event.get("at")), "sleeve": "hunt", "kind": action,
                          "text": text, "detail": event})
    launched = False
    for event in events:
        kind, data = event.get("event_type", ""), _payload(event)
        if kind in ("sleeve_paused", "sleeve_resumed", "global_paused", "global_resumed"):
            sleeve = data.get("sleeve") if kind.startswith("sleeve_") else None
            action = "paused" if kind.endswith("paused") else "resumed"
            label = f"{sleeve.title()} sleeve" if sleeve else "Bot"
            reason = data.get("reason")
            items.append({"at": _iso(event.get("created_at")), "sleeve": sleeve, "kind": action,
                          "text": f"{label} {action}" + (f": {reason}" if reason else "") + ".",
                          "detail": data})
        elif kind in ("launch", "launched"):
            launched = True
            items.append({"at": _iso(event.get("created_at")), "sleeve": None, "kind": "launch",
                          "text": "The v2 bot launched.", "detail": data})
    starts = [_iso(account.get("started_at")) for account in accounts if account.get("started_at")]
    if not launched and starts:
        items.append({"at": min(starts), "sleeve": None, "kind": "launch",
                      "text": "The v2 bot launched.", "detail": {"started_at": min(starts)}})
    return _clean(sorted(items, key=lambda item: item["at"] or "", reverse=True)[:max(0, limit)])


def reports(daily, events, *, accounts):
    metadata, weekly = _crypto_metadata(events), {}
    budgets = {account["name"]: _positive(account.get("budget")) for account in accounts}
    for event in sorted(events, key=lambda e: (e.get("id") or 0, _iso(e.get("created_at")) or "")):
        if event.get("source") == "v2-hunt" and event.get("event_type") == "weekly_report":
            data = _payload(event)
            if data and event.get("acted_on", True):
                weekly[data.get("week_end") or event.get("headline") or ""] = data
    monthly = []
    for name, rows in _daily_rows(daily).items():
        months = defaultdict(list)
        for row in rows:
            months[row["date"][:7]].append(row)
        previous = None
        for month, current in months.items():
            baseline = _number(previous.get("value")) if previous else budgets.get(name)
            last = current[-1]
            values = [baseline, *[_number(row.get("value")) for row in current]]
            worst = None
            if all(value is not None for value in values):
                peak, worst = values[0], 0.0
                for value in values:
                    peak = max(peak, value)
                    if peak > 0:
                        worst = max(worst, (1 - value / peak) * 100)
            comparison_rows = [row for row in current if _index(row, name, metadata) is not None]
            comparison_start = previous if previous else comparison_rows[0] \
                if len(comparison_rows) >= 2 else None
            benchmark = _return(_index(last, name, metadata),
                                _index(comparison_start, name, metadata)) if comparison_start else None
            monthly_row = {"month": month, "sleeve": name,
                           "from": previous["date"] if previous else "budget",
                           "return_pct": _return(last.get("value"), baseline),
                           "benchmark_return_pct": benchmark, "max_drawdown_pct": worst}
            if previous is None and benchmark is not None:
                monthly_row["benchmark_from"] = comparison_start["date"]
            monthly.append(monthly_row)
            previous = last
    return _clean({"weekly": [weekly[week] for week in sorted(weekly, reverse=True)[:12]],
                   "monthly": sorted(monthly, key=lambda row: (-int(row["month"].replace("-", "")),
                                                              row["sleeve"]))})
