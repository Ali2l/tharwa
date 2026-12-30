"""Pure explanations of Hold ownership, using only durable selections and fills."""
from __future__ import annotations

import math
from datetime import UTC, date, datetime

from mrmrktkt.core.scheduler import ET
from mrmrktkt.sleeves.hold_selection import factor_percentiles

_OUTSIDE_GROUP = "today it is outside the group the bot ranks"
_NO_TREND = "today it has no price trend data, so it cannot be ranked"
_NO_CURRENT_QUALITY = "no current quality data"


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value) else None


def _day(value):
    if isinstance(value, datetime):
        return (value.replace(tzinfo=UTC) if value.tzinfo is None else value).astimezone(ET).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return _day(datetime.fromisoformat(value)) if "T" in value or " " in value else date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _run_day(run):
    try:
        return datetime.strptime(str(run), "%Y%m%d").date()
    except ValueError:
        return _day(run)


def _run_key(run):
    day = _run_day(run)
    return day.strftime("%Y%m%d") if day else str(run or "")


def _factor_rows(snapshot):
    """Legacy percentiles need every saved factor, including explicit nulls."""
    candidates = (snapshot.get("selection") or {}).get("candidates") or []
    values = {}
    for factor in ("roe", "momentum"):
        values[factor] = ({row["symbol"]: _number(row[factor]) for row in candidates}
                          if candidates and all(row.get("symbol") and factor in row for row in candidates) else {})
    quality, trend = factor_percentiles(values["roe"], values["momentum"])
    result = {}
    for row in candidates:
        symbol = row.get("symbol")
        if not symbol:
            continue
        result[symbol] = {key: _number(row.get(key)) for key in ("rank", "roe", "momentum")}
        result[symbol]["of"] = len(candidates)
        for field, ranks in (("quality_better_than_pct", quality), ("trend_better_than_pct", trend)):
            result[symbol][field] = (_number(row[field]) if field in row else
                                     ranks[symbol] * 100 if symbol in ranks else None)
    return result, len(candidates) or None


def _flags(candidate):
    names = {"no_roe": "no_quality_data", "no_momentum": "no_trend_data",
             "no_quality_data": "no_quality_data", "no_trend_data": "no_trend_data"}
    return {names[flag] for flag in candidate.get("flags", []) if flag in names}


def _snapshots(snapshot, events):
    from mrmrktkt.dashboard.v2_views import _payload, _snapshot_order

    saved = []
    for event in events:
        if event.get("source") == "v2-hold" and event.get("event_type") == "rebalance_snapshot":
            data = _payload(event)
            if data:
                saved.append({**data, "_created_at": event.get("created_at"), "_event_id": event.get("id")})
    if snapshot and not any(row == snapshot or (snapshot.get("_event_id") is not None
                           and row.get("_event_id") == snapshot["_event_id"]) for row in saved):
        saved.append(snapshot)
    return sorted(saved, key=_snapshot_order)


def _first_ranking(latest, snapshot, events):
    """Daily rankings are evidence only, never purchase receipts."""
    from mrmrktkt.dashboard.v2_views import _payload, _snapshot_order

    saved = []
    for event in events:
        if event.get("source") == "v2-hold" and event.get("event_type") == "ranking_snapshot":
            data = _payload(event)
            if data:
                saved.append({**data, "_created_at": event.get("created_at"), "_event_id": event.get("id")})
    if latest and latest is not snapshot and not any(row.get("date") == latest.get("date") for row in saved):
        saved.append(latest)
    return min(saved, key=_snapshot_order) if saved else {}


def _purchase_runs(transactions, events, snapshots):
    """Find the opening buy of each still-open ownership episode."""
    from mrmrktkt.dashboard.v2_views import _client_run, _iso, _payload

    intents = {event.get("headline"): (event, _payload(event)) for event in events
               if event.get("source") == "v2-hold" and event.get("event_type") == "order_intent"}

    def run_for(row):
        event, data = intents.get(row.get("client_order_id"), ({}, {}))
        run = row.get("run_id") or data.get("run_id") or _client_run(
            row.get("client_order_id"), "hold", row.get("symbol", ""))
        if not run and event.get("created_at"):
            run = _day(event["created_at"])
        if not run:
            matches = [saved for saved in snapshots if row.get("client_order_id") and any(
                fill.get("client_order_id") == row["client_order_id"]
                for fill in (saved.get("report") or {}).get("fills") or [])]
            if matches:
                run = matches[0].get("run_id") or matches[0].get("date")
        return _run_key(run or _day(row.get("at")))

    rows = [row for row in transactions if row.get("sleeve") == "hold"]
    # Report fills are cumulative. Use only the latest receipt per order, and
    # only for symbols whose transaction history is entirely unavailable.
    recorded = {row.get("symbol") for row in rows}
    fallbacks = {}
    for saved in snapshots:
        for fill in (saved.get("report") or {}).get("fills") or []:
            if fill.get("symbol") in recorded or fill.get("side") not in ("buy", "sell"):
                continue
            run = run_for(fill) or _run_key(saved.get("run_id") or saved.get("date"))
            key = fill.get("client_order_id") or (run, fill.get("symbol"), fill.get("side"))
            fallbacks[key] = {**fill, "sleeve": "hold", "run_id": run,
                              "at": saved.get("_created_at") or saved.get("date")}
    rows.extend(fallbacks.values())
    rows.sort(key=lambda row: (_iso(row.get("at")) or "", row.get("id") or 0))
    balances, openings = {}, {}
    first_run = None
    for row in rows:
        symbol, side, quantity = row.get("symbol"), row.get("side"), _number(row.get("quantity"))
        if not symbol or quantity is None:
            continue
        before = balances.get(symbol, 0.0)
        if side == "adjustment":
            total = _number(row.get("filled_qty_total"))
            balances[symbol] = total if total is not None else before + quantity
        elif side in ("buy", "sell") and quantity > 0:
            run = run_for(row)
            if side == "buy":
                first_run = first_run or run
                if before <= 1e-8:
                    openings[symbol] = {"run": run, "row": row, "fills": []}
                opening = openings.get(symbol)
                if opening and opening["run"] == run:
                    opening["fills"].append(row)
            balances[symbol] = before + (quantity if side == "buy" else -quantity)
        if balances.get(symbol, 0) <= 1e-8:
            openings.pop(symbol, None)
    return openings, first_run


def _purchase_snapshot(opening, snapshots):
    if not opening:
        return {}
    run, row = opening["run"], opening["row"]
    matching = [saved for saved in snapshots
                if _run_key(saved.get("run_id") or saved.get("date")) == run]
    exact = [saved for saved in matching if row.get("client_order_id") and any(
        fill.get("client_order_id") == row["client_order_id"]
        for fill in (saved.get("report") or {}).get("fills") or [])]
    return next(iter(exact or matching), {})


def _pct(value, *, fraction=False, signed=False):
    value = _number(value)
    if value is None:
        return None
    value = value * 100 if fraction else value
    text = f"{value:.1f}" if abs(value) < 10 else f"{value:.0f}"
    return ("+" if signed and value > 0 else "") + text + "%"


def _has_factors(row):
    return any(_number(row.get(key)) is not None for key in ("roe", "momentum"))


def _missing_trend(now, current_flags):
    return "no_trend_data" in current_flags and now.get("momentum") is None


def _dated_factors_sentence(bought, now, status, source_flags, current_flags, keep_rank, holdings):
    """Shorten complete wording before sacrificing any saved factor figures."""
    from mrmrktkt.dashboard.readiness import _format_day

    approximate = bool(bought.get("approx_from"))
    source = bought if approximate else now
    day, approximation_day = _day(bought.get("date")), _day(bought.get("approx_from"))
    roe = _pct(source.get("roe"), fraction=True)
    trend = _pct(source.get("momentum"), fraction=True, signed=True)
    quality = _pct(source.get("quality_better_than_pct"))
    percentile = _pct(source.get("trend_better_than_pct"))
    rank, group = source.get("rank"), source.get("of")
    rank_text = f"{rank:g}" + (f" of {group:g}" if group is not None else "") if rank is not None else None
    current = now.get("rank")
    current_text = f"today it ranks {current:g}" if current is not None else "today"
    current_unranked = _missing_trend(now, current_flags)
    leaving_without_trend = status == "leaving" and current is None and current_unranked
    source_unranked = "no_trend_data" in source_flags and not trend
    changed_quality = (approximate and "no_quality_data" in current_flags
                       and ("no_quality_data" not in source_flags or current_unranked != source_unranked))
    endings = {
        "keep_top": ", so it stays",
        "keep_band": f": it would not be bought now, but is kept at rank {keep_rank} or better",
        "leaving": ", so it will be sold at the next rebalance",
        "off_list": "; it left the halal list and will be sold at the next daily check",
        "unknown": "; no saved ranking is available to explain whether it stays",
    }
    ending = endings[status]
    if status == "leaving" and current is None:
        reason = _NO_TREND if current_unranked else _OUTSIDE_GROUP
        if approximate:
            current_text = reason
        else:
            ending = "; " + reason + ending
    for concise in range(4):
        prefix = ("Bought on " if concise < 2 else "Bought ") + _format_day(day, day) if day else "Purchase date unavailable"
        if not approximate and concise == 0 and bought.get("reason") == "top_25":
            prefix += f" as one of the best {holdings}"
        if approximate:
            saved_day = _format_day(approximation_day, approximation_day)
            lead = (f"ranked {rank_text} on {saved_day}, the first saved ranking" if rank_text else
                    f"the first saved ranking on {saved_day}")
            if concise >= 2:
                lead = f"first saved ranking, {saved_day}" + (f": rank {rank_text}" if rank_text else "")
        elif leaving_without_trend:
            lead = "Current figures"
        else:
            lead = ("Today it ranks " if concise < 2 else "Today rank ") + rank_text if rank_text else "Today"
        factors = []
        verb = "beat" if approximate else "beats"
        if roe:
            label = "ROE" if concise == 3 else "return on equity"
            comparison = f" {verb} {quality}" + (" of the group" if concise == 0 else "") if quality else ""
            factors.append(f"{label} {roe}" + comparison)
        if "no_quality_data" in source_flags:
            if leaving_without_trend and not approximate:
                factors.append(_NO_CURRENT_QUALITY)
            elif "no_trend_data" in source_flags and not trend:
                factors.append("quality and trend data were unavailable")
            elif concise < 2:
                tense = "was" if approximate else "is"
                factors.append(f"its filings gave no usable return on equity, so it {tense} ranked on trend alone")
            else:
                factors.append("ranked on trend alone: filings gave no usable return on equity")
        if trend:
            factors.append(f"12-month trend {trend}" + (f" {verb} {percentile}" if percentile else ""))
        details = lead + (": " + "; ".join(factors) if factors else "")
        current_note = ""
        if changed_quality:
            if leaving_without_trend:
                current_note = _NO_CURRENT_QUALITY
            elif current_unranked:
                current_note = "now quality and trend data were unavailable"
            else:
                current_note = ("now ranked on trend alone: filings gave no usable return on equity" if concise < 3 else
                                "now ranked on trend alone: filings lack usable ROE")
            details += "; " + current_note
        if approximate:
            if concise == 3 and current is not None:
                current_text = f"today rank {current:g}"
            details += "; " + current_text
        sentence = prefix + ("; " if approximate else ". ") + details + ending + "."
        if len(sentence) <= 240:
            return sentence
    # Extreme numeric magnitudes can exceed the budget even with short labels.
    # Drop whole details, never truncate a formatted value or the decision.
    return (prefix + "; " + lead + ("; " + current_note if current_note else "")
            + ("; " + current_text if approximate else "") + ending + ".")


def hold_sentence(bought, now, status, flags=(), *, keep_rank=40, bought_flags=(), holdings=25, now_flags=None):
    """Describe saved purchase and retention facts in at most 240 characters."""
    from mrmrktkt.dashboard.readiness import _format_day

    current_flags = flags if now_flags is None else now_flags
    if bought.get("approx_from") or (not _has_factors(bought) and _has_factors(now)):
        source_flags = bought_flags if bought.get("approx_from") else current_flags
        return _dated_factors_sentence(bought, now, status, source_flags, current_flags, keep_rank, holdings)
    day = _day(bought.get("date"))
    prefix = "Bought on " + _format_day(day, day) if day else "Purchase date unavailable"
    rank, group = bought.get("rank"), bought.get("of")
    if rank is not None:
        prefix += f" at rank {rank:g}" + (f" of {group:g}" if group is not None else "")
    current = now.get("rank")
    leaving_without_trend = status == "leaving" and current is None and _missing_trend(now, current_flags)
    if current is not None:
        rank_text = f"today it ranks {current:g}"
    else:
        rank_text = _NO_TREND if leaving_without_trend else _OUTSIDE_GROUP
    ending = {
        "keep_top": rank_text + ", so it stays",
        "keep_band": rank_text + f": it would not be bought now, but is kept at rank {keep_rank} or better",
        "leaving": rank_text + ", so it will be sold at the next rebalance",
        "off_list": "it left the halal list and will be sold at the next daily check",
        "unknown": "no saved ranking is available to explain whether it stays",
    }[status]
    factors = []
    roe, quality = _pct(bought.get("roe"), fraction=True), _pct(bought.get("quality_better_than_pct"))
    if roe:
        factors.append(f"return on equity {roe}" + (f" beat {quality} of the group" if quality else ""))
    quality_note = None
    if "no_quality_data" in flags:
        when = "then" if "no_quality_data" in bought_flags else "now"
        unranked = "no_trend_data" in bought_flags if when == "then" else _missing_trend(now, flags)
        if leaving_without_trend and when == "now":
            quality_note = _NO_CURRENT_QUALITY
        else:
            quality_note = (f"{when} quality and trend data were unavailable" if unranked else
                            f"{when} ranked on trend alone because filings gave no usable return on equity")
        factors.append(quality_note)
    trend, percentile = _pct(bought.get("momentum"), fraction=True, signed=True), _pct(bought.get("trend_better_than_pct"))
    if trend:
        factors.append(f"12-month trend {trend}" + (f" beat {percentile}" if percentile else ""))
    # Keep the decision and complete sentences when detailed factors do not fit.
    choices = [factors]
    if quality_note:
        choices.extend([factors[:2] if roe else [quality_note], [quality_note]])
        if not unranked:
            choices.append([f"{when} ranked on trend alone: no usable return on equity"])
    choices.extend([factors[:1], []])
    for details in choices:
        sentence = "; ".join([prefix, *details, ending]) + "."
        if len(sentence) <= 240:
            return sentence
    return "Purchase details unavailable; " + ending + "."


def hold_whys(positions, latest, snapshot, transactions, events, rule):
    """Return explanations without consulting prices or other current providers."""
    snapshots = _snapshots(snapshot, events)
    openings, first_run = _purchase_runs(transactions, events, snapshots)
    first_ranking = _first_ranking(latest, snapshot, events)
    first_ranking_rows, _ = _factor_rows(first_ranking)
    first_ranking_day = _day(first_ranking.get("date"))
    current_rows, group_size = _factor_rows(latest)
    selection = latest.get("selection") or {}
    candidates = {row["symbol"]: row for row in selection.get("candidates") or [] if row.get("symbol")}
    blank = dict.fromkeys(("rank", "of", "roe", "momentum", "quality_better_than_pct", "trend_better_than_pct"))
    result = {}
    for position in positions:
        symbol = position.get("symbol")
        opening = openings.get(symbol)
        saved = _purchase_snapshot(opening, snapshots)
        historical_rows, historical_size = _factor_rows(saved)
        historical = next((row for row in (saved.get("selection") or {}).get("candidates") or []
                           if row.get("symbol") == symbol), {})
        bought = {"date": None, "price": None, **blank, "of": historical_size, "reason": None, "approx_from": None}
        bought.update(historical_rows.get(symbol, {}))
        if opening:
            day = _day(saved.get("date")) or _run_day(opening["run"]) or _day(opening["row"].get("at"))
            bought["date"] = day.isoformat() if day else None
            fills = opening["fills"]
            if fills and all(_number(fill.get("price")) is not None for fill in fills):
                bought["price"] = math.fsum(fill["quantity"] * fill["price"] for fill in fills) / math.fsum(
                    fill["quantity"] for fill in fills)
            first = (saved.get("report") or {}).get("first_purchase")
            initial_run = any(_run_key(item.get("run_id") or item.get("date")) == opening["run"]
                              and (item.get("report") or {}).get("first_purchase") is True for item in snapshots)
            if first is True or initial_run:
                bought["reason"] = "top_25"
            elif first is False:
                bought["reason"] = "replacement"
            elif opening["run"] and opening["run"] == first_run:
                bought["reason"] = "top_25"
            elif first_run and opening["run"]:
                bought["reason"] = "replacement"
            purchase_day = _run_day(opening["run"]) or _day(opening["row"].get("at"))
            gap = (first_ranking_day - purchase_day).days if first_ranking_day and purchase_day else None
            if (bought["reason"] == "top_25" and gap is not None and 0 < gap <= 3
                    and all(bought[key] is None for key in blank if key != "of")
                    and symbol in first_ranking_rows):
                bought.update(first_ranking_rows[symbol], approx_from=first_ranking_day.isoformat())
                historical = next(row for row in first_ranking["selection"]["candidates"] if row.get("symbol") == symbol)
        now = {**blank, **current_rows.get(symbol, {}), "of": len(candidates) or group_size,
               "as_of": latest.get("date")}
        flags = sorted(_flags(historical) | _flags(candidates.get(symbol, {})))
        rank = now["rank"]
        if symbol in (selection.get("exits_off_list") or []):
            status = "off_list"
        elif not group_size:
            status = "unknown"
        elif symbol not in candidates or (rank is None and "no_trend_data" in _flags(candidates[symbol])):
            status = "leaving"
        elif rank is None:
            status = "unknown"
        else:
            status = "keep_top" if rank <= rule["holdings"] else "keep_band" if rank <= rule["keep_rank"] else "leaving"
        basis = "purchase" if _has_factors(bought) or bought["approx_from"] else "today"
        result[symbol] = {"bought": bought, "now": now, "status": status, "flags": flags, "basis": basis,
                          "sentence": hold_sentence(bought, now, status, flags, keep_rank=rule["keep_rank"],
                                                     bought_flags=_flags(historical), holdings=rule["holdings"],
                                                     now_flags=_flags(candidates.get(symbol, {})))}
    return result
