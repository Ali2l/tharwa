"""Database and cached-price adapters for the pure v2 dashboard views."""
from __future__ import annotations

import json
import math

from fastapi import HTTPException
from sqlalchemy import or_, select

from mrmrktkt.sleeves.ledger import sleeve_control
from mrmrktkt.sleeves.price_cache import cached_prices
from mrmrktkt.storage.models import (
    EventRecord,
    JudgeRun,
    Sleeve,
    SleeveDaily,
    SleevePosition,
    SleeveTransaction,
    Thesis,
    ThesisEvent,
)


def row_dict(row) -> dict:
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


def event_payload(event) -> dict:
    try:
        data = json.loads(event.get("content_snippet") or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def latest_payload(events, source, event_type, *, include_event=False) -> dict | None:
    rows = [row for row in events if row["source"] == source and row["event_type"] == event_type]
    for row in reversed(rows):
        payload = event_payload(row)
        if payload:
            if include_event:
                return {**payload, "_created_at": row.get("created_at"), "_event_id": row.get("id")}
            return payload
    return None


async def require_v2(state):
    config = getattr(getattr(state, "config", None), "v2", None)
    ledger = getattr(state, "sleeve_ledger", None)
    if not getattr(config, "enabled", False):
        raise HTTPException(status_code=503, detail="V2 trading is disabled")
    if ledger is None or not await ledger.is_initialised():
        raise HTTPException(status_code=503, detail="V2 sleeve ledger is not initialised")
    return config, ledger


def _apply_runtime_pauses(ledger, accounts):
    if ledger is None:
        return
    for account in accounts:
        control = sleeve_control(ledger, account["name"])
        if control.paused:
            account["state"], account["state_reason"] = "paused", control.reason


async def load_rows(state, *, activity=False, transactions=False, snapshot=False, hunt=False) -> dict:
    config, ledger = await require_v2(state)
    async with ledger._db.session() as session:
        if snapshot:
            from sqlalchemy import text

            await session.execute(text("BEGIN"))
        accounts = [row_dict(row) for row in await session.scalars(select(Sleeve).order_by(Sleeve.name))]
        daily = [row_dict(row) for row in await session.scalars(select(SleeveDaily).order_by(SleeveDaily.date))]
        positions = [row_dict(row) for row in await session.scalars(select(SleevePosition).order_by(
            SleevePosition.sleeve, SleevePosition.symbol))]
        events = [row_dict(row) for row in await session.scalars(select(EventRecord).where(
            or_(EventRecord.source.in_(("v2-monitor", "v2-hold", "v2-hunt", "v2-crypto", "v2-controls")),
                EventRecord.event_type.in_(("launch", "launched"))),
        ).order_by(EventRecord.id))]
        result = {"accounts": accounts, "daily": daily, "positions": positions,
                  "events": events, "config": config.model_dump(mode="json")}
        if activity or transactions or hunt:
            result["transactions"] = [row_dict(row) for row in await session.scalars(
                select(SleeveTransaction).order_by(SleeveTransaction.at))]
        if activity or hunt:
            result["thesis_events"] = [row_dict(row) for row in await session.scalars(
                select(ThesisEvent).order_by(ThesisEvent.at))]
            result["theses"] = [row_dict(row) for row in await session.scalars(select(Thesis))]
        if hunt:
            run_ids = {row["run_id"] for row in result["theses"] if row["run_id"] is not None}
            result["learning_periods"] = {
                run_id: usage.get("learning_period")
                if isinstance(usage, dict) and isinstance(usage.get("learning_period"), bool) else None
                for run_id, usage in await session.execute(
                    select(JudgeRun.id, JudgeRun.usage).where(JudgeRun.id.in_(run_ids)))
            } if run_ids else {}
    _apply_runtime_pauses(ledger, accounts)
    return result


def _valid_price(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _recorded_price_snapshot(rows) -> tuple[dict, dict]:
    prices = {name: {} for name in ("hold", "hunt", "crypto")}
    latest = {}
    for row in rows["events"]:
        if row["source"] != "v2-monitor" or row["event_type"] != "daily_prices":
            continue
        name, _, date = (row.get("headline") or "").partition(":")
        if name in prices and date >= latest.get(name, ""):
            latest[name] = date
            prices[name] = {symbol: price for symbol, price in event_payload(row).items() if _valid_price(price)}
    dates = {name: {symbol: latest[name] for symbol in values}
             for name, values in prices.items()}
    return prices, dates


def recorded_prices(rows) -> dict:
    """Read the same daily-close prices without contacting a provider."""
    return _recorded_price_snapshot(rows)[0]


def recorded_price_dates(rows) -> dict:
    """Label only the valid closes selected by the ordinary valuation path."""
    return _recorded_price_snapshot(rows)[1]


async def valuation_prices(state, rows) -> dict:
    """Prefer recorded daily closes; cache missing-price lookups (including failures)."""
    prices = recorded_prices(rows)
    monitor = getattr(state, "sleeve_monitor", None)
    for name, sleeve_prices in prices.items():
        missing = {p["symbol"] for p in rows["positions"]
                   if p["sleeve"] == name and p["symbol"] not in sleeve_prices}
        if missing:
            provider = getattr(monitor, "crypto_market" if name == "crypto" else "bars", None)
            sleeve_prices.update(await cached_prices(provider, missing))
    # A pause may arrive while an uncached valuation waits for its provider.
    _apply_runtime_pauses(getattr(state, "sleeve_ledger", None), rows.get("accounts", ()))
    return prices
