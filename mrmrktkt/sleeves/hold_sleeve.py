"""Cash-only hold execution, with durable order intent and cumulative fill recovery."""
from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from mrmrktkt.core.config import V2Config
from mrmrktkt.core.scheduler import ET, MarketPhase, get_market_phase
from mrmrktkt.dashboard import messages
from mrmrktkt.dashboard.v2_views import next_rebalance_date
from mrmrktkt.data.alpaca_bars import AlpacaDailyBars
from mrmrktkt.data.sec_fundamentals import SecFundamentals
from mrmrktkt.execution.base import BrokerUnavailableError
from mrmrktkt.sleeves.execution import (
    TERMINAL,  # noqa: F401 - retained for existing callers
    QuoteBatch,
    broker_call,
    execute_orders,
    open_orders,  # noqa: F401 - retained for the v2 engine
    recover_orders,
)
from mrmrktkt.sleeves.hold_selection import Selection, momentum_12_1, ranking_group, select_holdings
from mrmrktkt.sleeves.ledger import SleeveLedger, make_client_order_id
from mrmrktkt.sleeves.rebalance import PlannedOrder, plan_rebalance, round_quantity_down
from mrmrktkt.storage.models import EventRecord, Sleeve, SleevePosition
from mrmrktkt.storage.operator_audit import record_reconciliation
from mrmrktkt.strategy.signals import Instrument

logger = logging.getLogger(__name__)


def _failure(text: str, code: str, **details) -> ValueError:
    error = ValueError(text)
    error.cause_code, error.details = code, details
    return error


@dataclass
class RebalanceReport:
    run_id: str
    dry_run: bool
    selection: Selection = field(default_factory=lambda: Selection([], [], [], []))
    planned: list[PlannedOrder] = field(default_factory=list)
    fills: list[dict] = field(default_factory=list)
    unfilled: list[dict] = field(default_factory=list)
    aborted_reason: str | None = None
    value_before: float = 0.0
    value_after: float | None = None
    cause_code: str | None = None
    cause_details: dict = field(default_factory=dict)
    avg_costs: dict[str, float] = field(default_factory=dict)
    first_purchase: bool = False
    resolved_cause: str | None = None
    halal_sale_during_pause: bool = False


class HoldSleeve:
    def __init__(
        self, cfg: V2Config, ledger: SleeveLedger, broker, bars: AlpacaDailyBars,
        sec: SecFundamentals, halal_list_fn: Callable[[], list[tuple[str, float]]],
        notify: Callable[[str], Awaitable[None]] | None = None,
        *, notifications=None, quote_source=None,
    ) -> None:
        self.cfg, self.ledger, self.broker = cfg, ledger, broker
        self.bars, self.sec, self.halal_list_fn, self.notify = bars, sec, halal_list_fn, notify
        self.notifications = notifications
        self.quote_source = quote_source
        self.orders_allowed: Callable[[], bool] = lambda: True
        self.running: Callable[[], bool] = lambda: True
        self.globally_paused: Callable[[], bool] = lambda: False
        self.poll_timeout = 60.0
        self.poll_interval = 1.0
        self.cancel_timeout = 5.0
        self._lock = asyncio.Lock()
        self._clock = lambda: datetime.now(UTC)
        self._mismatches: list[dict] = []
        self._costs: dict[str, float] = {}
        self._notification_tasks: set[asyncio.Task] = set()

    async def _notification(self, method: str, *args) -> None:
        try:
            if self.notifications is not None:
                await getattr(self.notifications, method)(*args)
        except Exception:
            logger.exception("Hold notification failed")

    async def _clear(self, *causes: str) -> None:
        for cause in causes:
            key = "problem:stocks:mismatch" if cause == "mismatch" else f"problem:hold:{cause}"
            await self._notification("clear", key)

    async def _clear_completed_job(self, off_list: bool) -> None:
        try:
            broad = ("partial", "rejected", "unknown", "alpaca", "order_unclear")
            if not off_list:
                await self._clear(*broad)
                return
            # A passing halal check does not finish a monthly order that was blocked.
            for problem in self.notifications.open_problems():
                if (problem.get("cause") in broad
                        and problem.get("facts", {}).get("job") == "halal_check"):
                    await self._notification("clear", problem["key"])
        except Exception:
            logger.exception("Hold completed-job notifications failed")

    def _queue_publish(self, report: RebalanceReport, now: datetime, off_list: bool,
                       paused: bool, already_reported: bool) -> None:
        try:
            if self.notifications is None:
                return
            if len(self._notification_tasks) >= 8:
                logger.warning("Hold notification queue is full")
                return
            task = asyncio.create_task(self._bounded_publish(
                deepcopy(report), now, off_list, paused, already_reported,
            ))
            self._notification_tasks.add(task)
            task.add_done_callback(self._notification_tasks.discard)
        except Exception:
            logger.exception("Hold receipt could not be queued")

    async def _bounded_publish(self, *args) -> None:
        try:
            await asyncio.wait_for(self._publish(*args), timeout=5)
        except Exception:
            logger.exception("Hold notification producer failed")

    async def flush_notifications(self) -> None:
        """Drain optional producers for shutdown and deterministic tests."""
        if self._notification_tasks:
            await asyncio.gather(*tuple(self._notification_tasks), return_exceptions=True)

    async def _split_notice(self, symbol: str, ratio: float, old: float, new: float) -> None:
        try:
            if self.notifications is None:
                return
            message = messages.stock_split(messages.StockSplitFacts(
                symbol=symbol, old_shares=old, new_shares=new,
                ratio_new=round(ratio) if ratio >= 1 else 1,
                ratio_old=1 if ratio >= 1 else round(1 / ratio),
            ))
            message = replace(message, metadata={"summary_once": True})
            await self.notifications.add_summary_line(f"stocks:split:{symbol}:{old:g}:{new:g}", message)
        except Exception:
            logger.exception("Stock split notification failed")

    async def _save_snapshot(self, report: RebalanceReport, now: datetime) -> None:
        """Keep the actual monthly selection and outcome, including partial attempts."""
        at = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
        payload = {
            "date": at.astimezone(ET).date().isoformat(),
            "run_id": report.run_id,
            "selection": asdict(report.selection),
            "report": {
                "fills": report.fills,
                "unfilled": report.unfilled,
                "aborted_reason": report.aborted_reason,
                "value_before": report.value_before,
                "value_after": report.value_after,
                "first_purchase": report.first_purchase,
                "cause_code": report.cause_code,
            },
        }
        async with self.ledger._db.session() as session:
            session.add(EventRecord(
                source="v2-hold", event_type="rebalance_snapshot", headline=report.run_id,
                content_snippet=json.dumps(payload, allow_nan=False), acted_on=True, created_at=at,
            ))
            await session.commit()

    async def _recover(self, report: RebalanceReport) -> None:
        await recover_orders(
            self.broker, self.ledger, "hold", poll_seconds=self.poll_interval,
            wait_seconds=self.poll_timeout, cancel_seconds=self.cancel_timeout,
            dry_run=report.dry_run, notifications=self.notifications, sale_costs=report.avg_costs,
            fills=report.fills, unfilled=report.unfilled,
        )

    async def _reconcile(self, dry_run: bool) -> tuple[list[str], dict[str, float]]:
        async with self.ledger._db.session() as session:
            positions = list(await session.scalars(select(SleevePosition).where(
                SleevePosition.sleeve.in_(("hold", "hunt")))))
        held = {p.symbol: p.quantity for p in positions if p.sleeve == "hold"}
        self._mismatches = []
        self._costs = {}
        try:
            self._costs = {p.symbol: p.avg_cost for p in positions if p.sleeve == "hold"}
        except Exception:
            logger.exception("Hold sale costs could not be read; omitting sale results")
        totals: dict[str, float] = {}
        for position in positions:
            totals[position.symbol] = totals.get(position.symbol, 0) + position.quantity
        actual = {}
        for pos in await broker_call(self.broker.get_positions):
            if pos.instrument != Instrument.STOCK or not math.isfinite(pos.quantity) or pos.quantity < 0:
                if not dry_run:
                    await record_reconciliation(self.ledger._db, source="v2-hold", account="stocks",
                                                ok=False, now=self._clock(), symbols=(pos.symbol,))
                raise BrokerUnavailableError(f"Unexpected broker position: {pos.symbol}",
                                             cause_code="foreign_holding", details={"symbol": pos.symbol})
            symbol = pos.symbol.replace(".", "-")
            actual[symbol] = actual.get(symbol, 0) + pos.quantity
        differences, splits = [], []
        for symbol in totals.keys() | actual.keys():
            expected = totals.get(symbol, 0)
            found = actual.get(symbol, 0)
            if math.isclose(expected, found, rel_tol=0, abs_tol=1e-6):
                continue
            ratio = found / expected if expected else 0
            split = any(abs(ratio / candidate - 1) <= 0.005
                        for n in range(2, 21) for candidate in (n, 1 / n))
            if split:
                splits.append((symbol, ratio, f"Split reconciliation: {expected:g} -> {found:g}"))
            else:
                differences.append(f"{symbol}: ledger {expected:g}, broker {found:g}")
                try:
                    self._mismatches.append({"symbol": symbol, "recorded": expected, "alpaca": found})
                except Exception:
                    logger.exception("Share mismatch details could not be captured")
        if not differences:
            for symbol, ratio, reason in splits:
                for position in positions:
                    if position.symbol != symbol:
                        continue
                    quantity = position.quantity * ratio
                    if not dry_run:
                        await self.ledger.set_quantity(position.sleeve, symbol, quantity, reason)
                    if position.sleeve == "hold":
                        held[symbol] = quantity
                        try:
                            self._costs[symbol] = position.avg_cost / ratio
                        except Exception:
                            logger.exception("Split-adjusted sale cost could not be captured")
                if not dry_run:
                    await self._split_notice(symbol, ratio, totals[symbol], actual[symbol])
        if not dry_run and not differences:
            await self._clear("mismatch", "foreign_holding")
        if not dry_run:
            await record_reconciliation(self.ledger._db, source="v2-hold", account="stocks",
                                        ok=not differences, now=self._clock(),
                                        symbols=(item["symbol"] for item in self._mismatches))
        return differences, held

    async def reconcile(self) -> list[str]:
        differences, _ = await self._reconcile(False)
        return differences

    async def _prices(self, symbols, closes) -> dict[str, float]:
        prices = await self.bars.last_prices(symbols)
        result = {}
        for symbol in symbols:
            price = prices.get(symbol)
            if price is None and symbol in closes:
                available = closes[symbol].dropna()
                if len(available):
                    price = float(available.iloc[-1])
            if price is None or not math.isfinite(price) or price <= 0:
                raise _failure(f"Missing or invalid price for {symbol}", "price", symbol=symbol)
            result[symbol] = price
        return result

    async def _check_order_permission(self, side: str, reason: str, off_list: bool,
                                      now: datetime | None = None) -> None:
        """Only daily halal sales bypass a pause; shutdown and disabling always veto."""
        strategy_active = side != "buy" or await self.ledger.state("hold") == "active"
        halal_sale = off_list and side == "sell" and reason == "exit_off_list"
        if (not self.running() or not self.cfg.hold.enabled or not strategy_active
                or (not halal_sale and not self.orders_allowed())):
            raise BrokerUnavailableError("Order placement paused", cause_code="off")
        if get_market_phase(now or self._clock()) != MarketPhase.MARKET_OPEN:
            raise BrokerUnavailableError("Market closed before order placement", cause_code="closed")

    async def _submit(self, order: PlannedOrder, report: RebalanceReport, off_list: bool,
                      quote_batch: QuoteBatch | None = None) -> None:
        async def guard() -> None:
            await self._check_order_permission(order.side, order.reason, off_list)
            if off_list and self.globally_paused():
                report.halal_sale_during_pause = True

        await execute_orders(
            self.broker, self.ledger, "hold", [order], report.run_id,
            poll_seconds=self.poll_interval, wait_seconds=self.poll_timeout,
            order_guard=guard, cancel_seconds=self.cancel_timeout,
            sequence=2 if off_list else None, notifications=self.notifications,
            sale_costs=report.avg_costs,
            fills=report.fills, unfilled=report.unfilled,
            quote_batch=quote_batch,
        )

    async def _run(self, dry_run: bool, now: datetime | None, off_list: bool) -> RebalanceReport:
        now = now or datetime.now(UTC)
        report = RebalanceReport(now.astimezone(ET).strftime("%Y%m%d"), dry_run)
        try:
            if not dry_run and not off_list and self.notifications is not None:
                report.resolved_cause = next((p["cause"] for p in self.notifications.open_problems()
                                             if p["key"].startswith("problem:hold:")
                                             and p.get("announced_at")), None)
        except Exception:
            logger.exception("Hold delayed receipt context could not be read")
        prices = {}
        paused = False
        notification_reported = False
        try:
            if not dry_run and get_market_phase(now) != MarketPhase.MARKET_OPEN:
                raise _failure("Market is closed", "closed")
            if not self.cfg.hold.enabled:
                raise _failure("Hold sleeve is disabled", "off")
            initialised = await self.ledger.is_initialised()
            if not initialised and not dry_run:
                raise _failure("Sleeve ledger is not initialised", "off")
            paused = initialised and await self.ledger.state("hold") != "active"
            if not dry_run:
                await self._check_order_permission(
                    "sell", "exit_off_list" if off_list else "rebalance", off_list, now,
                )
            if initialised:
                await self._recover(report)
                if not dry_run:
                    await self._clear("other_orders", "tidied")
                differences, held = await self._reconcile(dry_run)
                if differences:
                    raise _failure("; ".join(differences), "mismatch", mismatches=self._mismatches)
                report.avg_costs.update(self._costs)
                cash = await self.ledger.cash("hold")
            else:
                account = await broker_call(self.broker.get_account)
                equity = account.net_liquidation
                if not math.isfinite(equity) or equity <= 0:
                    raise ValueError("Positive account equity required for hypothetical planning")
                cash = equity * self.cfg.hold_share_pct / 100
                if not math.isfinite(cash) or cash < 0:
                    raise ValueError("Invalid hypothetical hold cash")
                held = {}
            report.first_purchase = not held and not report.fills
            try:
                ranked = await asyncio.to_thread(self.halal_list_fn)
            except Exception as exc:
                exc.cause_code = "halal_list"
                raise
            if not ranked:
                report.selection = Selection(list(held), [], [], ["halal list unavailable"])
                raise _failure("Halal list unavailable; no orders", "halal_list")
            if not dry_run:
                await self._clear("halal_list")
            group = list(ranking_group(ranked, list(held), self.cfg.hold))
            symbols = sorted(set(held) | (set() if off_list else set(group)))
            length = self.cfg.hold.momentum_lookback_days + self.cfg.hold.momentum_skip_days + 1
            closes = await self.bars.closes(symbols, 1 if off_list else length)
            if off_list:
                listed = {symbol for symbol, _ in ranked}
                targets = [symbol for symbol in held if symbol in listed]
                report.selection = Selection(targets, [], [s for s in held if s not in listed], [])
            else:
                roe = await self.sec.roe(group, now.astimezone(ET).date())
                momentum = momentum_12_1(closes, self.cfg.hold.momentum_lookback_days,
                                         self.cfg.hold.momentum_skip_days)
                report.selection = select_holdings(ranked, roe, momentum, list(held), self.cfg.hold)
            if not initialised:
                report.selection.notes.append(
                    f"Ledger uninitialised: hypothetical hold cash {cash:.2f} "
                    f"({self.cfg.hold_share_pct:g}% of account equity)"
                )
            needed = sorted(set(held) | set(report.selection.targets))
            prices = await self._prices(needed, closes)
            if not dry_run:
                await self._clear("price", "prices")
            report.value_before = cash + sum(qty * prices[s] for s, qty in held.items())
            fractionable = set()
            lookup = getattr(self.broker, "fractionable", None)
            if not off_list and self.cfg.fractional_shares and callable(lookup):
                try:
                    eligible = await lookup(report.selection.targets)
                    fractionable = {s for s in report.selection.targets if eligible.get(s) is True}
                except Exception:  # noqa: BLE001 - whole shares are the safe metadata fallback
                    report.selection.notes.append(
                        "Fractionable lookup unavailable; using whole-share buys for this run"
                    )
            if off_list:
                report.planned = [PlannedOrder(s, "sell", held[s], prices[s], "exit_off_list")
                                  for s in report.selection.exits_off_list if held[s]]
            else:
                report.planned = plan_rebalance(held, report.selection.targets, prices, cash,
                                                self.cfg.hold, off_list=report.selection.exits_off_list,
                                                fractionable=fractionable)
            if paused:
                report.planned = [order for order in report.planned if order.side == "sell"]
                if not report.planned and not off_list:
                    # Preserve the existing explicit paused/no-op result for callers.
                    report.aborted_reason = "Hold sleeve is paused; no sells planned"
                    report.cause_code = "paused"
            if dry_run:
                return report
            quote_batch = QuoteBatch(
                [order.symbol for order in report.planned] + report.selection.targets,
                self.quote_source, self.cfg.quote_timeout_seconds,
            )
            quote_batch.register_intents(
                make_client_order_id("hold", order.symbol, report.run_id,
                                     2 if off_list else 0 if order.side == "sell" else 1)
                for order in report.planned
            )
            if not off_list and not paused:
                # Sale proceeds can create buys that were absent from the initial estimate.
                quote_batch.register_intents(make_client_order_id("hold", symbol, report.run_id, 1)
                                             for symbol in report.selection.targets)
            for order in report.planned:
                if order.side == "sell":
                    await self._submit(order, report, off_list, quote_batch)
                    if report.unfilled:
                        raise BrokerUnavailableError("Unfilled sell remainder; stopping further orders", cause_code="partial")
            # Any unsold exit remains owned and blocks further orders, including small residuals.
            residuals = {p.symbol: p.quantity for p in await self.ledger.positions("hold")}
            for symbol in set(held) - set(report.selection.targets):
                if residuals.get(symbol, 0):
                    report.unfilled.append({"symbol": symbol, "side": "sell",
                                            "quantity": residuals[symbol],
                                            "reason": "exit remainder"})
            if report.unfilled:
                raise BrokerUnavailableError("Unfilled exit remainder; stopping further orders", cause_code="partial")
            if not off_list and not paused:
                held = {p.symbol: p.quantity for p in await self.ledger.positions("hold")}
                cash = await self.ledger.cash("hold")
                buys = [o for o in plan_rebalance(held, report.selection.targets, prices, cash,
                                                 self.cfg.hold, fractionable=fractionable)
                        if o.side == "buy"]
                # Estimated sale proceeds are never available to live buys. Retain 1% of real cash.
                cost = math.fsum(o.quantity * o.est_price for o in buys)
                factor = min(1.0, cash * 0.99 / cost) if cost else 1.0
                scaled = [replace(o, quantity=round_quantity_down(
                    o.quantity * factor, o.symbol in fractionable,
                )) for o in buys]
                while math.fsum(o.quantity * o.est_price for o in scaled) > cash * 0.99:
                    factor = math.nextafter(factor, 0)
                    scaled = [replace(o, quantity=round_quantity_down(
                        o.quantity * factor, o.symbol in fractionable,
                    )) for o in buys]
                buys = [o for o in scaled if o.quantity > 0
                        and (o.symbol not in fractionable or o.quantity * o.est_price >= 1)]
                report.planned = [o for o in report.planned if o.side == "sell"] + buys
                for order in buys:
                    available = await self.ledger.cash("hold") * 0.99
                    fractional = order.symbol in fractionable
                    qty = min(order.quantity, round_quantity_down(
                        available / order.est_price, fractional,
                    ))
                    if qty * order.est_price > available:
                        qty = round_quantity_down(math.nextafter(qty, 0), fractional)
                    if qty > 0 and (not fractional or qty * order.est_price >= 1):
                        await self._submit(replace(order, quantity=qty), report, False, quote_batch)
                        if report.unfilled:
                            raise BrokerUnavailableError("Unfilled buy remainder; stopping further orders", cause_code="partial")
            report.value_after = await self.ledger.value("hold", prices)
        except Exception as exc:  # noqa: BLE001 - stop the whole execution cycle on any failure
            report.aborted_reason = str(exc)
            report.cause_code = getattr(exc, "cause_code", None) or "unknown"
            report.cause_details = getattr(exc, "details", {})
            notification_reported = getattr(exc, "notification_reported", False)
            logger.warning("Hold run %s aborted: %s", report.run_id, exc)
        if not dry_run and not off_list:
            await self._save_snapshot(report, now)
        if not dry_run:
            self._queue_publish(report, now, off_list, paused, notification_reported)
        return report

    async def _receipt_context(self, report: RebalanceReport, off_list: bool) -> dict:
        """Optional receipt reads, bounded by the caller and never used for trading."""
        fills = {fill["client_order_id"]: fill for fill in report.fills}
        async with self.ledger._db.session() as session:
            account = await session.get(Sleeve, "hold")
            positions = list(await session.scalars(select(SleevePosition).where(
                SleevePosition.sleeve == "hold")))
            prefix = report.run_id if off_list else report.run_id[:6]
            rows = await session.scalars(select(EventRecord).where(
                EventRecord.source == "v2-hold", EventRecord.event_type == "order_intent",
                EventRecord.acted_on.is_(True), EventRecord.headline.like(f"v2-hold-{prefix}%"),
            ))
            for row in rows:
                # Existing client-ID sequence 2 belongs only to the daily halal check.
                sequence = row.headline.split("-", 4)[3]
                if (sequence == "2") != off_list:
                    continue
                data = json.loads(row.content_snippet)
                if data.get("filled_quantity", 0):
                    fills.setdefault(row.headline, {**data, "quantity": data["filled_quantity"],
                                                   "price": data["filled_price"]})
            last_resume = await session.scalar(select(EventRecord.id).where(
                EventRecord.source == "v2-controls", EventRecord.event_type == "sleeve_resumed",
                EventRecord.headline == "hold",
            ).order_by(EventRecord.id.desc()).limit(1))
            pause = await session.scalar(select(EventRecord).where(
                EventRecord.source == "v2-controls", EventRecord.event_type == "sleeve_paused",
                EventRecord.headline == "hold", EventRecord.id > (last_resume or 0),
            ).order_by(EventRecord.id).limit(1))
            month_complete = bool(await session.scalar(select(EventRecord.id).where(
                EventRecord.source == "v2-hold", EventRecord.event_type == "rebalance_complete",
                EventRecord.headline == report.run_id[:6],
            ).limit(1)))
            first_purchase = report.first_purchase
            if not off_list and not first_purchase:
                snapshots = await session.scalars(select(EventRecord).where(
                    EventRecord.source == "v2-hold", EventRecord.event_type == "rebalance_snapshot",
                    EventRecord.headline.like(report.run_id[:6] + "%"),
                ))
                first_purchase = any(json.loads(row.content_snippet).get("report", {}).get("first_purchase")
                                     for row in snapshots)
            return {"fills": list(fills.values()), "cash": account.cash,
                    "stock_count": len(positions), "pause_reason": account.state_reason,
                    "pause_since": (pause.created_at.replace(tzinfo=UTC) if pause and pause.created_at.tzinfo is None
                                    else pause.created_at if pause else None),
                    "first_purchase": first_purchase, "month_complete": month_complete}

    def _sales(self, fills: list[dict], report: RebalanceReport) -> tuple[messages.Sale, ...]:
        grouped: dict[str, list[dict]] = {}
        for fill in fills:
            if fill["side"] == "sell":
                grouped.setdefault(fill["symbol"], []).append(fill)
        sales = []
        for symbol, trades in grouped.items():
            quantity = math.fsum(fill["quantity"] for fill in trades)
            proceeds = math.fsum(fill["quantity"] * fill["price"] for fill in trades)
            costs = [fill.get("avg_cost", report.avg_costs.get(symbol)) for fill in trades]
            cost = (math.fsum(fill["quantity"] * avg for fill, avg in zip(trades, costs))
                    if all(avg is not None and math.isfinite(avg) and avg > 0 for avg in costs) else None)
            result = messages.Change(proceeds - cost, (proceeds / cost - 1) * 100) if cost else None
            sales.append(messages.Sale(symbol=symbol, shares=quantity, proceeds=proceeds,
                                       result=result, cost=cost))
        return tuple(sales)

    @staticmethod
    def _include_prior_sales(sales: tuple[messages.Sale, ...], facts: dict,
                             today: date) -> tuple[messages.Sale, ...]:
        if facts.get("observed_day") == today.isoformat():
            return sales
        result = []
        for sale in sales:
            prior = next((s for s in facts.get("sales", ()) if s["symbol"] == sale.symbol), None)
            if prior:
                proceeds = sale.proceeds + prior["proceeds"]
                cost = sale.cost + prior["cost"] if sale.cost is not None and prior.get("cost") is not None else None
                change = messages.Change(proceeds - cost, (proceeds / cost - 1) * 100) if cost else None
                sale = replace(sale, shares=sale.shares + prior["shares"], proceeds=proceeds,
                               cost=cost, result=change)
            result.append(sale)
        return tuple(result)

    async def _publish(self, report: RebalanceReport, now: datetime, off_list: bool,
                       paused: bool, already_reported: bool) -> None:
        """All optional reads, formatting and centre calls fail independently of orders."""
        try:
            if self.notifications is None:
                return
            context = {"fills": report.fills, "cash": None, "stock_count": None,
                       "pause_reason": None, "pause_since": None,
                       "first_purchase": report.first_purchase, "month_complete": None}
            try:
                context = await asyncio.wait_for(self._receipt_context(report, off_list), timeout=0.1)
            except Exception:
                logger.exception("Hold receipt context could not be read; using observed fills")
            today = now.astimezone(ET).date()
            previous_partial = next((p for p in self.notifications.open_problems()
                                     if p.get("key") == "problem:hold:partial"
                                     and p.get("facts", {}).get("partial_side") == "sell"), None)
            previous_facts = previous_partial.get("facts", {}) if previous_partial else {}
            earlier_sale_during_pause = bool(previous_facts.get("globally_paused")
                                             or previous_facts.get("earlier_sale_during_pause"))
            cause = "partial" if report.unfilled else report.cause_code
            if cause and cause != "paused":
                if already_reported or cause in {"off", "closed", "tidied"}:
                    return
                rebalance_due = (context["month_complete"] is False and
                                 date.fromisoformat(next_rebalance_date(today, False)) <= today)
                job = ("rebalance" if not off_list or (rebalance_due and not self.globally_paused()
                                                      and not report.halal_sale_during_pause)
                       else "halal_check")
                facts = {"domain": "hold", "job": job,
                         "receipt_follows": job == "rebalance", "raw_text": report.aborted_reason,
                         "halal_check_waits": off_list,
                         "hunting_blocked": self.cfg.hunt.enabled,
                         "globally_paused": report.halal_sale_during_pause,
                         "earlier_sale_during_pause": earlier_sale_during_pause,
                         **report.cause_details}
                if cause == "other_orders":
                    facts["symbol"] = next(iter(facts.get("other_symbols", ())), None)
                if cause == "partial":
                    remainder = report.unfilled[0]
                    retry_at = now + timedelta(minutes=15)
                    if get_market_phase(retry_at) == MarketPhase.MARKET_OPEN:
                        facts["retry_at"] = retry_at.isoformat()
                    sales = self._sales(context["fills"], report)
                    if off_list:
                        sales = self._include_prior_sales(sales, previous_facts, today)
                    filled_shares = math.fsum(f["quantity"] for f in context["fills"]
                                             if f["symbol"] == remainder["symbol"]
                                             and f["side"] == remainder["side"])
                    facts.update(done_count=len({f["symbol"] for f in context["fills"] if f["side"] == "buy"}),
                                 planned_count=len({o.symbol for o in report.planned if o.side == "buy"}),
                                 cash=context["cash"], symbol=remainder["symbol"],
                                 partial_side=remainder["side"], filled_shares=filled_shares,
                                 requested_shares=filled_shares + remainder["quantity"],
                                 remaining_shares=remainder["quantity"], observed_day=today.isoformat(),
                                 sales=[asdict(sale) for sale in sales])
                    if off_list and remainder["side"] == "sell":
                        facts["receipt_follows"] = True
                        total_sold = next((s.shares for s in sales if s.symbol == remainder["symbol"]), filled_shares)
                        facts.update(filled_shares=total_sold,
                                     requested_shares=total_sold + remainder["quantity"])
                key = "problem:stocks:mismatch" if cause == "mismatch" else f"problem:hold:{cause}"
                await self.notifications.report(key, cause, facts)
                return
            await self._clear_completed_job(off_list)
            if not paused:
                await self._clear("refused")
            next_date = (date.fromisoformat(next_rebalance_date(
                today, month_complete=context["month_complete"] if off_list else True,
            )) if not off_list or context["month_complete"] is not None else None)
            fills = context["fills"]
            sales = self._sales(fills, report)
            if off_list:
                if sales:
                    completed_remainder = (len(sales) == 1 and
                                           sales[0].symbol == previous_facts.get("symbol") and
                                           bool(previous_partial and previous_partial.get("announced_at")))
                    sales = self._include_prior_sales(sales, previous_facts, today)
                    await self.notifications.send(messages.hold_offlist_exit(messages.HoldOfflistExitFacts(
                        now=now, sales=sales, next_date=next_date,
                        completed_remainder=completed_remainder,
                        remaining_shares=previous_facts.get("remaining_shares"),
                        globally_paused=report.halal_sale_during_pause,
                        earlier_sale_during_pause=earlier_sale_during_pause,
                    )))
                return
            if paused:
                reason = context["pause_reason"]
                reason = reason if reason in {"manual", "drawdown", "underperformance", "refused"} else "unknown"
                if reason == "unknown" and any(p.get("cause") == "refused"
                        and p.get("key") == "problem:hold:refused" for p in self.notifications.open_problems()):
                    reason = "refused"
                limit = (self.cfg.hold.drawdown_pause_pct if reason == "drawdown"
                         else self.cfg.hold.underperform_pause_pts if reason == "underperformance" else None)
                message = messages.hold_rebalance_paused_noop(messages.HoldRebalancePausedNoopFacts(
                    now=now, month=today, since=context["pause_since"], reason=reason,
                    stock_count=context["stock_count"], limit=limit, sold=sales,
                    keep_rank=self.cfg.hold.keep_rank,
                    halal_sold=tuple(dict.fromkeys(f["symbol"] for f in fills if f.get("reason") == "exit_off_list")),
                    trimmed=tuple(dict.fromkeys(f["symbol"] for f in fills if f.get("reason") == "trim")),
                ))
            else:
                buys = [fill for fill in fills if fill["side"] == "buy"]
                new_buys = [fill for fill in buys if fill.get("reason") != "top_up"]
                exits = [fill for fill in fills if fill["side"] == "sell" and fill.get("reason") != "trim"]
                message = messages.hold_rebalance_report(messages.HoldRebalanceReportFacts(
                    now=now, month=today, next_date=next_date, hold_value=report.value_after,
                    cash=context["cash"], first_purchase=context["first_purchase"] and bool(buys),
                    stock_count=context["stock_count"], sold=self._sales(exits, report),
                    bought=tuple(messages.Purchase(symbol=symbol, amount=math.fsum(
                        f["quantity"] * f["price"] for f in new_buys if f["symbol"] == symbol))
                        for symbol in dict.fromkeys(f["symbol"] for f in new_buys)),
                    top_up=tuple(dict.fromkeys(f["symbol"] for f in buys if f.get("reason") == "top_up")),
                    trimmed=tuple(dict.fromkeys(f["symbol"] for f in fills if f.get("reason") == "trim")),
                    halal_sold=tuple(dict.fromkeys(f["symbol"] for f in exits if f.get("reason") == "exit_off_list")),
                    keep_rank=self.cfg.hold.keep_rank,
                    whole_shares=all(float(f["quantity"]).is_integer() for f in buys),
                    delayed_at=now if report.resolved_cause else None,
                    resolved_cause=report.resolved_cause or "unknown",
                    trading_cost=max(0, report.value_before - report.value_after) if report.value_after else None,
                ))
            await self.notifications.send(message)
        except Exception:
            logger.exception("Hold catalogue notification failed")

    async def rebalance(self, dry_run: bool = False, now: datetime | None = None) -> RebalanceReport:
        async with self._lock:
            return await self._run(dry_run, now, False)

    async def sell_off_list(self, now: datetime | None = None) -> RebalanceReport:
        async with self._lock:
            return await self._run(False, now, True)
