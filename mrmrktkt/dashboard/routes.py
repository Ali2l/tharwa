"""Dashboard API endpoints.

JSON API routes serving data to the React SPA frontend.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

try:
    import zoneinfo  # Python 3.9+
except ImportError:  # pragma: no cover
    from backports import zoneinfo  # type: ignore

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import select, func, desc

from mrmrktkt.execution.base import OrderType
from mrmrktkt.hunt.analyst_test_result import compact_result, read_analyst_test
from mrmrktkt.storage.models import (
    Trade,
    Signal,
    Position,
    DailyPerformance,
    HalalScreening,
    AnalysisSnapshot,
    OhlcvCandle,
)
from mrmrktkt.strategy.signals import Action

logger = logging.getLogger(__name__)
api_router = APIRouter()


@api_router.get("/api/sleeves")
async def get_sleeves(request: Request):
    """Recorded sleeve values, benchmark returns, positions and their last prices."""
    config = getattr(request.app.state, "config", None)
    monitor = getattr(request.app.state, "sleeve_monitor", None)
    ledger = getattr(request.app.state, "sleeve_ledger", None)
    if (not getattr(getattr(config, "v2", None), "enabled", False)
            or monitor is None or ledger is None or not await ledger.is_initialised()):
        raise HTTPException(status_code=503, detail="V2 sleeve ledger is unavailable or not initialised")
    return await monitor.summaries()


def _hunt_reporting(request: Request):
    v2 = getattr(getattr(request.app.state, "config", None), "v2", None)
    reporting = getattr(request.app.state, "hunt_reporting", None)
    if (not getattr(v2, "enabled", False) or not getattr(getattr(v2, "hunt", None), "enabled", False)
            or reporting is None or not reporting.enabled):
        raise HTTPException(status_code=503, detail="The hunting sleeve is off or unavailable")
    return reporting


async def _analyst_test_reports(data_dir, reports):
    """Attach only the result file; historical embedded measurements are retired."""
    result = compact_result(await read_analyst_test(data_dir))
    enriched = []
    for report in reports:
        if isinstance(report, dict) and isinstance(report.get("track_record"), dict):
            track = {key: value for key, value in report["track_record"].items() if key != "analyst_test"}
            if result is not None:
                track["analyst_test"] = result
            report = {**report, "track_record": track}
        enriched.append(report)
    return enriched


@api_router.get("/api/v2/analyst-test")
async def v2_analyst_test(request: Request):
    result = await read_analyst_test(getattr(request.app.state, "data_dir", None))
    if result is None:
        raise HTTPException(status_code=503, detail="not available yet")
    return result


@api_router.get("/api/theses")
async def get_theses(request: Request):
    return await _hunt_reporting(request).theses()


@api_router.get("/api/theses/{thesis_id}")
async def get_thesis(request: Request, thesis_id: int):
    reporting = _hunt_reporting(request)
    try:
        return await reporting.thesis(thesis_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown thesis id") from exc


@api_router.get("/api/missed-opportunities")
async def get_missed_opportunities(request: Request):
    reporting = _hunt_reporting(request)
    report = await reporting.store.weekly_report()
    return (await _analyst_test_reports(getattr(request.app.state, "data_dir", None), [report]))[0]


@api_router.get("/api/judge-runs")
async def get_judge_runs(request: Request):
    return await _hunt_reporting(request).store.runs()


@api_router.get("/api/v2/overview")
async def v2_overview(request: Request):
    from mrmrktkt.core.scheduler import get_market_phase
    from mrmrktkt.dashboard import v2_data, v2_views
    from mrmrktkt.dashboard.controls import trading_paused

    rows = await v2_data.load_rows(request.app.state, transactions=True)
    prices = await v2_data.valuation_prices(request.app.state, rows)
    now = datetime.now(timezone.utc)
    result = v2_views.overview(
        rows["accounts"], rows["daily"], rows["positions"], prices, rows["config"],
        as_of=now, paused=trading_paused(request.app.state),
        market_phase=get_market_phase(now).value, events=rows["events"],
        transactions=rows["transactions"],
    )
    result["account_type"] = request.app.state.config.account_type
    return result


@api_router.get("/api/v2/live")
async def v2_live(request: Request):
    from mrmrktkt.dashboard.v2_live import live_estimate

    return await live_estimate(request.app.state)


@api_router.get("/api/v2/sleeves/{name}/history")
async def v2_sleeve_history(request: Request, name: str):
    from mrmrktkt.dashboard import v2_data, v2_views

    rows = await v2_data.load_rows(request.app.state)
    if name not in {row["name"] for row in rows["accounts"]}:
        raise HTTPException(status_code=404, detail="Unknown sleeve")
    return v2_views.sleeve_history(name, rows["daily"], events=rows["events"])


@api_router.get("/api/v2/history")
async def v2_history(request: Request):
    from mrmrktkt.dashboard import v2_data, v2_views

    rows = await v2_data.load_rows(request.app.state, transactions=True)
    return v2_views.history(rows["accounts"], rows["daily"], events=rows["events"],
                            positions=rows["positions"], transactions=rows["transactions"])


@api_router.get("/api/v2/intraday")
async def v2_intraday(request: Request):
    from mrmrktkt.dashboard.v2_intraday_data import intraday_response

    return await intraday_response(request.app.state)


@api_router.get("/api/v2/costs")
async def v2_costs(request: Request):
    from mrmrktkt.dashboard import v2_data, v2_views

    rows = await v2_data.load_rows(request.app.state)
    system = getattr(request.app.state, "system_state", {}) or {}
    as_of = system.get("copy_at") if system.get("saved_copy") else None
    return v2_views.costs(rows["events"], as_of=as_of or datetime.now(UTC))


@api_router.get("/api/v2/hold")
async def v2_hold(request: Request):
    from mrmrktkt.core.scheduler import ET
    from mrmrktkt.dashboard import v2_data, v2_views

    rows = await v2_data.load_rows(request.app.state, transactions=True)
    prices = await v2_data.valuation_prices(request.app.state, rows)
    today = datetime.now(ET).date()
    complete = any(row["source"] == "v2-hold" and row["event_type"] == "rebalance_complete"
                   and row["headline"] == today.strftime("%Y%m") and row["acted_on"]
                   for row in rows["events"])
    account = next((row for row in rows["accounts"] if row["name"] == "hold"), {})
    return v2_views.hold_view(
        [row for row in rows["positions"] if row["sleeve"] == "hold"], prices["hold"],
        v2_data.latest_payload(rows["events"], "v2-hold", "rebalance_snapshot", include_event=True),
        today=today, month_complete=complete, cash=account.get("cash"),
        ranking_snapshot=v2_data.latest_payload(rows["events"], "v2-hold", "ranking_snapshot", include_event=True),
        transactions=rows["transactions"], events=rows["events"], cfg=rows["config"]["hold"],
    )


@api_router.get("/api/v2/hunt")
async def v2_hunt(request: Request):
    from mrmrktkt.dashboard import v2_data, v2_views
    from mrmrktkt.dashboard.hunt_positions import utc

    rows = await v2_data.load_rows(request.app.state, hunt=True, snapshot=True)
    prices = await v2_data.valuation_prices(request.app.state, rows)
    system = getattr(request.app.state, "system_state", {}) or {}
    as_of = utc(system.get("copy_at")) if system.get("saved_copy") else None
    return v2_views.hunt_view(rows, prices["hunt"], as_of=as_of or datetime.now(UTC),
                              price_dates=v2_data.recorded_price_dates(rows)["hunt"])


@api_router.get("/api/v2/activity")
async def v2_activity(request: Request, limit: int = Query(30, ge=0, le=500)):
    from mrmrktkt.dashboard import v2_data, v2_views

    rows = await v2_data.load_rows(request.app.state, activity=True)
    return v2_views.activity(rows["transactions"], rows["thesis_events"], rows["events"],
                             theses=rows["theses"], accounts=rows["accounts"], limit=limit)


@api_router.get("/api/v2/crypto")
async def v2_crypto(request: Request):
    from mrmrktkt.dashboard import v2_data, v2_views

    rows = await v2_data.load_rows(request.app.state, transactions=True, snapshot=True)
    prices = await v2_data.valuation_prices(request.app.state, rows)
    sleeve = getattr(request.app.state, "crypto_swing_sleeve", None)
    reserved_cash = getattr(sleeve, "reserved_cash", None)
    account_summary = getattr(sleeve, "account_summary", None)
    mode = rows["config"].get("crypto_swing", {}).get("mode", "paper")
    account = None
    if mode == "alpaca_paper":
        summary = await account_summary() if account_summary is not None else None
        account = v2_views.crypto_account_view(
            rows["accounts"], rows["positions"], prices["crypto"], rows["events"],
            rows["transactions"], summary, assets=getattr(sleeve, "position_assets", {}))
    return v2_views.crypto_view(
        [row for row in rows["positions"] if row["sleeve"] == "crypto"], prices["crypto"],
        v2_data.latest_payload(rows["events"], "v2-crypto", "state"),
        v2_data.latest_payload(rows["events"], "v2-crypto", "daily_report"),
        enabled=rows["config"].get("crypto_swing", {}).get("enabled", False),
        mode=rows["config"].get("crypto_swing", {}).get("mode", "paper"),
        assets=getattr(getattr(request.app.state, "crypto_swing_sleeve", None),
                       "position_assets", {}),
        reserved_cash=await reserved_cash() if reserved_cash is not None else None,
        account=account,
        cfg=rows["config"].get("crypto_swing", {}),
    )


@api_router.get("/api/v2/reports")
async def v2_reports(request: Request):
    from mrmrktkt.dashboard import v2_data, v2_views

    rows = await v2_data.load_rows(request.app.state)
    result = v2_views.reports(rows["daily"], rows["events"], accounts=rows["accounts"])
    result["weekly"] = await _analyst_test_reports(getattr(request.app.state, "data_dir", None),
                                                    result["weekly"])
    return result


@api_router.get("/api/v2/settings")
async def v2_settings(request: Request):
    from mrmrktkt.dashboard.v2_data import require_v2

    config, _ = await require_v2(request.app.state)
    return config.model_dump(mode="json")


def _raise_resume_error(result):
    status_code = {"failed": 503, "superseded": 409, "in_progress": 503}.get(result.get("status"))
    if status_code is not None:
        raise HTTPException(status_code=status_code, detail=result["detail"])


async def _v2_sleeve_control(request: Request, name: str, *, resume: bool):
    from mrmrktkt.dashboard.controls import change_sleeve_state

    state = request.app.state
    if not getattr(getattr(getattr(state, "config", None), "v2", None), "enabled", False):
        raise HTTPException(status_code=503, detail="V2 trading is disabled")
    if getattr(state, "sleeve_ledger", None) is None:
        raise HTTPException(status_code=503, detail="V2 sleeve ledger is not initialised")
    if name not in {"hold", "hunt", "crypto"}:
        raise HTTPException(status_code=404, detail="Unknown sleeve")
    monitor = getattr(request.app.state, "sleeve_monitor", None)
    if monitor is None:
        raise HTTPException(status_code=503, detail="V2 sleeve monitor is unavailable")
    state.trading_control.attach(ledger=state.sleeve_ledger, monitor=monitor)
    try:
        result = await change_sleeve_state(monitor, name, resume=resume)
        if resume:
            _raise_resume_error(result)
        if result.get("started") is False:
            if not resume and result.get("state") == "paused":
                return result | {
                    "persistent": False,
                    "detail": "Buying stays paused. The pause is not saved yet; saving is being retried.",
                }
            raise HTTPException(status_code=503, detail="V2 sleeve ledger is not initialised")
        return result
    except HTTPException:
        raise
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown sleeve") from exc
    except Exception as exc:
        logger.warning("Dashboard sleeve control unavailable: %s", exc)
        raise HTTPException(status_code=503, detail=f"Cannot change sleeve state: {exc}") from exc


@api_router.post("/api/v2/sleeves/{name}/pause")
async def v2_pause_sleeve(request: Request, name: str):
    return await _v2_sleeve_control(request, name, resume=False)


@api_router.post("/api/v2/sleeves/{name}/resume")
async def v2_resume_sleeve(request: Request, name: str):
    return await _v2_sleeve_control(request, name, resume=True)


async def _v2_global_control(request: Request, *, paused: bool):
    from mrmrktkt.dashboard.controls import set_global_paused

    state = request.app.state
    if not getattr(getattr(getattr(state, "config", None), "v2", None), "enabled", False):
        raise HTTPException(status_code=503, detail="V2 trading is disabled")
    ledger = getattr(state, "sleeve_ledger", None)
    if ledger is None:
        raise HTTPException(status_code=503, detail="V2 sleeve ledger is not initialised")
    control = state.trading_control
    control.db = ledger._db
    control.attach(ledger=ledger, monitor=getattr(state, "sleeve_monitor", None))
    return await set_global_paused(control, paused)


@api_router.post("/api/v2/pause")
async def v2_pause(request: Request):
    from mrmrktkt.dashboard.controls import notify_global_pause_change

    result = await _v2_global_control(request, paused=True)
    await notify_global_pause_change(getattr(request.app.state, "notifications", None), result,
                                    config=getattr(request.app.state, "config", None))
    if result.get("superseded") or result.get("in_progress"):
        response = {"state": result["state"], "detail": result["detail"]}
        if not result["persistent"]:
            response["persistent"] = False
        return response
    if not result["persistent"]:
        return {"state": result["state"], "persistent": False,
                "detail": result["detail"]}
    return {"state": result["state"]}


@api_router.post("/api/v2/resume")
async def v2_resume(request: Request):
    from mrmrktkt.dashboard.controls import notify_global_pause_change

    result = await _v2_global_control(request, paused=False)
    _raise_resume_error(result)
    await notify_global_pause_change(getattr(request.app.state, "notifications", None), result,
                                    config=getattr(request.app.state, "config", None))
    if result.get("detail"):
        return {"state": result["state"], "detail": result["detail"]}
    return {"state": result["state"]}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _iso(dt) -> str | None:
    """Serialize a datetime to ISO-8601 with explicit UTC 'Z' suffix.

    SQLAlchemy returns naive UTC datetimes from SQLite; treat naive
    datetimes as UTC and append ``Z``. Aware datetimes are serialized
    via ``isoformat()`` unchanged (but converted to UTC).

    Returns ``None`` if ``dt`` is ``None``.
    """
    if dt is None:
        return None
    if not isinstance(dt, datetime):
        # Fallback — allow string passthrough
        return str(dt)
    if dt.tzinfo is None:
        # Treat naive DB datetimes as UTC
        return dt.isoformat() + "Z"
    # Aware datetime: normalize to UTC and emit Z
    return dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat() + "Z"


def _round2(value):
    """Round a numeric value to 2dp for user-facing $ or % values."""
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return value


def _data_dir() -> Path:
    """Resolve the MRMRKTKT data directory (matches main.py logic)."""
    return Path(os.environ.get("MRMRKTKT_DATA", str(Path.home() / ".mrmrktkt")))


def _read_model_meta(meta_path: Path) -> dict | None:
    """Read a .meta.json sidecar file. Returns None on any error."""
    if not meta_path.exists():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _market_day_bounds_utc() -> tuple[datetime, str]:
    """Return (start_of_market_day_utc, market_date_str) for US/Eastern.

    This ensures 'today' in the dashboard matches the user's trading day,
    even when the UTC date has already rolled over.
    """
    et = zoneinfo.ZoneInfo("US/Eastern")
    now_et = datetime.now(et)
    today_et = now_et.date()
    start_of_day_et = datetime.combine(today_et, datetime.min.time(), tzinfo=et)
    start_of_day_utc = start_of_day_et.astimezone(timezone.utc)
    return start_of_day_utc, today_et.strftime("%Y-%m-%d")


def _extract_pending_sl_tp(broker) -> dict[str, dict[str, float]]:
    """Extract SL/TP levels from the broker's pending bracket orders.

    Returns ``{symbol: {"sl": float, "tp": float}}`` for symbols that
    have active stop-loss or take-profit child orders.  Works with the
    paper broker's synchronous ``get_pending_orders()`` method.
    """
    result: dict[str, dict[str, float]] = {}
    if not hasattr(broker, "get_pending_orders"):
        return result
    try:
        pending_orders = broker.get_pending_orders()
        for order in pending_orders:
            sym = order.symbol
            if sym not in result:
                result[sym] = {}
            # SL: STOP/SELL with stop_price
            if (
                order.order_type in (OrderType.STOP, OrderType.STOP_LIMIT)
                and order.action == Action.SELL
                and order.stop_price
            ):
                result[sym]["sl"] = order.stop_price
            # TP: LIMIT/SELL with limit_price
            elif (
                order.order_type == OrderType.LIMIT
                and order.action == Action.SELL
                and order.limit_price
            ):
                result[sym]["tp"] = order.limit_price
    except Exception:
        logger.debug("Could not extract SL/TP from pending orders")
    return result


def _backfill_sl_tp(positions, pending_sl_tp: dict) -> None:
    """Fill in missing stop_loss/take_profit on Position objects from broker data."""
    for pos in positions:
        sl_tp = pending_sl_tp.get(pos.symbol, {})
        if sl_tp.get("sl") and not pos.stop_loss:
            pos.stop_loss = sl_tp["sl"]
        if sl_tp.get("tp") and not pos.take_profit:
            pos.take_profit = sl_tp["tp"]


# Legacy Jinja2 HTML page routes removed — React SPA serves the UI now


# ---------------------------------------------------------------------------
# API routes (JSON) — on api_router (included by app.py always)
# ---------------------------------------------------------------------------


@api_router.get("/api/positions")
async def api_positions(request: Request):
    """Return open positions as JSON with live broker data.

    Merges DB positions with the broker's live positions. Any symbol
    held at the broker but not in the DB (stale sync) is appended with
    ``source=broker_only`` and ``synced=false``.
    """
    db = request.app.state.db
    broker = getattr(request.app.state, "broker", None)

    async with db.session() as session:
        result = await session.execute(
            select(Position).where(
                Position.status == "open",
                ~Position.symbol.like("%/%"),
            )
        )
        positions = result.scalars().all()

    # Merge live broker data
    broker_map = {}
    pending_sl_tp: dict[str, dict[str, float]] = {}
    broker_available = False
    if broker:
        try:
            broker_positions = await broker.get_positions()
            broker_map = {bp.symbol: bp for bp in broker_positions}
            broker_available = True
        except Exception:
            logger.debug("broker.get_positions() failed", exc_info=True)
            raise HTTPException(status_code=503, detail="Broker positions unavailable; try again later")
        try:
            pending_sl_tp = _extract_pending_sl_tp(broker)
        except Exception:
            logger.debug("_extract_pending_sl_tp failed", exc_info=True)

    result_list = []
    db_symbols: set[str] = set()
    for p in positions:
        db_symbols.add(p.symbol)
        bp = broker_map.get(p.symbol)
        current_price = p.current_price or 0.0
        if bp and bp.quantity and bp.market_value:
            bp_price = bp.market_value / bp.quantity
            if bp_price > 0:
                current_price = bp_price
        # If current_price is still 0 (failed fetch), fall back to entry_price
        if not current_price and p.entry_price:
            current_price = p.entry_price
        # Compute P&L from prices (more reliable than stale DB values)
        if current_price and p.entry_price and p.quantity:
            unrealized_pnl = (current_price - p.entry_price) * p.quantity
        elif p.unrealized_pnl is not None:
            unrealized_pnl = p.unrealized_pnl
        else:
            unrealized_pnl = 0.0
        pnl_percent = ((current_price - p.entry_price) / p.entry_price * 100) if p.entry_price and current_price else 0.0
        # Backfill SL/TP from pending bracket orders
        sl = p.stop_loss
        tp = p.take_profit
        sl_tp = pending_sl_tp.get(p.symbol, {})
        if not sl and sl_tp.get("sl"):
            sl = sl_tp["sl"]
        if not tp and sl_tp.get("tp"):
            tp = sl_tp["tp"]
        result_list.append({
            "id": p.id,
            "symbol": p.symbol,
            "instrument_type": p.instrument_type,
            "quantity": p.quantity,
            "entry_price": _round2(p.entry_price),
            "current_price": _round2(current_price),
            "stop_loss": _round2(sl),
            "take_profit": _round2(tp),
            "unrealized_pnl": _round2(unrealized_pnl),
            "pnl_percent": _round2(pnl_percent),
            "status": p.status,
            "opened_at": _iso(p.opened_at),
            "source": "db",
            "synced": True,
        })

    # Append broker-only positions (held at broker but not in DB).
    # Skip crypto-style symbols (contain "/") — those belong to the crypto
    # endpoint. Only do this when broker is available.
    if broker_available and broker_map:
        for sym, bp in broker_map.items():
            if sym in db_symbols or "/" in sym:
                continue
            current_price = 0.0
            if bp.quantity:
                try:
                    current_price = bp.market_value / bp.quantity
                except Exception:
                    current_price = 0.0
            entry_price = getattr(bp, "avg_cost", None) or 0.0
            if not current_price and entry_price:
                current_price = entry_price
            unrealized_pnl = getattr(bp, "unrealized_pnl", 0.0) or 0.0
            pnl_percent = (
                ((current_price - entry_price) / entry_price * 100)
                if entry_price and current_price
                else 0.0
            )
            sl_tp = pending_sl_tp.get(sym, {})
            instr = getattr(bp, "instrument", None)
            instr_type = (
                instr.value if hasattr(instr, "value") else (str(instr) if instr else "STOCK")
            )
            result_list.append({
                "id": None,
                "symbol": sym,
                "instrument_type": instr_type,
                "quantity": bp.quantity,
                "entry_price": _round2(entry_price),
                "current_price": _round2(current_price),
                "stop_loss": _round2(sl_tp.get("sl")),
                "take_profit": _round2(sl_tp.get("tp")),
                "unrealized_pnl": _round2(unrealized_pnl),
                "pnl_percent": _round2(pnl_percent),
                "status": "open",
                "opened_at": None,
                "source": "broker_only",
                "synced": False,
            })
    return result_list


@api_router.get("/api/trades")
async def api_trades(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Return recent trades as JSON with pagination."""
    db = request.app.state.db

    async with db.session() as session:
        result = await session.execute(
            select(Trade)
            .where(~Trade.symbol.like("%/%"))
            .order_by(desc(Trade.entry_time))
            .limit(limit)
            .offset(offset)
        )
        trades = result.scalars().all()

    return [
        {
            "id": t.id,
            "symbol": t.symbol,
            "instrument_type": t.instrument_type,
            "action": t.action,
            "quantity": t.quantity,
            "entry_price": _round2(t.entry_price),
            "exit_price": _round2(t.exit_price),
            "pnl_dollars": _round2(t.pnl_dollars),
            "pnl_percent": _round2(t.pnl_percent),
            "status": t.status,
            "strategy_name": t.strategy_name,
            "entry_time": _iso(t.entry_time),
            "exit_time": _iso(t.exit_time),
            "fees": _round2(t.fees),
            "exit_type": t.exit_type,
            "conviction_score": t.conviction_score,
            "hold_duration": t.hold_duration,
            "entry_reason": t.entry_reason,
            "exit_reason": t.exit_reason,
        }
        for t in trades
    ]


@api_router.get("/api/signals")
async def api_signals(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Return recent signals as JSON with pagination and sub-scores."""
    db = request.app.state.db

    async with db.session() as session:
        result = await session.execute(
            select(Signal)
            .where(~Signal.symbol.like("%/%"))
            .order_by(desc(Signal.created_at))
            .limit(limit)
            .offset(offset)
        )
        signals = result.scalars().all()

    return [
        {
            "id": s.id,
            "symbol": s.symbol,
            "action": s.action,
            "instrument_type": s.instrument_type,
            "score": s.score,
            "technical_score": s.technical_score,
            "fundamental_score": s.fundamental_score,
            "sentiment_score": s.sentiment_score,
            "ml_score": s.ml_score,
            "strategy_name": s.strategy_name,
            "acted_on": s.acted_on,
            "skip_reason": s.skip_reason,
            "created_at": _iso(s.created_at),
        }
        for s in signals
    ]


@api_router.get("/api/performance")
async def api_performance(request: Request):
    """Return performance summary as JSON.

    ``today`` is computed live from closed trades since the start of the
    US/Eastern market day, so the dashboard updates intraday rather than
    waiting for the after-hours ``DailyPerformance`` row.
    """
    db = request.app.state.db

    start_of_day_utc, today_et_str = _market_day_bounds_utc()

    async with db.session() as session:
        # Today: live from closed stock trades filled since ET market open.
        result = await session.execute(
            select(Trade).where(
                Trade.status == "closed",
                Trade.entry_time >= start_of_day_utc,
                ~Trade.symbol.like("%/%"),
            )
        )
        trades_today = result.scalars().all()
        today_pnl = sum((t.pnl_dollars or 0.0) for t in trades_today)
        today_trade_count = len(trades_today)
        today_wins = sum(1 for t in trades_today if (t.pnl_dollars or 0.0) > 0)
        today_win_rate = (today_wins / today_trade_count * 100.0) if today_trade_count else 0.0
        # pnl_pct relative to starting balance (if the DailyPerformance row
        # is already seeded for the morning, use that; otherwise 0).
        today_row_result = await session.execute(
            select(DailyPerformance).where(DailyPerformance.date == today_et_str)
        )
        today_row = today_row_result.scalar_one_or_none()
        starting = (today_row.starting_balance if today_row else None) or 0.0
        today_pnl_pct = (today_pnl / starting * 100.0) if starting else 0.0

        # Last 30 days (stocks only)
        result = await session.execute(
            select(DailyPerformance)
            .where(~DailyPerformance.date.like("crypto_%"))
            .order_by(desc(DailyPerformance.date))
            .limit(30)
        )
        recent_days = result.scalars().all()

        # All-time stats (stocks only)
        result = await session.execute(
            select(
                func.count(Trade.id),
                func.sum(Trade.pnl_dollars),
            ).where(Trade.status == "closed", ~Trade.symbol.like("%/%"))
        )
        row = result.one_or_none()

    return {
        "today": {
            "pnl": _round2(today_pnl),
            "trades": today_trade_count,
            "win_rate": _round2(today_win_rate),
            "pnl_pct": _round2(today_pnl_pct),
        },
        "all_time": {
            "total_trades": row[0] if row and row[0] else 0,
            "total_pnl": _round2(row[1] if row and row[1] else 0.0),
        },
        "recent_days": [
            {
                "date": d.date,
                "pnl": _round2(d.total_pnl),
                "trades": d.trade_count,
                "win_rate": _round2(d.win_rate),
            }
            for d in recent_days
        ],
    }


@api_router.get("/api/crypto/performance")
async def api_crypto_performance(request: Request):
    """Return crypto-specific performance summary as JSON.

    ``today`` is computed live from closed crypto trades since the start
    of the current UTC day (crypto is 24/7, so ET market day boundaries
    don't apply).
    """
    db = request.app.state.db

    now_utc = datetime.now(timezone.utc)
    start_of_day_utc = datetime.combine(
        now_utc.date(), datetime.min.time(), tzinfo=timezone.utc
    )
    today_utc_str = now_utc.strftime("%Y-%m-%d")

    async with db.session() as session:
        # Live today from closed crypto trades
        result = await session.execute(
            select(Trade).where(
                Trade.status == "closed",
                Trade.entry_time >= start_of_day_utc,
                Trade.symbol.like("%/%"),
            )
        )
        trades_today = result.scalars().all()
        today_pnl = sum((t.pnl_dollars or 0.0) for t in trades_today)
        today_trade_count = len(trades_today)
        today_wins = sum(1 for t in trades_today if (t.pnl_dollars or 0.0) > 0)
        today_win_rate = (today_wins / today_trade_count * 100.0) if today_trade_count else 0.0
        # Optional seeded row for starting balance
        today_row_result = await session.execute(
            select(DailyPerformance).where(
                DailyPerformance.date == f"crypto_{today_utc_str}"
            )
        )
        today_row = today_row_result.scalar_one_or_none()
        starting = (today_row.starting_balance if today_row else None) or 0.0
        today_pnl_pct = (today_pnl / starting * 100.0) if starting else 0.0

        # Last 30 days (crypto only)
        result = await session.execute(
            select(DailyPerformance)
            .where(DailyPerformance.date.like("crypto_%"))
            .order_by(desc(DailyPerformance.date))
            .limit(30)
        )
        recent_days = result.scalars().all()

        # All-time stats (crypto only — symbols contain "/")
        result = await session.execute(
            select(
                func.count(Trade.id),
                func.sum(Trade.pnl_dollars),
            ).where(Trade.status == "closed", Trade.symbol.like("%/%"))
        )
        row = result.one_or_none()

    return {
        "today": {
            "pnl": _round2(today_pnl),
            "trades": today_trade_count,
            "win_rate": _round2(today_win_rate),
            "pnl_pct": _round2(today_pnl_pct),
        },
        "all_time": {
            "total_trades": row[0] if row and row[0] else 0,
            "total_pnl": _round2(row[1] if row and row[1] else 0.0),
        },
        "recent_days": [
            {
                "date": d.date.removeprefix("crypto_"),
                "pnl": _round2(d.total_pnl),
                "trades": d.trade_count,
                "win_rate": _round2(d.win_rate),
            }
            for d in recent_days
        ],
    }


@api_router.get("/api/v2/system")
@api_router.get("/api/system")
async def api_system(request: Request):
    """Return system state as JSON (regime, phase, ML status, etc.).

    Replaces unhelpful ``0.0`` defaults (e.g. stale VIX before the first
    scan) with ``null`` so the frontend can render a placeholder instead
    of misleading zero values.
    """
    system_state = getattr(request.app.state, "system_state", {})
    # Make a shallow-copied, cleaned-up version. We don't want to mutate
    # the live in-memory state dict.
    import copy

    cleaned = copy.deepcopy(system_state) if system_state else {}

    def _nullify_zero(container: dict, key: str) -> None:
        if container.get(key) in (0, 0.0):
            container[key] = None

    # Top-level regime & macro indicators that are 0.0-initialized before
    # any real data arrives.
    for key in ("vix", "btc_dominance", "fear_greed"):
        _nullify_zero(cleaned, key)

    # Nested "regime" block
    regime = cleaned.get("regime")
    if isinstance(regime, dict):
        for key in ("vix", "adx", "bb_width", "score"):
            _nullify_zero(regime, key)

    # Crypto regime block
    crypto_regime = cleaned.get("crypto_regime")
    if isinstance(crypto_regime, dict):
        for key in ("vix", "btc_dominance", "fear_greed", "score"):
            _nullify_zero(crypto_regime, key)

    if request.url.path == "/api/v2/system":
        from mrmrktkt.dashboard.console import list_requests
        from mrmrktkt.dashboard.v2_data import require_v2
        from mrmrktkt.storage.backup import backup_status

        _, ledger = await require_v2(request.app.state)
        location = request.app.state.backup_location
        cleaned["backup"] = {
            **await backup_status(ledger._db, data_dir=request.app.state.data_dir,
                                  location=location),
            "location": location,
        }
        cleaned["requests_open"] = len(await list_requests(ledger._db))

    return cleaned


@api_router.get("/api/model-health")
async def api_model_health(request: Request):
    """Return ML model health report as JSON for both stock and crypto.

    Also exposes ``training_metadata`` read from the .meta.json sidecars
    written by the ML training pipeline, plus ``generated_at``,
    ``last_retrain``, ``direction_trained``, and ``volatility_trained``
    flags so the frontend can show training freshness.
    """
    db = request.app.state.db

    from mrmrktkt.analysis.ml_health import ModelHealthChecker

    # Stock model health
    stock_checker = ModelHealthChecker(db, asset_class="stock")
    stock_ml = getattr(request.app.state, "ml_models", None)
    stock_report = await stock_checker.generate_report(ml_models=stock_ml)

    # Crypto model health
    crypto_checker = ModelHealthChecker(db, asset_class="crypto")
    crypto_ml = getattr(request.app.state, "crypto_ml_models", None)
    crypto_report = await crypto_checker.generate_report(ml_models=crypto_ml)

    # Read .meta.json sidecars for both asset classes
    data_dir = _data_dir()
    stock_dir = data_dir / "models"
    crypto_dir = data_dir / "models_crypto"
    stock_direction_meta = _read_model_meta(stock_dir / "direction.meta.json")
    stock_volatility_meta = _read_model_meta(stock_dir / "volatility.meta.json")
    crypto_direction_meta = _read_model_meta(crypto_dir / "direction.meta.json")
    crypto_volatility_meta = _read_model_meta(crypto_dir / "volatility.meta.json")

    def _serialize_report(report, direction_meta, volatility_meta, model_dir: Path):
        generated = getattr(report, "generated_at", None)
        generated_iso = _iso(generated) if generated else _iso(
            datetime.now(timezone.utc)
        )
        direction_trained = (model_dir / "direction.joblib").exists()
        volatility_trained = (model_dir / "volatility.joblib").exists()
        last_retrain = None
        if direction_meta and direction_meta.get("trained_at"):
            last_retrain = direction_meta.get("trained_at")
        elif volatility_meta and volatility_meta.get("trained_at"):
            last_retrain = volatility_meta.get("trained_at")
        elif direction_trained:
            try:
                mtime = (model_dir / "direction.joblib").stat().st_mtime
                last_retrain = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat() + "Z"
            except Exception:
                pass
        training_metadata = {
            "direction": direction_meta,
            "volatility": volatility_meta,
        }
        return {
            "verdict": report.verdict,
            "verdict_reasons": report.verdict_reasons,
            "direction_accuracy": report.direction_accuracy,
            "total_predictions": report.total_predictions,
            "correct_predictions": report.correct_predictions,
            "cold_start_phase": report.cold_start_phase,
            "days_of_data": report.days_of_data,
            "snapshot_count": report.snapshot_count,
            "conviction_buckets": [
                {"label": b.label, "trade_count": b.trade_count, "avg_pnl_pct": b.avg_pnl_pct, "win_rate": b.win_rate}
                for b in report.conviction_buckets
            ],
            "agreement": {
                "agreed_count": report.agreement.agreed_count,
                "agreed_avg_pnl": report.agreement.agreed_avg_pnl,
                "agreed_win_rate": report.agreement.agreed_win_rate,
                "disagreed_count": report.agreement.disagreed_count,
                "disagreed_avg_pnl": report.agreement.disagreed_avg_pnl,
                "disagreed_win_rate": report.agreement.disagreed_win_rate,
                "ml_adds_value": report.agreement.ml_adds_value,
            },
            "top_features": [(name, float(val)) for name, val in report.top_features],
            "recommendations": report.recommendations,
            "generated_at": generated_iso,
            "last_retrain": last_retrain,
            "direction_trained": direction_trained,
            "volatility_trained": volatility_trained,
            "training_metadata": training_metadata,
        }

    return {
        "stock": _serialize_report(
            stock_report, stock_direction_meta, stock_volatility_meta, stock_dir
        ),
        "crypto": _serialize_report(
            crypto_report, crypto_direction_meta, crypto_volatility_meta, crypto_dir
        ),
    }


@api_router.get("/api/equity-history")
async def api_equity_history(request: Request, period: str = "30d"):
    """Return portfolio equity history for the equity chart.

    Returns a list of ``{time, value}`` objects compatible with
    TradingView Lightweight Charts. Appends today's live equity point
    from the in-memory system state so the chart extends to now rather
    than ending at yesterday's EOD row.
    """
    db = request.app.state.db
    days = {"7d": 7, "30d": 30, "90d": 90, "all": 365}.get(period, 30)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")

    async with db.session() as session:
        result = await session.execute(
            select(DailyPerformance)
            .where(
                DailyPerformance.date >= cutoff,
                ~DailyPerformance.date.like("crypto_%"),
            )
            .order_by(DailyPerformance.date)
        )
        rows = result.scalars().all()

    data = [
        {
            "time": row.date,
            "value": _round2(row.ending_balance or 0),
        }
        for row in rows
    ]

    # Append today's live equity point if not already present
    today_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not data or data[-1]["time"] < today_date:
        system_state = getattr(request.app.state, "system_state", {}) or {}
        account = system_state.get("account") or {}
        current_equity = account.get("net_liquidation")
        if current_equity is None:
            # Fallback: try broker.get_account directly
            broker = getattr(request.app.state, "broker", None)
            if broker is not None:
                try:
                    acct = await broker.get_account()
                    current_equity = getattr(acct, "net_liquidation", None)
                except Exception:
                    current_equity = None
        if current_equity:
            data.append(
                {"time": today_date, "value": _round2(float(current_equity))}
            )
    return data


@api_router.get("/api/signals-chart")
async def api_signals_chart(request: Request, period: str = "7d"):
    """Return analysis snapshots aggregated for charting.

    Buckets the ``final_score`` by hour (for ``period`` 1d/7d/30d) or by
    day (for ``period=all``) so the chart isn't dominated by a single
    scan cycle. Returns ``{time, value, sample_count}`` entries.
    """
    db = request.app.state.db

    cutoff_days = {"1d": 1, "7d": 7, "30d": 30, "all": 3650}.get(period, 7)
    cutoff = datetime.now(timezone.utc) - timedelta(days=cutoff_days)
    bucket_by_day = period == "all"

    async with db.session() as session:
        result = await session.execute(
            select(AnalysisSnapshot)
            .where(
                ~AnalysisSnapshot.symbol.like("%/%"),
                AnalysisSnapshot.timestamp >= cutoff,
            )
            .order_by(AnalysisSnapshot.timestamp)
        )
        snapshots = result.scalars().all()

    buckets: dict[str, list[float]] = {}
    for s in snapshots:
        if not (s.timestamp and s.final_score is not None):
            continue
        if bucket_by_day:
            key = s.timestamp.strftime("%Y-%m-%d")
        else:
            key = s.timestamp.strftime("%Y-%m-%d %H:00")
        buckets.setdefault(key, []).append(float(s.final_score))

    data = [
        {
            "time": key,
            "value": round(sum(vals) / len(vals), 4),
            "sample_count": len(vals),
        }
        for key, vals in sorted(buckets.items())
    ]
    return data


# ---------------------------------------------------------------------------
# Crypto API routes (JSON)
# ---------------------------------------------------------------------------


@api_router.get("/api/crypto/positions")
async def api_crypto_positions(request: Request):
    """Return open crypto positions as JSON.

    Merges DB positions with the crypto broker's live positions and flags
    any broker-only positions that the DB hasn't synced yet.
    """
    db = request.app.state.db
    crypto_broker = getattr(request.app.state, "crypto_broker", None)

    async with db.session() as session:
        result = await session.execute(
            select(Position).where(Position.status == "open", Position.symbol.like("%/%"))
        )
        positions = result.scalars().all()

    broker_map: dict = {}
    pending_sl_tp: dict[str, dict[str, float]] = {}
    broker_available = False
    if crypto_broker:
        try:
            broker_positions = await crypto_broker.get_positions()
            broker_map = {bp.symbol: bp for bp in broker_positions}
            broker_available = True
        except Exception:
            logger.debug("crypto_broker.get_positions() failed", exc_info=True)
        try:
            pending_sl_tp = _extract_pending_sl_tp(crypto_broker)
        except Exception:
            logger.debug("_extract_pending_sl_tp failed for crypto", exc_info=True)

    result_list = []
    db_symbols: set[str] = set()
    for p in positions:
        db_symbols.add(p.symbol)
        bp = broker_map.get(p.symbol)
        current_price = (
            bp.market_value / bp.quantity
            if bp and bp.quantity
            else (p.current_price or 0.0)
        )
        if not current_price and p.entry_price:
            current_price = p.entry_price
        # Compute P&L from prices (more reliable than stale DB values)
        if current_price and p.entry_price and p.quantity:
            unrealized_pnl = (current_price - p.entry_price) * p.quantity
        elif p.unrealized_pnl is not None:
            unrealized_pnl = p.unrealized_pnl
        else:
            unrealized_pnl = 0.0
        pnl_percent = ((current_price - p.entry_price) / p.entry_price * 100) if p.entry_price and current_price else 0.0
        result_list.append({
            "id": p.id,
            "symbol": p.symbol,
            "instrument_type": p.instrument_type,
            "quantity": p.quantity,
            "entry_price": _round2(p.entry_price),
            "current_price": _round2(current_price),
            "stop_loss": _round2(pending_sl_tp.get(p.symbol, {}).get("sl") or p.stop_loss),
            "take_profit": _round2(pending_sl_tp.get(p.symbol, {}).get("tp") or p.take_profit),
            "unrealized_pnl": _round2(unrealized_pnl),
            "pnl_percent": _round2(pnl_percent),
            "status": p.status if hasattr(p, "status") else "open",
            "opened_at": _iso(p.opened_at),
            "source": "db",
            "synced": True,
        })

    # Append broker-only crypto positions
    if broker_available and broker_map:
        for sym, bp in broker_map.items():
            if sym in db_symbols or "/" not in sym:
                continue
            current_price = 0.0
            if bp.quantity:
                try:
                    current_price = bp.market_value / bp.quantity
                except Exception:
                    current_price = 0.0
            entry_price = getattr(bp, "avg_cost", None) or 0.0
            if not current_price and entry_price:
                current_price = entry_price
            unrealized_pnl = getattr(bp, "unrealized_pnl", 0.0) or 0.0
            pnl_percent = (
                ((current_price - entry_price) / entry_price * 100)
                if entry_price and current_price
                else 0.0
            )
            sl_tp = pending_sl_tp.get(sym, {})
            instr = getattr(bp, "instrument", None)
            instr_type = (
                instr.value if hasattr(instr, "value") else (str(instr) if instr else "CRYPTO")
            )
            result_list.append({
                "id": None,
                "symbol": sym,
                "instrument_type": instr_type,
                "quantity": bp.quantity,
                "entry_price": _round2(entry_price),
                "current_price": _round2(current_price),
                "stop_loss": _round2(sl_tp.get("sl")),
                "take_profit": _round2(sl_tp.get("tp")),
                "unrealized_pnl": _round2(unrealized_pnl),
                "pnl_percent": _round2(pnl_percent),
                "status": "open",
                "opened_at": None,
                "source": "broker_only",
                "synced": False,
            })
    return result_list


@api_router.get("/api/crypto/trades")
async def api_crypto_trades(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Return recent crypto trades with pagination."""
    db = request.app.state.db
    async with db.session() as session:
        result = await session.execute(
            select(Trade)
            .where(Trade.symbol.like("%/%"))
            .order_by(desc(Trade.entry_time))
            .limit(limit)
            .offset(offset)
        )
        trades = result.scalars().all()
    return [
        {
            "id": t.id,
            "symbol": t.symbol,
            "instrument_type": t.instrument_type,
            "action": t.action,
            "quantity": t.quantity,
            "entry_price": _round2(t.entry_price),
            "exit_price": _round2(t.exit_price),
            "pnl_dollars": _round2(t.pnl_dollars),
            "pnl_percent": _round2(t.pnl_percent),
            "status": t.status,
            "strategy_name": t.strategy_name,
            "entry_time": _iso(t.entry_time),
            "exit_time": _iso(t.exit_time),
            "fees": _round2(t.fees),
            "exit_type": t.exit_type,
            "conviction_score": t.conviction_score,
            "hold_duration": t.hold_duration,
            "entry_reason": t.entry_reason,
            "exit_reason": t.exit_reason,
        }
        for t in trades
    ]


@api_router.get("/api/crypto/signals")
async def api_crypto_signals(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Return recent crypto signals with pagination and sub-scores."""
    db = request.app.state.db
    async with db.session() as session:
        result = await session.execute(
            select(Signal)
            .where(Signal.symbol.like("%/%"))
            .order_by(desc(Signal.created_at))
            .limit(limit)
            .offset(offset)
        )
        signals = result.scalars().all()
    return [
        {
            "id": s.id,
            "symbol": s.symbol,
            "action": s.action,
            "instrument_type": s.instrument_type,
            "score": s.score,
            "technical_score": s.technical_score,
            "fundamental_score": s.fundamental_score,
            "sentiment_score": s.sentiment_score,
            "ml_score": s.ml_score,
            "strategy_name": s.strategy_name,
            "acted_on": s.acted_on,
            "skip_reason": s.skip_reason,
            "created_at": _iso(s.created_at),
        }
        for s in signals
    ]


@api_router.get("/api/crypto/equity-history")
async def api_crypto_equity_history(request: Request, period: str = "30d"):
    """Return crypto portfolio equity history for the equity chart.

    Uses DailyPerformance records prefixed with ``crypto_``. Applies the
    cutoff in SQL (matching the stock endpoint's pattern) and appends
    today's live equity point from the crypto account state.
    """
    db = request.app.state.db
    days = {"7d": 7, "30d": 30, "90d": 90, "all": 365}.get(period, 30)
    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    cutoff_key = f"crypto_{cutoff_date}"

    async with db.session() as session:
        result = await session.execute(
            select(DailyPerformance)
            .where(
                DailyPerformance.date.like("crypto_%"),
                DailyPerformance.date >= cutoff_key,
            )
            .order_by(DailyPerformance.date)
        )
        rows = result.scalars().all()

    data = [
        {
            "time": (
                row.date.removeprefix("crypto_")
                if row.date.startswith("crypto_")
                else row.date
            ),
            "value": _round2(row.ending_balance or 0),
        }
        for row in rows
    ]

    # Append today's live crypto equity
    today_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not data or data[-1]["time"] < today_date:
        system_state = getattr(request.app.state, "system_state", {}) or {}
        crypto_account = system_state.get("crypto_account") or {}
        current_equity = crypto_account.get("net_liquidation")
        if current_equity is None:
            crypto_broker = getattr(request.app.state, "crypto_broker", None)
            if crypto_broker is not None:
                try:
                    acct = await crypto_broker.get_account()
                    current_equity = getattr(acct, "net_liquidation", None)
                except Exception:
                    current_equity = None
        if current_equity:
            data.append(
                {"time": today_date, "value": _round2(float(current_equity))}
            )
    return data


# ---------------------------------------------------------------------------
# React SPA API routes (JSON)
# ---------------------------------------------------------------------------


def _normalize_symbol(raw: str) -> str:
    """Decode a URL-safe symbol back to its canonical form.

    The frontend passes crypto symbols as ``BTC-USDT`` (hyphen) to avoid
    FastAPI splitting on forward slashes. We translate that back to
    ``BTC/USDT`` here. Stock tickers without a hyphen are unaffected.
    """
    if raw is None:
        return raw
    return raw.replace("-", "/").upper()


async def _fetch_ohlcv(db, symbol: str, timeframe: str, limit: int):
    async with db.session() as session:
        result = await session.execute(
            select(OhlcvCandle)
            .where(
                OhlcvCandle.symbol == symbol,
                OhlcvCandle.timeframe == timeframe,
            )
            .order_by(desc(OhlcvCandle.timestamp))
            .limit(limit)
        )
        candles = result.scalars().all()

    daily_tf = timeframe.upper() in ("1D", "1W", "1M")
    return [
        {
            "time": c.timestamp.strftime("%Y-%m-%d") if daily_tf else _iso(c.timestamp),
            "open": c.open,
            "high": c.high,
            "low": c.low,
            "close": c.close,
            "volume": c.volume,
        }
        for c in reversed(candles)
    ]


@api_router.get("/api/ohlcv")
async def api_ohlcv_query(
    request: Request,
    symbol: str = Query(..., description="Symbol, e.g. 'AAPL' or 'BTC/USDT'"),
    timeframe: str = Query(default="1D"),
    limit: int = Query(default=200, ge=1, le=2000),
):
    """Query-param variant of the OHLCV endpoint.

    Useful for crypto pairs like ``BTC/USDT`` where the ``/`` otherwise
    breaks path-based routing. Callers can pass the raw symbol as a
    query parameter.
    """
    db = request.app.state.db
    return await _fetch_ohlcv(db, _normalize_symbol(symbol), timeframe, limit)


@api_router.get("/api/ohlcv/{symbol}")
async def api_ohlcv(
    request: Request,
    symbol: str,
    timeframe: str = Query(default="1D"),
    limit: int = Query(default=200, ge=1, le=2000),
):
    """Return OHLCV candles for TradingView Lightweight Charts.

    Path-based variant. For crypto pairs, pass ``BTC-USDT`` (hyphen) — it
    will be decoded to ``BTC/USDT``. Alternatively use ``/api/ohlcv``
    with a ``symbol`` query parameter.
    """
    db = request.app.state.db
    return await _fetch_ohlcv(db, _normalize_symbol(symbol), timeframe, limit)


def _serialize_analysis_snapshot(snapshot) -> dict:
    return {
        "symbol": snapshot.symbol,
        "timestamp": _iso(snapshot.timestamp),
        "rsi": snapshot.rsi,
        "macd": snapshot.macd,
        "mfi": snapshot.mfi,
        "obv": snapshot.obv,
        "cmf": snapshot.cmf,
        "vwap": snapshot.vwap,
        "atr": snapshot.atr,
        "bollinger_position": snapshot.bollinger_position,
        "sma_20": snapshot.sma_20,
        "sma_50": snapshot.sma_50,
        "sma_200": snapshot.sma_200,
        "iv_rank": snapshot.iv_rank,
        "iv_percentile": snapshot.iv_percentile,
        "regime_score": snapshot.regime_score,
        "regime_label": snapshot.regime_label,
        "days_to_earnings": snapshot.days_to_earnings,
        "sector": snapshot.sector,
        "sub_industry": snapshot.sub_industry,
        "pe_ratio": snapshot.pe_ratio,
        "revenue_growth": snapshot.revenue_growth,
        "eps_surprise": snapshot.eps_surprise,
        "debt_equity": snapshot.debt_equity,
        "analyst_rating": snapshot.analyst_rating,
        "insider_activity": snapshot.insider_activity,
        "news_sentiment": snapshot.news_sentiment,
        "social_sentiment": snapshot.social_sentiment,
        "ml_prediction": snapshot.ml_prediction,
        "final_score": snapshot.final_score,
        "close_price": snapshot.close_price,
        "volume_sma_20": snapshot.volume_sma_20,
        "asset_class": snapshot.asset_class,
    }


async def _fetch_latest_analysis(db, symbol: str):
    async with db.session() as session:
        result = await session.execute(
            select(AnalysisSnapshot)
            .where(AnalysisSnapshot.symbol == symbol)
            .order_by(desc(AnalysisSnapshot.timestamp))
            .limit(1)
        )
        return result.scalar_one_or_none()


@api_router.get("/api/analysis")
async def api_analysis_query(
    request: Request,
    symbol: str = Query(..., description="Symbol, e.g. 'AAPL' or 'BTC/USDT'"),
):
    """Query-param variant of the analysis endpoint (for crypto pairs)."""
    db = request.app.state.db
    normalized = _normalize_symbol(symbol)
    snapshot = await _fetch_latest_analysis(db, normalized)
    if snapshot is None:
        raise HTTPException(
            status_code=404, detail=f"No analysis found for {normalized}"
        )
    return _serialize_analysis_snapshot(snapshot)


@api_router.get("/api/analysis/{symbol}")
async def api_analysis(request: Request, symbol: str):
    """Return the latest AnalysisSnapshot for a symbol.

    Includes technical indicators, fundamentals, sentiment, ML,
    regime info, and close price. Returns HTTP 404 when the symbol has
    no stored analysis.
    """
    db = request.app.state.db
    normalized = _normalize_symbol(symbol)
    snapshot = await _fetch_latest_analysis(db, normalized)
    if snapshot is None:
        raise HTTPException(
            status_code=404, detail=f"No analysis found for {normalized}"
        )
    return _serialize_analysis_snapshot(snapshot)


@api_router.get("/api/halal-screening")
async def api_halal_screening(request: Request):
    """Return halal screening results as JSON.

    Returns compliant and non-compliant symbols with screening details.
    Uses ``/api/halal-screening`` to avoid conflict with the existing
    ``/halal`` HTML page route.
    """
    db = request.app.state.db

    async with db.session() as session:
        latest_halal = (
            select(
                HalalScreening.symbol,
                func.max(HalalScreening.screened_at).label("max_screened"),
            )
            .group_by(HalalScreening.symbol)
            .subquery()
        )
        result = await session.execute(
            select(HalalScreening)
            .join(
                latest_halal,
                (HalalScreening.symbol == latest_halal.c.symbol)
                & (HalalScreening.screened_at == latest_halal.c.max_screened),
            )
            .order_by(HalalScreening.symbol)
        )
        screenings = result.scalars().all()

    compliant = []
    non_compliant = []
    for s in screenings:
        entry = {
            "symbol": s.symbol,
            "is_compliant": s.is_compliant,
            "debt_ratio": s.debt_ratio,
            "interest_income_ratio": s.interest_income_ratio,
            "receivables_ratio": s.receivables_ratio,
            "cash_securities_ratio": s.cash_securities_ratio,
            "haram_revenue_pct": s.haram_revenue_pct,
            "sector_flag": s.sector_flag,
            "purification_ratio": s.purification_ratio,
            "screened_at": _iso(s.screened_at),
        }
        if s.is_compliant:
            compliant.append(entry)
        else:
            non_compliant.append(entry)

    return {
        "compliant": compliant,
        "non_compliant": non_compliant,
        "total_screened": len(screenings),
    }


@api_router.get("/api/ollama/status")
async def api_ollama_status(request: Request):
    """Return Ollama analyzer status (enabled flag, availability, loaded models)."""
    analyzer = getattr(request.app.state, "ollama_analyzer", None)
    if analyzer is None:
        return {"enabled": False, "available": False, "models": []}
    try:
        available = await analyzer.is_available()
    except Exception:
        available = False
    return {
        "enabled": analyzer.enabled,
        "available": available,
        "models": list(analyzer._available_models) if hasattr(analyzer, "_available_models") else [],
    }


@api_router.post("/api/ollama/toggle")
async def api_ollama_toggle(request: Request):
    """Toggle the Ollama GPU kill switch on or off.

    When disabling, also unloads all models from GPU VRAM so the memory
    is actually freed for gaming.  When re-enabling, the next sentiment
    request will trigger a model reload automatically.
    """
    import httpx

    analyzer = getattr(request.app.state, "ollama_analyzer", None)
    if analyzer is None:
        return {"enabled": False, "error": "Ollama not configured"}
    analyzer.enabled = not analyzer.enabled

    # Unload models from GPU when disabling to actually free VRAM.
    # Run as background task so the HTTP response returns immediately.
    if not analyzer.enabled:
        import asyncio

        async def _unload_models():
            await asyncio.sleep(5)  # let in-flight requests finish
            try:
                base_url = analyzer._base_url
                async with httpx.AsyncClient(timeout=30.0) as client:
                    resp = await client.get(f"{base_url}/api/ps")
                    if resp.status_code == 200:
                        for model in resp.json().get("models", []):
                            name = model.get("name", "")
                            if name:
                                await client.post(
                                    f"{base_url}/api/generate",
                                    json={"model": name, "prompt": "", "keep_alive": 0, "stream": False},
                                )
            except Exception:
                pass

        task = asyncio.create_task(_unload_models())
        # Hold a reference so the task isn't garbage-collected mid-execution
        if not hasattr(request.app.state, "_bg_tasks"):
            request.app.state._bg_tasks = set()
        request.app.state._bg_tasks.add(task)
        task.add_done_callback(request.app.state._bg_tasks.discard)

    return {"enabled": analyzer.enabled}


@api_router.get("/api/v2/readiness")
async def v2_readiness(request: Request):
    from mrmrktkt.dashboard.readiness import readiness_response

    return await readiness_response(request.app.state)


@api_router.get("/api/v2/today")
async def v2_today(request: Request, date: str | None = Query(None)):
    from datetime import date as calendar_date

    from mrmrktkt.dashboard.today import today_response

    day = None
    if date is not None:
        try:
            day = calendar_date.fromisoformat(date)
            if day.isoformat() != date:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Date must be YYYY-MM-DD") from exc
    return await today_response(request.app.state, day)


@api_router.get("/api/v2/requests")
async def v2_requests(request: Request, status: str = Query("open", pattern="^(open|all)$")):
    from mrmrktkt.dashboard.console import list_requests
    from mrmrktkt.dashboard.v2_data import require_v2

    _, ledger = await require_v2(request.app.state)
    return await list_requests(ledger._db, status=status)


@api_router.post("/api/v2/requests/{request_id}/done")
async def v2_request_done(request: Request, request_id: int):
    from mrmrktkt.dashboard.console import finish_request
    from mrmrktkt.dashboard.v2_data import require_v2

    _, ledger = await require_v2(request.app.state)
    result = await finish_request(ledger._db, request_id, via="dashboard")
    if result is None:
        raise HTTPException(status_code=404, detail="Unknown request")
    return result


@api_router.get("/api/v2/decisions")
async def v2_decisions(request: Request, limit: int = Query(30, ge=0, le=500),
                       before_id: int | None = Query(None, ge=1)):
    from mrmrktkt.dashboard.console import list_decisions
    from mrmrktkt.dashboard.v2_data import require_v2

    _, ledger = await require_v2(request.app.state)
    return await list_decisions(ledger._db, limit=limit, before_id=before_id)
