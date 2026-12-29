"""Fixed-limit thesis execution with durable plans and per-thesis fill ownership."""
from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Collection
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from mrmrktkt.core.config import V2Config
from mrmrktkt.core.scheduler import ET, MarketPhase, get_market_phase, is_trading_day
from mrmrktkt.dashboard import messages as msg
from mrmrktkt.dashboard.console import sync_anthropic_requests
from mrmrktkt.execution.base import BrokerUnavailableError
from mrmrktkt.hunt.charts import chart_table
from mrmrktkt.hunt.company import company_table
from mrmrktkt.hunt.limits import (
    Rejection,
    close_allowed,
    must_close,
    size_thesis,
    validate_proposal,
)
from mrmrktkt.hunt.schema import JudgeDecision, bounded_text
from mrmrktkt.hunt.scoring import _price, benchmark_return, marked_holdings_return, stock_list_members
from mrmrktkt.hunt.store import ThesisStore, thesis_gain_state
from mrmrktkt.sleeves.execution import (
    QuoteBatch,
    broker_call,
    call,
    execute_orders,
    recover_orders,
)
from mrmrktkt.sleeves.ledger import make_client_order_id
from mrmrktkt.sleeves.rebalance import PlannedOrder
from mrmrktkt.storage.models import (
    EventRecord,
    SleeveDaily,
    SleevePosition,
    SleeveTransaction,
    Thesis,
    ThesisEvent,
)
from mrmrktkt.storage.operator_audit import record_reconciliation
from mrmrktkt.strategy.signals import Instrument

logger = logging.getLogger(__name__)
LOSS_LIMIT_MAX_TRADE_AGE = timedelta(minutes=30)
LOSS_LIMIT_CLOCK_SKEW = timedelta(seconds=30)


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _live_trade(at: object, observed: datetime) -> bool:
    try:
        return (isinstance(at, datetime) and at.utcoffset() is not None
                and observed - LOSS_LIMIT_MAX_TRADE_AGE <= at <= observed + LOSS_LIMIT_CLOCK_SKEW)
    except (TypeError, ValueError, OverflowError):
        return False


def _failure(text: str, cause_code: str, **details) -> ValueError:
    failure = ValueError(text)
    failure.cause_code = cause_code
    failure.details = details
    return failure


def _days(start: datetime | None, now: datetime) -> int:
    if start is None:
        return 0
    day, end = _utc(start).astimezone(ET).date() + timedelta(days=1), now.astimezone(ET).date()
    count = 0
    while day <= end:
        count += is_trading_day(datetime.combine(day, time(12), ET))
        day += timedelta(days=1)
    return count


@dataclass
class HuntReport:
    ran_judge: bool = False
    judge_error: str | None = None
    opened: list[dict] = field(default_factory=list)
    closed: list[dict] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)
    waiting: list[int] = field(default_factory=list)
    unfilled: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    aborted_reason: str | None = None
    cause_code: str | None = None
    cause_details: dict = field(default_factory=dict)
    reconciled: bool = False
    notification_reported: bool = False
    messages: list[msg.Message] = field(default_factory=list, repr=False)
    fills: list[dict] = field(default_factory=list, repr=False)


def _bound_rejections(report: HuntReport) -> None:
    extra = len(report.rejected) - 10
    report.rejected = [Rejection(bounded_text(item.item, 80), item.reason, item.cause_code, item.symbol, item.idea_id)
                       for item in report.rejected[:10]]
    if extra > 0:
        report.rejected.append(Rejection(f"+{extra} more", "additional rejections omitted"))


@dataclass
class _RunCaps:
    new_theses: list[int] = field(default_factory=list)
    trigger_entries: list[int] = field(default_factory=list)
    judge_closes: list[int] = field(default_factory=list)
    deferred: dict[str, list[int | None]] = field(default_factory=dict)

    def reject(self, item: str, reason: str, report: HuntReport, thesis_id: int | None = None) -> None:
        self.deferred.setdefault(reason, []).append(thesis_id)
        report.rejected.append(Rejection(item, reason, "cap_day" if reason.endswith("_day") else "cap_run",
                                         idea_id=thesis_id))


class HuntSleeve:
    def __init__(self, cfg: V2Config, ledger, broker, bars, store: ThesisStore,
                 judge, context_builder, stock_list_fn, notify=None, crypto_value_fn=None,
                 notifications=None, quote_source=None, sec=None) -> None:
        self.cfg, self.ledger, self.broker, self.bars = cfg, ledger, broker, bars
        self.store, self.judge, self.context_builder = store, judge, context_builder
        self.stock_list_fn, self.notify = stock_list_fn, notify
        self.crypto_value_fn = crypto_value_fn
        self.notifications = notifications
        self.quote_source = quote_source
        self.sec = sec
        self.orders_allowed = lambda: True  # global pause suppresses buys and judge, never exits
        self.running = lambda: True
        self.poll_timeout, self.poll_interval, self.cancel_timeout = 60.0, 1.0, 5.0
        self._clock = lambda: datetime.now(UTC)
        self._lock = asyncio.Lock()
        self._notification_tasks: set[asyncio.Task] = set()

    async def _notice(self, message: msg.Message) -> None:
        try:
            if self.notifications is not None:
                await self.notifications.send(message)
            elif self.notify is None:
                logger.info("%s", message.html)
            else:
                await asyncio.wait_for(call(self.notify, message), timeout=0.25)
        except Exception:
            logger.exception("Hunt notification failed")

    @staticmethod
    def _totals(events) -> tuple[float, float]:
        bought, sold = 0.0, 0.0
        for event in events:
            if event.kind != "fill":
                continue
            fill = event.detail
            value = fill["shares"] * fill["average_price"]
            if fill["side"] == "buy":
                bought += value + fill.get("fees", 0)
            else:
                sold += value - fill.get("fees", 0)
        return bought, sold

    async def _publish(self, report: HuntReport, now: datetime, *, recovery=False) -> None:
        """Only enqueue captured facts; delivery and problem clocks run elsewhere."""
        try:
            for message in report.messages:
                await self._notice(message)
            if self.notifications is None:
                return
            if report.reconciled:
                await self.notifications.clear("problem:stocks:mismatch")
                await self.notifications.clear("problem:hunt:ownership")
            code = report.cause_code
            if code and code not in {"closed", "off", "tidied"} and not report.notification_reported:
                shared = code in {"mismatch", "foreign_holding"}
                key = ("problem:stocks:mismatch" if shared else
                       "problem:hunt:order" if recovery or code == "order_unclear" else f"problem:hunt:{code}")
                facts = {"domain": "hold" if shared else "hunt", "strategy": "Hunting",
                         "hunting_blocked": shared, "raw_text": report.aborted_reason,
                         **report.cause_details,
                         "had_fills": bool(report.fills) or bool(report.messages)
                                      or report.cause_details.get("had_fills", False)}
                if recovery:
                    facts["catalogue"] = "hunt_recovery_aborted"
                if recovery or code == "order_unclear":
                    facts["hold_waits"] = True
                if code == "partial":
                    facts["escalate_after_hours"] = 2
                await self.notifications.report(key, code, facts)
            elif not report.aborted_reason:
                if recovery and any(not row.acted_on for row in (await self._intents()).values()):
                    return  # An unconfirmed/unsubmitted intent still blocks the stock step.
                keys = ("order",) if recovery else ("order", "ownership", "stock_list", "prices", "partial",
                                                     "alpaca", "unknown", "rejected", "other_orders", "price", "refused")
                for key in keys:
                    await self.notifications.clear(f"problem:hunt:{key}")
        except Exception:
            logger.exception("Hunt notification facts could not be enqueued")

    def _schedule_notifications(self, report: HuntReport, now: datetime, caps=None, *, recovery=False) -> None:
        # The public report keeps its historical bounded rejection list. Notification
        # audit facts retain the complete run before that returned report is trimmed.
        try:
            report, caps = deepcopy(report), deepcopy(caps)
        except Exception:
            logger.exception("Hunt notification facts could not be copied")
            return
        async def work():
            try:
                async with asyncio.timeout(5):
                    await self._publish(report, now, recovery=recovery)
                    if caps is not None and (caps.deferred or report.rejected):
                        await self._save_limits(report, now, caps)
            except Exception:
                logger.exception("Hunt notification background work failed")

        task = asyncio.create_task(work())
        self._notification_tasks.add(task)
        task.add_done_callback(self._notification_tasks.discard)

    async def flush_notifications(self) -> None:
        if self._notification_tasks:
            await asyncio.gather(*tuple(self._notification_tasks))

    async def _save_limits(self, report, now, caps) -> None:
        limits = {
            "cap:new_theses_per_run": self.cfg.hunt.max_new_theses_per_run,
            "cap:trigger_entries_per_run": self.cfg.hunt.max_trigger_entries_per_run,
            "cap:judge_closes_per_run": self.cfg.hunt.max_judge_closes_per_run,
            "cap:judge_closes_per_day": self.cfg.hunt.max_judge_closes_per_day,
        }
        payload = {"counts": {name: len(items) for name, items in caps.deferred.items()},
                   "limits": limits,
                   "rejected": [{"item": item.item, "symbol": item.symbol, "idea_id": item.idea_id,
                                 "reason_code": item.cause_code,
                                 "limit": limits.get(item.reason)} for item in report.rejected]}
        today = now.astimezone(ET).date()
        async with self.store._db.session() as session:
            session.add(EventRecord(source="v2-hunt", event_type="cap_deferred",
                                    headline=today.isoformat(), created_at=now, acted_on=True,
                                    content_snippet=json.dumps(payload)))
            await session.commit()
            rows = list(await session.scalars(select(EventRecord).where(
                EventRecord.source == "v2-hunt", EventRecord.event_type == "cap_deferred",
                EventRecord.headline >= (today - timedelta(days=14)).isoformat(),
            )))
        days = {date.fromisoformat(row.headline) for row in rows
                if json.loads(row.content_snippet).get("counts")}
        streak, day = 0, today
        while day in days:
            streak += 1
            day -= timedelta(days=1)
            while not is_trading_day(datetime.combine(day, time(12), ET)):
                day -= timedelta(days=1)
        if streak >= 3:
            await self._notice(msg.hunt_cap_warning(msg.HuntCapWarningFacts(
                enabled=True, consecutive_days=3, had_fills=bool(report.fills or report.messages))))
        elif self.notifications is not None:
            await self.notifications.rearm("warn:hunt:limits")

    async def _events(self, thesis_id: int) -> list:
        async with self.store._db.session() as session:
            return list(await session.scalars(select(ThesisEvent).where(
                ThesisEvent.thesis_id == thesis_id,
            ).order_by(ThesisEvent.id)))

    async def _intents(self) -> dict:
        async with self.ledger._db.session() as session:
            return {row.headline: row for row in await session.scalars(select(EventRecord).where(
                EventRecord.source == "v2-hunt", EventRecord.event_type == "order_intent",
            ))}

    async def _holdings(self, thesis_id: int) -> dict[str, float]:
        quantities: dict[str, list[float]] = {}
        for event in await self._events(thesis_id):
            if event.kind == "fill":
                fill = event.detail
                symbol = fill["symbol"]
                quantities.setdefault(symbol, []).append(
                    fill["shares"] if fill["side"] == "buy" else -fill["shares"]
                )
        holdings = {}
        for symbol, shares in quantities.items():
            quantity = math.fsum(shares)
            # Match ledger full-exit arithmetic without discarding real fractional ownership.
            roundoff = 4 * max(math.ulp(share) for share in shares)
            if (math.isfinite(quantity) and any(share < 0 for share in shares)
                    and abs(quantity) <= roundoff):
                quantity = 0.0
            holdings[symbol] = quantity
        if any(not math.isfinite(qty) or qty < -1e-6 for qty in holdings.values()):
            raise _failure(f"Invalid thesis holdings: {thesis_id}", "ownership")
        # Preserve every positive owned residual; comparison tolerance must not erase shares.
        return {symbol: qty for symbol, qty in holdings.items() if qty > 0}

    async def _sync_fills(self) -> None:
        """Repair a crash after ledger commit, even if the shared intent is complete."""
        records = await self.store.open_and_waiting()
        owners, seen = {}, set()
        for record in records:
            for event in await self._events(record.id):
                if event.kind in ("entry_plan", "close_plan"):
                    for order in event.detail["orders"]:
                        owners[order["client_order_id"]] = record.id
                elif event.kind == "fill":
                    seen.add(event.detail["transaction_id"])
        async with self.ledger._db.session() as session:
            transactions = list(await session.scalars(select(SleeveTransaction).where(
                SleeveTransaction.sleeve == "hunt",
                SleeveTransaction.side.in_(("buy", "sell")),
            ).order_by(SleeveTransaction.id)))
        for tx in transactions:
            if tx.id not in seen and tx.client_order_id in owners:
                await self.store.add_event(owners[tx.client_order_id], "fill", {
                    "transaction_id": tx.id, "symbol": tx.symbol, "side": tx.side,
                    "shares": tx.quantity, "average_price": tx.price, "fees": tx.fees,
                    "client_order_id": tx.client_order_id,
                }, _utc(tx.at))

    async def _reconcile(self) -> None:
        expected = {}
        for record in await self.store.open_and_waiting():
            for symbol, qty in (await self._holdings(record.id)).items():
                expected[symbol] = expected.get(symbol, 0) + qty
        hunt = {p.symbol: p.quantity for p in await self.ledger.positions("hunt")}
        differences = [f"{s}: thesis {expected.get(s, 0):g}, ledger {hunt.get(s, 0):g}"
                       for s in sorted(expected.keys() | hunt.keys())
                       if not math.isclose(expected.get(s, 0), hunt.get(s, 0), abs_tol=1e-6, rel_tol=0)]
        if differences:
            raise _failure("Hunt ownership mismatch: " + "; ".join(differences), "ownership")
        async with self.ledger._db.session() as session:
            positions = list(await session.scalars(select(SleevePosition).where(
                SleevePosition.sleeve.in_(("hold", "hunt")))))
        totals, actual = {}, {}
        for p in positions:
            totals[p.symbol] = totals.get(p.symbol, 0) + p.quantity
        for p in await broker_call(self.broker.get_positions):
            if p.instrument != Instrument.STOCK or not math.isfinite(p.quantity) or p.quantity < 0:
                await record_reconciliation(self.ledger._db, source="v2-hunt", account="stocks",
                                            ok=False, now=self._clock(), symbols=(p.symbol,))
                raise BrokerUnavailableError(f"Unexpected broker position: {p.symbol}",
                                             cause_code="foreign_holding", details={"symbol": p.symbol})
            symbol = p.symbol.replace(".", "-")
            actual[symbol] = actual.get(symbol, 0) + p.quantity
        differences = [f"{s}: ledger {totals.get(s, 0):g}, broker {actual.get(s, 0):g}"
                       for s in sorted(totals.keys() | actual.keys())
                       if not math.isclose(totals.get(s, 0), actual.get(s, 0), abs_tol=1e-6, rel_tol=0)]
        await record_reconciliation(self.ledger._db, source="v2-hunt", account="stocks",
                                    ok=not differences, now=self._clock(),
                                    symbols=(symbol for symbol in totals.keys() | actual.keys()
                                             if not math.isclose(totals.get(symbol, 0), actual.get(symbol, 0),
                                                                 abs_tol=1e-6, rel_tol=0)))
        if differences:
            # A split cannot be applied to aggregate shares without adjusting thesis ownership.
            raise BrokerUnavailableError("Account reconciliation mismatch: " + "; ".join(differences),
                                         cause_code="mismatch", details={"mismatches": [
                                             {"symbol": s, "recorded": totals.get(s, 0), "alpaca": actual.get(s, 0)}
                                             for s in sorted(totals.keys() | actual.keys())
                                             if not math.isclose(totals.get(s, 0), actual.get(s, 0), abs_tol=1e-6, rel_tol=0)]})

    async def _prices(self, symbols) -> dict[str, float]:
        _, prices = await self._price_snapshot(symbols)
        return prices

    async def _price_snapshot(self, symbols) -> tuple[dict[str, float], dict[str, float]]:
        """Only fresh trades can trigger a loss limit. All prices can value holdings."""
        symbols = sorted(set(symbols))
        if not symbols:
            return {}, {}
        # Alpaca's market-context latest_trades assumes UTC for naive timestamps.
        latest = getattr(self.bars, "latest_trade_snapshot", None) or getattr(self.bars, "latest_trades", None)
        try:
            trades = await latest(symbols) if latest is not None else await self.bars.last_prices(symbols)
            observed = _utc(self._clock())
            if latest is None:
                trades = {symbol: (price, None) for symbol, price in trades.items()}
        except Exception:  # noqa: BLE001 - unavailable quotes fall back to daily closes
            trades = {}
        live_prices, prices = {}, {}
        for symbol in symbols:
            price, at = trades.get(symbol, (None, None))
            if _price(price):
                prices[symbol] = float(price)
                if _live_trade(at, observed):
                    live_prices[symbol] = prices[symbol]
        missing = [s for s in symbols if s not in prices]
        if missing:
            try:
                closes = await self.bars.closes(missing, 5)
                for symbol in missing:
                    if symbol in closes:
                        available = closes[symbol].dropna()
                        if len(available) and _price(available.iloc[-1]):
                            prices[symbol] = float(available.iloc[-1])
            except Exception:
                logger.warning("Hunt daily price fallback unavailable", exc_info=True)
        return live_prices, prices

    async def _record_prices(self, prices, now) -> None:
        for record in await self.store.open_and_waiting():
            events = await self.store.events(record.id)
            state = thesis_gain_state(record.proposal, events, prices)
            gains = {item["symbol"]: item["current_gain_pct"] for item in state["position_gains"]
                     if item["quantity"] > 0 and item["symbol"] in prices
                     and item["current_gain_pct"] is not None}
            if gains:
                await self.store.add_event(record.id, "gain_mark", {"gains": gains}, now)

    async def record_prices(self, prices: dict, now: datetime) -> None:
        """Persist daily close observations supplied by the monitor's existing read."""
        async with self._lock:
            await self._record_prices(prices, _utc(now))

    async def _gain_state(self, record):
        return thesis_gain_state(record.proposal, await self.store.events(record.id))

    async def _active(self) -> bool:
        return (self.cfg.hunt.enabled and self.running() and self.orders_allowed()
                and await self.ledger.state("hunt") == "active")

    async def _send(self, record, operation: str, item: dict, report: HuntReport,
                    quote_batch: QuoteBatch | None = None) -> None:
        async def guard():
            if not self.running() or get_market_phase(self._clock()) != MarketPhase.MARKET_OPEN:
                raise BrokerUnavailableError("Market closed or engine stopped before order placement", cause_code="closed")
            if operation == "entry" and not await self._active():
                raise BrokerUnavailableError("Hunt entry paused", cause_code="off")

        order = PlannedOrder(item["symbol"], item["side"], item["quantity"],
                             item["est_price"], item["reason"])
        try:
            await execute_orders(self.broker, self.ledger, "hunt", [order], f"{record.id}-{operation}",
                                 poll_seconds=self.poll_interval, wait_seconds=self.poll_timeout,
                                 cancel_seconds=self.cancel_timeout, order_guard=guard,
                                 sequence=1 if operation == "entry" else 0,
                                 unfilled=report.unfilled, fills=report.fills, notifications=self.notifications,
                                 quote_batch=quote_batch,
                                 sale_costs={item["symbol"]: item["avg_cost"]} if "avg_cost" in item else None)
        finally:
            await self._sync_fills()

    @staticmethod
    def _order(thesis_id: int, operation: str, symbol: str, quantity: float,
               price: float, reason: str) -> dict:
        return {"symbol": symbol, "side": "buy" if operation == "entry" else "sell",
                "quantity": quantity, "est_price": price, "reason": reason,
                "client_order_id": make_client_order_id("hunt", symbol, f"{thesis_id}-{operation}",
                                                        1 if operation == "entry" else 0)}

    async def _finish_entry(self, record, now, report, reason="entry complete") -> None:
        held = await self._holdings(record.id)
        if held:
            fills = [e for e in await self._events(record.id)
                     if e.kind == "fill" and e.detail["side"] == "buy"]
            opened_at = min(_utc(e.at) for e in fills)
            await self.store.set_status(record.id, "open", reason, max(_utc(now), opened_at), opened_at=opened_at)
            report.opened.append({"id": record.id, "title": record.proposal["title"], "picks": held,
                                  "size": sum(e.detail["shares"] * e.detail["average_price"] for e in fills),
                                  "reason": reason})
            try:
                symbols = tuple(held)
                scenario = next((item for item in record.proposal["scenarios"]
                                 if item["name"] == record.active_scenario), {})
                report.messages.append(msg.hunt_cycle_report(msg.HuntCycleReportFacts(
                    now=now, enabled=self.cfg.hunt.enabled, idea_id=record.id,
                    title=record.proposal["title"], amount=self._totals(fills)[0],
                    symbols=symbols, dropped_symbols=tuple(p["symbol"] for p in scenario.get("picks", [])
                                                          if p["symbol"] not in held),
                    wrong_if=record.proposal.get("proven_wrong_if", ""),
                    end_date=date.fromisoformat(record.proposal["deadline"]),
                )))
            except Exception:
                logger.exception("Hunt purchase facts could not be captured")
        else:
            await self.store.set_status(record.id, "rejected", reason, now)
            report.rejected.append(Rejection(str(record.id), reason, idea_id=record.id))

    async def _finalize(self, now, report) -> None:
        intents = await self._intents()
        for record in await self.store.open_and_waiting():
            events = await self._events(record.id)
            plans = [e for e in events if e.kind == "entry_plan"]
            if record.status == "pending_entry" and plans:
                items = plans[-1].detail["orders"]
                completed = [intents[o["client_order_id"]] for o in items
                             if o["client_order_id"] in intents and intents[o["client_order_id"]].acted_on]
                partial = any((data := json.loads(row.content_snippet))["quantity"]
                              - data["filled_quantity"] > 1e-6
                              for row in completed)
                if partial or len(completed) == len(items):
                    await self._finish_entry(record, now, report,
                                             "partial entry; remainder abandoned" if partial else "entry complete")
            done = {e.detail["plan_id"] for e in events if e.kind == "close_complete"}
            for plan in (e for e in events if e.kind == "close_plan" and e.id not in done):
                held = await self._holdings(record.id)
                if any(held.get(item["symbol"], 0) for item in plan.detail["orders"]):
                    continue
                if not held:
                    current = await self.store.get(record.id)
                    if current.status != "closing":
                        await self.store.set_status(record.id, "closing", plan.detail["reason"], now)
                    await self.store.set_status(record.id, "closed", plan.detail["reason"], now)
                    report.closed.append({"id": record.id, "title": record.proposal["title"],
                                          "reason": plan.detail["reason"],
                                          "return": await self._return(record.id)})
                    try:
                        bought, sold = self._totals(events)
                        if bought:
                            report.messages.append(msg.hunt_cycle_report(msg.HuntCycleReportFacts(
                                now=now, enabled=self.cfg.hunt.enabled, event="closed", idea_id=record.id,
                                title=record.proposal["title"], proceeds=sold,
                                result=msg.Change(sold - bought, (sold / bought - 1) * 100),
                                close_reason=plan.detail["reason"], max_days=self.cfg.hunt.max_hold_days,
                            )))
                    except Exception:
                        logger.exception("Hunt close facts could not be captured")
                elif plan.detail["reason"] == "expected_gain_reached":
                    try:
                        for item in plan.detail["orders"]:
                            fills = [e for e in events if e.kind == "fill"
                                     and e.detail["symbol"] == item["symbol"]]
                            purchases = [e for e in fills if e.detail["side"] == "buy"]
                            sales = [e for e in fills if e.detail["side"] == "sell"]
                            quantity = sum(e.detail["shares"] for e in sales)
                            bought_qty = sum(e.detail["shares"] for e in purchases)
                            bought, sold = self._totals(fills)
                            unit_cost = item.get("avg_cost")
                            cost = (unit_cost * quantity if unit_cost else
                                    bought * quantity / bought_qty if bought_qty else None)
                            change = msg.Change(sold - cost, (sold / cost - 1) * 100) if cost else None
                            report.messages.append(msg.hunt_cycle_report(msg.HuntCycleReportFacts(
                                now=now, enabled=self.cfg.hunt.enabled, event="target_sale", idea_id=record.id,
                                symbols=tuple(held), sale=msg.Sale(symbol=item["symbol"], shares=quantity,
                                                                 proceeds=sold, result=change),
                            )))
                    except Exception:
                        logger.exception("Hunt target-sale facts could not be captured")
                await self.store.add_event(record.id, "close_complete", {"plan_id": plan.id}, now)

    async def _return(self, thesis_id: int) -> float | None:
        buys, sells = 0.0, 0.0
        for event in await self._events(thesis_id):
            if event.kind != "fill":
                continue
            fill = event.detail
            value = fill["shares"] * fill["average_price"]
            if fill["side"] == "buy":
                buys += value + fill.get("fees", 0)
            else:
                sells += value - fill.get("fees", 0)
        return sells / buys - 1 if buys else None

    async def _close(self, record, symbols, reason, now, report) -> None:
        held = await self._holdings(record.id)
        symbols = sorted(set(symbols) & held.keys())
        if not symbols:
            return
        prices = await self._prices(symbols)
        if set(symbols) - prices.keys():
            raise _failure("Missing exit prices: " + ", ".join(sorted(set(symbols) - prices.keys())), "prices")
        await self._record_prices(prices, now)
        if record.status == "pending_entry":
            await self._finish_entry(record, now, report, "entry ended before exit")
            record = await self.store.get(record.id)
        if set(symbols) == held.keys() and record.status != "closing":
            await self.store.set_status(record.id, "closing", reason, now)
        events = await self._events(record.id)
        planned = {item["symbol"] for e in events if e.kind == "close_plan" for item in e.detail["orders"]}
        sale_costs = {}
        try:
            # Capture the idea's own cost before selling; aggregate sleeve costs can
            # include a different idea that owns the same stock.
            for symbol in symbols:
                purchases = [event.detail for event in events if event.kind == "fill"
                             and event.detail["side"] == "buy" and event.detail["symbol"] == symbol]
                quantity = sum(fill["shares"] for fill in purchases)
                if quantity:
                    sale_costs[symbol] = sum(fill["shares"] * fill["average_price"] + fill.get("fees", 0)
                                            for fill in purchases) / quantity
        except Exception:
            logger.exception("Hunt sale costs could not be captured")
        new = [self._order(record.id, "close", s, held[s], prices[s], reason)
               for s in symbols if s not in planned]
        for item in new:
            if item["symbol"] in sale_costs:
                item["avg_cost"] = sale_costs[item["symbol"]]
        if new:
            await self.store.add_event(record.id, "close_plan", {"orders": new, "reason": reason}, now)
        # One close identity per thesis/symbol; terminal partials remain visible, never get a new ID.
        intents = await self._intents()
        quote_batch = QuoteBatch(symbols, self.quote_source, self.cfg.quote_timeout_seconds)
        quote_batch.register_intents(make_client_order_id("hunt", symbol, f"{record.id}-close", 0)
                                     for symbol in symbols)
        for symbol in symbols:
            item = self._order(record.id, "close", symbol, held[symbol], prices[symbol], reason)
            if symbol in sale_costs:
                item["avg_cost"] = sale_costs[symbol]
            row = intents.get(item["client_order_id"])
            if row is not None and row.acted_on:
                report.unfilled.append({**item, "reason": "terminal partial close; manual reconciliation required"})
                raise BrokerUnavailableError("Terminal partial close retains thesis shares", cause_code="partial",
                                             details={"symbol": symbol})
            await self._send(record, "close", item, report, quote_batch)
            await self._finalize(now, report)
            if report.unfilled:
                raise BrokerUnavailableError("Unfilled thesis exit; stopping cycle", cause_code="partial",
                                             details={"symbol": symbol})

    def _time_close_reason(self, record, now) -> str | None:
        return must_close(record.opened_at.astimezone(ET).date() if record.opened_at else None,
                          date.fromisoformat(record.proposal["deadline"]), now.astimezone(ET).date(),
                          _days(record.opened_at, now), record.renewed_until_day, self.cfg.hunt)

    async def _save_loss_breach(self, record, now, report, live_prices) -> bool:
        limit = record.proposal.get("max_loss_pct")
        if (record.status not in ("open", "pending_entry") or limit is None
                or self._time_close_reason(record, now)):
            return False
        if record.status == "pending_entry" and not await self._holdings(record.id):
            return False
        marked = marked_holdings_return(await self.store.events(record.id), live_prices)
        if marked is None:
            logger.warning("Skipping loss limit for thesis %s: missing or invalid prices for held shares",
                           record.id)
        elif marked * 100 <= -limit or math.isclose(marked * 100, -limit, rel_tol=1e-12):
            if record.status == "pending_entry":
                await self._finish_entry(record, now, report, "entry ended before exit")
                record = await self.store.get(record.id)
            await self.store.set_status(record.id, "closing", "loss_limit", now)
            return True
        return False

    async def _code_closes(self, now, report, live_prices) -> None:
        # Persist every breach before an exit lookup or order can abort the cycle.
        for record in await self.store.open_and_waiting():
            await self._save_loss_breach(record, now, report, live_prices)

        for record in await self.store.open_and_waiting():
            events = await self._events(record.id)
            done = {e.detail["plan_id"] for e in events if e.kind == "close_complete"}
            plans = [e for e in events if e.kind == "close_plan" and e.id not in done]
            for plan in plans:
                await self._close(record, [o["symbol"] for o in plan.detail["orders"]],
                                  plan.detail["reason"], now, report)
                record = await self.store.get(record.id)
            if record.status in ("closed", "rejected"):
                continue
            held = await self._holdings(record.id)
            reason = self._time_close_reason(record, now)
            if record.status == "closing":
                closing = [e for e in events if e.kind == "status" and e.detail["to"] == "closing"]
                reason = closing[-1].detail["reason"] if closing else reason or "exit recovery"
            elif plans and await self._save_loss_breach(record, now, report, live_prices):
                # Plan recovery may have sold some picks, changing the remaining return.
                reason = "loss_limit"
                record = await self.store.get(record.id)
            if reason:
                if held:
                    await self._close(record, held, reason, now, report)
                elif record.status in ("waiting", "pending_entry"):
                    status = "closed" if record.status == "waiting" else "rejected"
                    await self.store.set_status(record.id, status, reason, now)
                    if status == "closed":
                        report.closed.append({"id": record.id, "title": record.proposal["title"],
                                              "reason": reason, "return": None})
                    else:
                        report.rejected.append(Rejection(str(record.id), reason, idea_id=record.id))
                continue

    async def _ordered_reviews(self, reviews, now):
        records = {record.id: record for record in await self.store.open_and_waiting()}
        ordered = []
        for index, review in enumerate(reviews):
            record = records.get(review.thesis_id)
            key = (2, index, 0, 0)
            if record is not None and review.verdict in ("proven_wrong", "close_other"):
                opened_at = record.opened_at
                if record.status == "pending_entry":
                    fills = [e for e in await self._events(record.id)
                             if e.kind == "fill" and e.detail["side"] == "buy"]
                    opened_at = min((_utc(e.at) for e in fills), default=None)
                key = (0, -_days(opened_at, now), record.id, index)
            elif record is not None and review.verdict == "scenario_happened":
                key = (1, record.created_at.timestamp(), record.id, index)
            ordered.append((key, review))
        return [review for _, review in sorted(ordered, key=lambda item: item[0])]

    async def _allow_judge_close(self, record, review, now, report, caps) -> bool:
        if len(caps.judge_closes) >= self.cfg.hunt.max_judge_closes_per_run:
            reason = "cap:judge_closes_per_run"
        elif not await self.store.reserve_judge_close(
            record.id, review.model_dump(), self.cfg.hunt.max_judge_closes_per_day, now,
        ):
            reason = "cap:judge_closes_per_day"
        else:
            caps.judge_closes.append(record.id)
            return True
        caps.reject(str(record.id), reason, report, record.id)
        await self.store.add_event(record.id, "review_rejected", {
            "review": review.model_dump(), "reason": reason,
        }, now)
        return False

    async def _review(self, review, now, report, caps) -> None:
        try:
            record = await self.store.get(review.thesis_id)
        except KeyError:
            report.rejected.append(Rejection(str(review.thesis_id), "unknown thesis id", idea_id=review.thesis_id))
            return
        gains = await self._gain_state(record)
        reason = None
        if not review.reason.strip():
            reason = "review reason is required"
        elif gains["target_reached"] and review.verdict in ("keep", "trigger_not_yet"):
            await self.store.add_event(record.id, "review", review.model_dump(), now)
            await self._close(record, gains["target_reached_symbols"], "expected_gain_reached", now, report)
            return
        elif review.verdict == "close_other" and record.status == "waiting" and not await self._holdings(record.id):
            await self.store.add_event(record.id, "review", review.model_dump(), now)
            await self.store.set_status(record.id, "closed", "close_other", now)
            report.closed.append({"id": record.id, "title": record.proposal["title"],
                                  "reason": "close_other", "return": None})
            return
        elif review.verdict == "proven_wrong" and record.status in ("waiting", "pending_entry"):
            held = await self._holdings(record.id)
            if held and not await self._allow_judge_close(record, review, now, report, caps):
                return
            if not held:
                await self.store.add_event(record.id, "review", review.model_dump(), now)
            if held:
                await self._close(record, held, "proven_wrong", now, report)
            elif record.status == "waiting":
                await self.store.set_status(record.id, "closed", "proven_wrong", now)
                report.closed.append({"id": record.id, "title": record.proposal["title"],
                                      "reason": "proven_wrong", "return": None})
            else:
                await self.store.set_status(record.id, "rejected", "proven_wrong", now)
                report.rejected.append(Rejection(str(record.id), "proven_wrong", idea_id=record.id))
            return
        elif review.verdict in ("proven_wrong", "close_other"):
            if record.status != "open":
                reason = "close review requires an open thesis"
            elif not close_allowed(review.verdict, _days(record.opened_at, now), self.cfg.hunt):
                reason = "minimum holding period"
            else:
                if not await self._allow_judge_close(record, review, now, report, caps):
                    return
                await self._close(record, await self._holdings(record.id), review.verdict, now, report)
                return
        elif review.verdict == "scenario_happened":
            names = [s["name"] for s in record.proposal["scenarios"]]
            if record.status != "waiting" or names.count(review.scenario) != 1:
                reason = "scenario review requires a waiting thesis and one known scenario"
            elif len(caps.trigger_entries) >= self.cfg.hunt.max_trigger_entries_per_run:
                reason = "cap:trigger_entries_per_run"
            else:
                await self.store.set_status(record.id, "pending_entry", review.reason, now,
                                            active_scenario=review.scenario)
                caps.trigger_entries.append(record.id)
        elif review.verdict == "renew":
            if record.status == "open" and gains["target_reached"]:
                current = [item["current_gain_pct"] for item in gains["position_gains"]
                           if item["quantity"] > 0 and item["current_gain_pct"] is not None]
                if review.expected_gain_pct is None or not current or review.expected_gain_pct <= max(current):
                    reason = "target renewal requires expected_gain_pct above every held stock's current gain"
                else:
                    await self.store.add_event(record.id, "target_renewed", {
                        "reason": bounded_text(review.reason, 2000, multiline=True),
                        "expected_gain_pct": review.expected_gain_pct,
                    }, now)
            elif record.status != "open" or record.renewed_until_day is not None:
                reason = "renew requires an open thesis not previously renewed"
            else:
                await self.store.set_status(record.id, "open", review.reason, now,
                                            renewed_until_day=2 * self.cfg.hunt.max_hold_days)
        elif ((review.verdict == "keep" and record.status != "open")
              or (review.verdict == "trigger_not_yet" and record.status != "waiting")):
            reason = "review verdict does not fit thesis state"
        if reason:
            if reason.startswith("cap:"):
                caps.reject(str(record.id), reason, report, record.id)
            else:
                report.rejected.append(Rejection(str(record.id), reason, idea_id=record.id))
            await self.store.add_event(record.id, "review_rejected", {"review": review.model_dump(),
                                                                     "reason": reason}, now)
        else:
            await self.store.add_event(record.id, "review", review.model_dump(), now)

    async def _pending_days(self, record, now) -> int:
        pending_at = record.created_at
        for event in await self._events(record.id):
            if event.kind == "status" and event.detail["to"] == "pending_entry":
                pending_at = _utc(event.at)
        return _days(pending_at, now)

    async def _unsized(self, record, now, report) -> None:
        if await self._pending_days(record, now) >= 2:
            if await self._holdings(record.id):
                await self._finish_entry(record, now, report, "entry remainder could not be sized")
            else:
                await self.store.set_status(record.id, "rejected", "could not be sized", now)
                report.rejected.append(Rejection(str(record.id), "could not be sized", "too_small", idea_id=record.id))

    async def _enter(self, record, listed, now, report, fractionable: Collection[str] = ()) -> None:
        if await self._pending_days(record, now) >= 2:
            await self._unsized(record, now, report)
            return
        events = await self._events(record.id)
        plans = [e for e in events if e.kind == "entry_plan"]
        scenario = next(s for s in record.proposal["scenarios"] if s["name"] == record.active_scenario)
        symbols = [p["symbol"] for p in scenario["picks"] if p["symbol"] in listed]
        if not symbols:
            await self._unsized(record, now, report)
            return
        held_all = [p for sleeve in ("hold", "hunt") for p in await self.ledger.positions(sleeve)]
        live_prices, prices = await self._price_snapshot(set(symbols) | {p.symbol for p in held_all})
        held = await self._holdings(record.id) if record.status == "pending_entry" else {}
        if record.proposal.get("max_loss_pct") is not None and held.keys() - live_prices.keys():
            logger.warning("Deferring entry for thesis %s: no fresh price to check its loss limit", record.id)
            return
        if held and await self._save_loss_breach(record, now, report, live_prices):
            record = await self.store.get(record.id)
            await self._close(record, await self._holdings(record.id), "loss_limit", now, report)
            return
        if set(symbols) - prices.keys():
            await self._unsized(record, now, report)
            return
        if {p.symbol for p in held_all} - prices.keys():
            raise _failure("Held-symbol prices unavailable for total capital", "prices")
        total = sum([await self.ledger.value(s, prices) for s in ("hold", "hunt")])
        total += await self._crypto_value()
        exposure = {p.symbol: p.quantity * prices[p.symbol] for p in held_all if p.sleeve == "hunt"}
        records = await self.store.open_and_waiting()
        # Earlier pending records reserve their slot; waiting proposals own no capital yet.
        occupied = 0
        for other in records:
            if other.id == record.id:
                continue
            if (other.status in ("open", "closing")
                    or (other.status == "pending_entry"
                        and (other.id < record.id or await self._holdings(other.id)))):
                occupied += 1
        sizes = size_thesis(record.proposal["conviction"], symbols, prices, total,
                            await self.ledger.cash("hunt"), exposure, occupied, self.cfg.hunt,
                            fractionable=fractionable)
        if not plans:
            if not sizes:
                await self._unsized(record, now, report)
                return
            orders = [self._order(record.id, "entry", s, qty, prices[s], "thesis entry")
                      for s, qty in sizes.items()]
            await self.store.add_event(record.id, "entry_plan", {"orders": orders,
                                       "benchmark_symbols": [self.cfg.hunt.benchmark_symbol]}, now)
        else:
            orders = plans[-1].detail["orders"]
        intents = await self._intents()
        quote_batch = QuoteBatch([item["symbol"] for item in orders], self.quote_source,
                                 self.cfg.quote_timeout_seconds)
        quote_batch.register_intents(item["client_order_id"] for item in orders)
        for item in orders:
            row = intents.get(item["client_order_id"])
            if row is not None and row.acted_on:
                continue
            # Recheck current limits before each unsent leg, including after a restart.
            if item["symbol"] not in listed or sizes.get(item["symbol"], 0) < item["quantity"]:
                await self._unsized(record, now, report)
                return
            if item["symbol"] not in fractionable and not float(item["quantity"]).is_integer():
                # Keep durable plans unchanged; unavailable eligibility defers fractional entries.
                await self._unsized(record, now, report)
                return
            current_cash = await self.ledger.cash("hunt")
            if item["quantity"] * prices[item["symbol"]] > current_cash * 0.99:
                await self._unsized(record, now, report)
                return
            await self._send(record, "entry", {**item, "est_price": prices[item["symbol"]]}, report,
                             quote_batch)
            await self._finalize(now, report)
            if report.unfilled:
                return  # partial entries are open with their fills; no remaining legs are retried

    async def _crypto_value(self) -> float:
        if self.cfg.crypto_swing.enabled and self.crypto_value_fn is not None:
            try:
                value = await call(self.crypto_value_fn)
                if value is not None and math.isfinite(value) and value >= 0:
                    return value
            except Exception:
                logger.warning("Crypto live valuation unavailable for hunt limits", exc_info=True)
        if self.cfg.crypto_swing.enabled:
            async with self.ledger._db.session() as session:
                value = await session.scalar(select(SleeveDaily.value).where(
                    SleeveDaily.sleeve == "crypto").order_by(SleeveDaily.date.desc()).limit(1))
                if value is not None and math.isfinite(value) and value >= 0:
                    return value
        return await self.ledger.cash("crypto")

    async def recover_pending(self, now: datetime) -> HuntReport:
        """Repair accepted orders before another sleeve may reconcile the account."""
        async with self._lock:
            report = HuntReport()
            try:
                if (not self.cfg.enabled or not self.cfg.hunt.enabled or not self.running()
                        or get_market_phase(now) != MarketPhase.MARKET_OPEN):
                    raise _failure("Hunt recovery disabled or market closed", "off")
                try:
                    await recover_orders(self.broker, self.ledger, "hunt", poll_seconds=self.poll_interval,
                                         wait_seconds=self.poll_timeout, cancel_seconds=self.cancel_timeout,
                                         unfilled=report.unfilled, fills=report.fills, notifications=self.notifications)
                finally:
                    await self._sync_fills()
                    await self._finalize(_utc(now), report)
                await self._reconcile()
                report.reconciled = True
            except Exception as exc:  # noqa: BLE001 - return recovery failures to the scheduler
                report.aborted_reason = str(exc)
                report.cause_code = getattr(exc, "cause_code", "unknown")
                report.cause_details = getattr(exc, "details", {})
                report.notification_reported = getattr(exc, "notification_reported", False)
                logger.warning("Hunt recovery aborted: %s", exc)
            _bound_rejections(report)
            self._schedule_notifications(report, _utc(now), recovery=True)
            return report

    async def cycle(self, now: datetime, call_judge: bool) -> HuntReport:
        async with self._lock:
            now, report = _utc(now), HuntReport()
            caps = _RunCaps()
            judge_run_id, declined = None, 0
            try:
                if not self.cfg.enabled or not self.cfg.hunt.enabled:
                    raise _failure("Hunt sleeve is disabled", "off")
                if not self.running() or get_market_phase(now) != MarketPhase.MARKET_OPEN:
                    raise _failure("Market is closed or engine stopped", "closed")
                if not await self.ledger.is_initialised():
                    raise _failure("Sleeve ledger is not initialised", "off")
                try:
                    await recover_orders(self.broker, self.ledger, "hunt", poll_seconds=self.poll_interval,
                                         wait_seconds=self.poll_timeout, cancel_seconds=self.cancel_timeout,
                                         unfilled=report.unfilled, fills=report.fills, notifications=self.notifications)
                finally:
                    await self._sync_fills()
                    await self._finalize(now, report)
                await self._reconcile()
                report.reconciled = True
                held_symbols = {position.symbol for position in await self.ledger.positions("hunt")}
                live_prices, prices = await self._price_snapshot(held_symbols)
                await self._record_prices(prices, now)
                await self._code_closes(now, report, live_prices)
                try:
                    members = await stock_list_members(self.stock_list_fn, now)
                    listed = {item[0] if isinstance(item, (tuple, list)) else item for item in members}
                except Exception:  # noqa: BLE001 - list outages block buys, never position management
                    listed = set()
                if not listed:
                    provider = getattr(self.context_builder, "stock_list_provider", None)
                    reason = getattr(provider, "unavailable_reason", None) or "Stock list unavailable"
                    report.aborted_reason = f"{reason}; no new ideas or purchases"
                    report.cause_code = "stock_list"
                decision = None
                if call_judge and await self._active():
                    report.ran_judge = True
                    try:
                        context, closes = await self.context_builder.build(now)
                        bars = getattr(self.context_builder, "last_bars", None)

                        def chart_fn(symbols):
                            if bars is None:
                                return chart_table(closes, symbols, getattr(self.context_builder, "last_volumes", None))
                            return chart_table(closes, symbols, bars.volumes, opens=bars.opens,
                                               highs=bars.highs, lows=bars.lows)

                        if self.sec is not None:
                            async def company_fn(symbols):
                                numbers = await self.sec.company_numbers(
                                    symbols, now.astimezone(ET).date() + timedelta(days=1),
                                )
                                since = {symbol: item.shares_filed for symbol, item in numbers.items()
                                         if item.shares_filed is not None}
                                factors = {}
                                if since and hasattr(self.bars, "split_factors_since"):
                                    try:
                                        factors = await self.bars.split_factors_since(since)
                                    except Exception as exc:
                                        logger.warning("Split factors unavailable: %s", type(exc).__name__)
                                return company_table(numbers, closes, factors)

                            result = await self.judge.run(context, chart_fn, now, company_table_fn=company_fn)
                        else:
                            result = await self.judge.run(context, chart_fn, now)
                        judge_run_id = result.run_id
                        if result.ok and isinstance(result.decision, JudgeDecision):
                            decision = result.decision
                        else:
                            report.judge_error = result.error or "bad_output"
                        try:
                            await sync_anthropic_requests(
                                self.ledger._db, error_class=result.error_class,
                                success=decision is not None, now=now,
                            )
                        except Exception:  # Owner alerts must not change trading decisions.
                            logger.exception("Hunting analyst owner request could not be saved")
                    except SQLAlchemyError:
                        raise  # A failed judge audit is a persistence failure, not permission to trade.
                    except Exception:
                        logger.exception("Hunt judge unavailable")
                        report.judge_error = "api_error"
                if decision is not None and await self._active():
                    for review in await self._ordered_reviews(decision.reviews, now):
                        await self._review(review, now, report, caps)
                    for proposal in decision.new_theses if listed else []:
                        valid, rejected = validate_proposal(proposal, listed, now.astimezone(ET).date(), self.cfg.hunt)
                        report.rejected.extend(rejected)
                        if valid is None:
                            declined += 1
                        else:
                            live = await self.store.open_and_waiting()
                            if any(r.proposal == valid.model_dump(mode="json") for r in live):
                                report.rejected.append(Rejection(valid.title, "duplicate live thesis", "duplicate"))
                                declined += 1
                            elif len(caps.new_theses) >= self.cfg.hunt.max_new_theses_per_run:
                                caps.reject(valid.title, "cap:new_theses_per_run", report)
                                declined += 1
                            else:
                                caps.new_theses.append(await self.store.create(valid, judge_run_id, now))
                if listed and await self._active():
                    records = await self.store.open_and_waiting()
                    symbols = sorted({
                        pick["symbol"] for record in records if record.status == "pending_entry"
                        for scenario in record.proposal["scenarios"]
                        if scenario["name"] == record.active_scenario
                        for pick in scenario["picks"] if pick["symbol"] in listed
                    })
                    fractionable = set()
                    lookup = getattr(self.broker, "fractionable", None)
                    if symbols and self.cfg.fractional_shares and callable(lookup):
                        try:
                            eligible = await lookup(symbols)
                            fractionable = {s for s in symbols if eligible.get(s) is True}
                        except Exception:  # noqa: BLE001 - safe fallback applies to this entire cycle
                            report.notes.append(
                                "Fractionable lookup unavailable; using whole-share buys for this run"
                            )
                    for record in records:
                        if record.status == "pending_entry":
                            await self._enter(record, listed, now, report, fractionable)
                            if report.unfilled:
                                break
                report.waiting = [r.id for r in await self.store.open_and_waiting()
                                  if r.status in ("waiting", "pending_entry")]
            except Exception as exc:  # noqa: BLE001 - broker/accounting failures abort the cycle
                report.aborted_reason = str(exc)
                report.cause_code = getattr(exc, "cause_code", "unknown")
                report.cause_details = getattr(exc, "details", {})
                report.notification_reported = getattr(exc, "notification_reported", False)
                logger.warning("Hunt cycle aborted: %s", exc)
            if judge_run_id is not None:
                try:
                    await self.store.record_run_declined(judge_run_id, declined)
                except Exception:  # Reporting metadata must not change execution or notifications.
                    logger.exception("Hunting idea counts could not be saved")
            self._schedule_notifications(report, now, caps)
            _bound_rejections(report)
            return report

    async def score_closed(self, now: datetime) -> list[dict]:
        """Score actual fills against the stored benchmark, with exact daily endpoints."""
        async with self._lock:
            now = _utc(now)
            async with self.store._db.session() as session:
                ids = list(await session.scalars(select(Thesis.id).where(
                    Thesis.status == "closed", Thesis.score.is_(None),
                ).order_by(Thesis.id)))
            scored = []
            for thesis_id in ids:
                record = await self.store.get(thesis_id)
                if record.opened_at is None or record.closed_at is None:
                    continue
                events = await self._events(thesis_id)
                plans = [e for e in events if e.kind == "entry_plan"]
                symbols = plans[0].detail.get("benchmark_symbols", []) if plans else []
                if not symbols or await self._holdings(thesis_id):
                    continue
                start = record.opened_at.astimezone(ET).date()
                end = record.closed_at.astimezone(ET).date()
                try:
                    closes, _ = await self.bars.daily_bars(
                        symbols, max(5, (now.date() - start).days + 5), now=now,
                    )
                    benchmark = benchmark_return(closes, symbols, start, end)
                except (ValueError, KeyError, TypeError):
                    continue  # Missing benchmark history must not become a fabricated score.
                if benchmark is None:
                    continue
                actual = await self._return(thesis_id)
                if actual is None:
                    continue
                reviews = [e.detail for e in events if e.kind == "review"]
                happened = (False if any(r["verdict"] == "proven_wrong" for r in reviews) else
                            True if any(r["verdict"] == "scenario_happened"
                                        and r["scenario"] == record.active_scenario for r in reviews) else None)
                score = {"thesis_id": thesis_id, "return": actual, "benchmark_return": benchmark,
                         "excess": actual - benchmark, "scenario_happened": happened,
                         "days_held": _days(record.opened_at, record.closed_at),
                         "position_gains": (await self._gain_state(record))["position_gains"]}
                await self.store.record_score(thesis_id, score, now)
                scored.append(score)
            return scored

    async def has_pending_scores(self) -> bool:
        """Missing completed benchmark history must leave the scoring job retryable."""
        async with self.store._db.session() as session:
            return await session.scalar(select(Thesis.id).where(
                Thesis.status == "closed", Thesis.score.is_(None),
                Thesis.opened_at.is_not(None), Thesis.closed_at.is_not(None),
            ).limit(1)) is not None
