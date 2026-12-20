"""Shared durable stock-order intents, cumulative fills and interrupted-run recovery."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime

from sqlalchemy import select

from mrmrktkt.dashboard.messages import Message
from mrmrktkt.data.base import Quote
from mrmrktkt.execution.base import (
    BrokerUnavailableError,
    Order,
    OrderStatus,
    OrderType,
)
from mrmrktkt.sleeves.costs import quote_usability, trade_cost
from mrmrktkt.sleeves.ledger import (
    SleeveLedger,
    make_client_order_id,
    sleeve_of_client_order_id,
)
from mrmrktkt.sleeves.rebalance import PlannedOrder
from mrmrktkt.storage.models import EventRecord
from mrmrktkt.strategy.signals import Action, Instrument

logger = logging.getLogger(__name__)
TERMINAL = {OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED}


def _failure_category(exc: Exception) -> str:
    """Return categories only: SDK messages and chained errors can contain secrets."""
    failure_type = type(exc)
    if type(exc) is BrokerUnavailableError:
        original_type = getattr(exc, "failure_type", None)
        if isinstance(original_type, type) and issubclass(original_type, Exception):
            failure_type = original_type
    category = failure_type.__name__
    for via_response in (False, True):
        try:
            source = getattr(exc, "response", None) if via_response else exc
            status = getattr(source, "status_code", None)
            if type(status) is int and 100 <= status <= 599:
                category += f", HTTP {status}"
                break
        except Exception:  # noqa: BLE001, S110 -- unsafe status properties cannot block orders
            pass
    return category


class QuoteBatch:
    """One optional quote observation shared by all legs of a caller's order plan.

    Fetch lazily after the first submission guard. A timed-out producer is cancelled
    without awaiting its cleanup: market-data cleanup cannot hold up an order.
    """

    def __init__(self, symbols, source=None, timeout: float = 3.0):
        self.symbols = list(dict.fromkeys(symbols))
        self.source = source
        self.timeout = timeout
        self._quotes = None
        self._taken_at = None
        self._intent_ids: set[str] = set()

    def register_intents(self, ids) -> None:
        self._intent_ids.update(ids)

    async def prepare(self, existing: Mapping) -> None:
        # A retry may lead a mixed old/new plan. Capture its new legs' reference
        # before that retry is submitted, while leaving recovery-only runs offline.
        if self._quotes is None and self._intent_ids - existing.keys():
            await self._fetch()

    @staticmethod
    def _consume(task) -> None:
        if not task.cancelled():
            task.exception()

    async def _fetch(self) -> None:
        self._quotes = {}
        if self.source is None or not self.symbols:
            return
        task = None
        try:
            timeout = float(self.timeout)
            if not math.isfinite(timeout) or not 0 < timeout <= 3:
                return

            async def request():
                return await self.source(self.symbols, timeout=timeout)

            task = asyncio.create_task(request())
            done, _ = await asyncio.wait({task}, timeout=timeout)
            if done and not task.cancelled():
                quotes = task.result()
                if isinstance(quotes, Mapping):
                    self._quotes = quotes
                    self._taken_at = datetime.now(UTC)
        except Exception as exc:  # noqa: BLE001 -- optional observation cannot block orders
            logger.warning("Stock quote observation unavailable (%s)", _failure_category(exc))
        finally:
            if task is not None:
                if not task.done():
                    task.cancel()
                task.add_done_callback(self._consume)

    async def reference(self, symbol: str) -> dict | None:
        try:
            if self._quotes is None:
                await self._fetch()
            quote = self._quotes.get(symbol)
            if not isinstance(quote, Mapping):
                return {"bid": None, "ask": None, "mid": None,
                        "usable": False, "reason": "no_quote"}

            def number(key):
                try:
                    if not isinstance(quote.get(key), (int, float)) or isinstance(quote.get(key), bool):
                        return None
                    value = float(quote.get(key))
                    return value if math.isfinite(value) else None
                except (TypeError, ValueError, OverflowError):
                    return None

            bid, ask = number("bid"), number("ask")
            mid = (bid / 2 + ask / 2) if bid is not None and ask is not None else None
            raw_at = quote.get("quote_at")
            quote_at = raw_at if isinstance(raw_at, datetime) else None
            if isinstance(raw_at, str):
                try:
                    quote_at = datetime.fromisoformat(raw_at)
                except ValueError:
                    pass
            if quote_at is not None:
                quote_at = (quote_at.replace(tzinfo=UTC) if quote_at.tzinfo is None
                            else quote_at.astimezone(UTC))
            age_seconds = (datetime.now(UTC) - quote_at).total_seconds() if quote_at else None
            usability = quote_usability(quote.get("bid"), quote.get("ask"), age_seconds)
            return {"bid": bid, "ask": ask, "mid": mid, "last": number("last"),
                    "quote_at": quote_at.isoformat() if quote_at else raw_at if isinstance(raw_at, str) else None,
                    "taken_at": self._taken_at.isoformat(), "age_seconds": age_seconds,
                    "feed": quote.get("feed") if isinstance(quote.get("feed"), str) else None,
                    "usable": usability["usable"], "reason": usability["reason"]}
        except Exception as exc:  # noqa: BLE001 -- optional reference cannot block orders
            logger.warning("Stock quote reference could not be recorded (%s)", _failure_category(exc))
            return None


def _quantity_remainder(requested: float, filled: float) -> float:
    """Ignore only representational roundoff, preserving real unfilled shares."""
    remaining = requested - filled
    tolerance = 4 * max(math.ulp(requested), math.ulp(filled))
    return 0.0 if abs(remaining) <= tolerance else remaining


async def call(method, *args):
    """Support the paper broker's synchronous read helpers as well as async brokers."""
    result = method(*args)
    return await result if inspect.isawaitable(result) else result


async def broker_call(method, *args):
    """Keep the original broker failure, with a cause assigned at its boundary."""
    try:
        return await call(method, *args)
    except Exception as exc:
        try:
            if not getattr(exc, "cause_code", None):
                exc.cause_code = "alpaca"
        except Exception:
            logger.exception("Broker failure cause could not be captured")
        raise


async def open_orders(broker) -> list:
    if hasattr(broker, "get_open_orders"):
        return await broker_call(broker.get_open_orders)
    if hasattr(broker, "get_pending_orders"):
        orders = await broker_call(broker.get_pending_orders)
        if orders:
            raise BrokerUnavailableError("Broker cannot identify pending orders safely", cause_code="order_unclear")
        return []
    raise BrokerUnavailableError("Broker cannot enumerate open orders", cause_code="order_unclear")


class _Executor:
    def __init__(self, broker, ledger, sleeve, poll_seconds, wait_seconds,
                 cancel_seconds, notify, fills, unfilled, notifications=None, sale_costs=None):
        self.broker, self.ledger, self.sleeve = broker, ledger, sleeve
        self.poll_interval, self.poll_timeout = poll_seconds, wait_seconds
        self.cancel_timeout = cancel_seconds
        self.fills = fills if fills is not None else []
        self.unfilled = unfilled if unfilled is not None else []
        self.notifications = notifications
        self.sale_costs = sale_costs or {}
        self.problem_details = {}

    async def _refusal(self, data: dict, qty: float, price: float, exc: Exception,
                       raw_text: str) -> None:
        try:
            if self.notifications is not None:
                await self.notifications.report(f"problem:{self.sleeve}:refused", "refused", {
                    "domain": "hold", "strategy": "Hold" if self.sleeve == "hold" else "Hunting",
                    "side": data["side"], "symbol": data["symbol"], "shares": qty,
                    "amount": qty * price, "reason": getattr(exc, "refusal_code", "unknown"),
                    "raw_text": raw_text,
                })
        except Exception:
            logger.exception("Stock fill-refusal notification failed")

    async def _intents(self, pending_only: bool = False) -> dict[str, EventRecord]:
        async with self.ledger._db.session() as session:
            query = select(EventRecord).where(
                EventRecord.source == f"v2-{self.sleeve}", EventRecord.event_type == "order_intent",
            ).order_by(EventRecord.id)
            if pending_only:
                query = query.where(EventRecord.acted_on.is_(False))
            return {row.headline: row for row in await session.scalars(query)}

    async def _intent(self, coid: str, order: PlannedOrder, quote_batch=None) -> EventRecord:
        intents = await self._intents()
        if quote_batch is not None:
            await quote_batch.prepare(intents)
        existing = intents.get(coid)
        if existing is not None:
            return existing
        data = {"symbol": order.symbol, "side": order.side,
                "quantity": order.quantity, "reason": order.reason}
        if quote_batch is not None:
            reference = await quote_batch.reference(order.symbol)
            if reference is not None:
                data["ref"] = reference
        # Cost is part of the existing durable intent, surviving a sale and restart.
        try:
            if order.side == "sell" and order.symbol in self.sale_costs:
                cost = float(self.sale_costs[order.symbol])
                if math.isfinite(cost) and cost > 0:
                    data["avg_cost"] = cost
        except Exception:
            logger.exception("Sale cost could not be saved with the order intent")
        row = EventRecord(
            source=f"v2-{self.sleeve}", event_type="order_intent", headline=coid,
            content_snippet=json.dumps(data), acted_on=False,
        )
        async with self.ledger._db.session() as session:
            session.add(row)
            await session.commit()
        return row

    async def _complete_intent(self, row: EventRecord, result) -> None:
        payload = json.loads(row.content_snippet)
        payload.update(order_id=result.order_id, filled_quantity=result.filled_quantity,
                       filled_price=result.filled_price, status=str(result.status))
        try:
            payload["cost"] = trade_cost(payload["side"], result.filled_price,
                                         result.filled_quantity, payload.get("ref"))
        except Exception as exc:  # noqa: BLE001 -- optional cost cannot block fill recording
            logger.error("Stock fill cost could not be recorded (%s)", _failure_category(exc))
        async with self.ledger._db.session() as session:
            stored = await session.get(EventRecord, row.id)
            stored.content_snippet = json.dumps(payload)
            stored.acted_on = True
            await session.commit()

    async def _lookup(self, coid: str, order_id: str | None = None):
        if hasattr(self.broker, "get_order_by_client_order_id"):
            return await broker_call(self.broker.get_order_by_client_order_id, coid)
        if order_id and hasattr(self.broker, "get_order_by_id"):
            return await broker_call(self.broker.get_order_by_id, order_id)
        raise BrokerUnavailableError("Broker cannot recover this order's cumulative fill", cause_code="order_unclear")

    async def _book(self, row: EventRecord, result) -> None:
        data = json.loads(row.content_snippet)
        for key in ("symbol", "side"):
            if getattr(result, key, data[key]) != data[key]:
                raise BrokerUnavailableError(f"Broker order identity mismatch: {row.headline}", cause_code="order_unclear")
        qty, price = result.filled_quantity, result.filled_price
        if (not math.isfinite(qty) or qty < 0
                or _quantity_remainder(data["quantity"], qty) < 0):
            raise BrokerUnavailableError(f"Invalid cumulative quantity for {row.headline}", cause_code="order_unclear")
        if qty:
            try:
                await self.ledger.record_fill(
                    self.sleeve, data["symbol"], data["side"], qty, price, 0,
                    row.headline, result.timestamp,
                )
            except ValueError as exc:
                reason = (f"Ledger refused real fill {row.headline}: {data['side']} "
                          f"{qty} {data['symbol']} @ {price}: {exc}")
                await self.ledger.set_state(self.sleeve, "paused", reason)
                await self._refusal(data, qty, price, exc, reason)
                failure = BrokerUnavailableError(reason, cause_code="refused")
                failure.notification_reported = True
                raise failure from exc
            observation = {**data, "client_order_id": row.headline,
                           "quantity": qty, "price": price}
            self.fills[:] = [fill for fill in self.fills
                               if fill["client_order_id"] != row.headline]
            self.fills.append(observation)

    async def _finish(self, row: EventRecord, result, cancel_now: bool = False) -> None:
        deadline = asyncio.get_running_loop().time() + self.poll_timeout
        await self._book(row, result)
        while result.status not in TERMINAL and not cancel_now:
            if asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(self.poll_interval)
            result = await self._lookup(row.headline, result.order_id)
            if result is None:
                raise BrokerUnavailableError(f"Order disappeared: {row.headline}", cause_code="order_unclear")
            await self._book(row, result)
        if result.status not in TERMINAL:
            await broker_call(self.broker.cancel_order, result.order_id)
            # Cancellation acknowledgment is not final; a late fill may have raced it.
            deadline = asyncio.get_running_loop().time() + self.cancel_timeout
            while True:
                result = await self._lookup(row.headline, result.order_id)
                if result is None:
                    raise BrokerUnavailableError(f"Cancelled order disappeared: {row.headline}", cause_code="order_unclear")
                await self._book(row, result)
                if result.status in TERMINAL:
                    break
                if asyncio.get_running_loop().time() >= deadline:
                    raise BrokerUnavailableError(f"Cancellation unconfirmed: {row.headline}", cause_code="order_unclear")
                await asyncio.sleep(self.poll_interval)
        data = json.loads(row.content_snippet)
        remaining = _quantity_remainder(data["quantity"], result.filled_quantity)
        if remaining:
            self.unfilled.append({**data, "client_order_id": row.headline,
                                    "quantity": remaining, "status": str(result.status),
                                    "reason": result.message or "unfilled remainder cancelled"})
        await self._complete_intent(row, result)
        if result.status == OrderStatus.REJECTED:
            raise BrokerUnavailableError(f"Order rejected: {row.headline}: {result.message}", cause_code="rejected")

    async def _recover(self, dry_run: bool) -> None:
        orders = await open_orders(self.broker)
        held_orders = [o for o in orders
                       if sleeve_of_client_order_id(getattr(o, "client_order_id", None)) == self.sleeve]
        if len(held_orders) != len(orders):
            other_symbols = []
            try:
                other_symbols = sorted({getattr(o, "symbol", "") for o in orders
                                        if o not in held_orders and getattr(o, "symbol", "")})
            except Exception:
                logger.exception("Other open-order symbols could not be captured")
            raise BrokerUnavailableError(
                f"Other open account orders prevent safe {self.sleeve} execution",
                cause_code="other_orders", details={"other_symbols": other_symbols},
            )
        pending = await self._intents(pending_only=True)
        if dry_run:
            if pending or held_orders:
                raise BrokerUnavailableError(f"Unfinished {self.sleeve} orders require recovery before planning", cause_code="order_unclear")
            return
        # Recover fills BEFORE reconciling quantities: a crash after a fill is not a split.
        for order in held_orders:
            coid = order.client_order_id
            if coid not in pending:
                if not order.symbol or order.side not in ("buy", "sell") or order.quantity <= 0:
                    raise BrokerUnavailableError(f"Cannot identify open {self.sleeve} order {coid}", cause_code="order_unclear")
                pending[coid] = await self._intent(
                    coid, PlannedOrder(order.symbol, order.side, order.quantity, 0, "recovery"),
                )
        recovered_open = bool(held_orders)
        for coid, row in pending.items():
            data = json.loads(row.content_snippet)
            self.problem_details = {"symbol": data["symbol"], "side": data["side"]}
            result = await self._lookup(coid)
            if result is None:
                # An intent can precede an unsuccessful submission; only the same ID may be retried.
                continue
            was_open = result.status not in TERMINAL
            await self._finish(row, result, cancel_now=was_open)
            recovered_open |= was_open
        if recovered_open:
            raise BrokerUnavailableError(f"Previous {self.sleeve} orders cancelled and fills recovered; retry next cycle", cause_code="tidied")

    async def _submit(self, order: PlannedOrder, run_id: str, order_guard, sequence,
                      quote_batch=None) -> None:
        self.problem_details = {"symbol": order.symbol, "side": order.side}
        await call(order_guard)
        seq = sequence if sequence is not None else (0 if order.side == "sell" else 1)
        coid = make_client_order_id(self.sleeve, order.symbol, run_id, seq)
        row = await self._intent(coid, order, quote_batch)
        data = json.loads(row.content_snippet)
        if row.acted_on:
            remaining = _quantity_remainder(data["quantity"], data["filled_quantity"])
            if remaining:
                self.unfilled.append({**data, "client_order_id": coid, "quantity": remaining})
            return
        result = None
        if hasattr(self.broker, "get_order_by_client_order_id"):
            result = await self._lookup(coid)
        elif data.get("order_id"):
            result = await self._lookup(coid, data["order_id"])
        if result is None:
            # A fresh estimate must never enlarge a durable intent on retry.
            quantity = min(order.quantity, data["quantity"])
            if order.side == "sell":
                owned = {p.symbol: p.quantity for p in await self.ledger.positions(self.sleeve)}
                holding = owned.get(order.symbol, 0)
                if quantity > holding:
                    if _quantity_remainder(quantity, holding):
                        raise BrokerUnavailableError("Sell exceeds sleeve holding", cause_code="order_unclear")
                    quantity = holding
            if hasattr(self.broker, "update_quote"):
                self.broker.update_quote(Quote(order.symbol, order.est_price, order.est_price,
                                               order.est_price, 0))
            request = Order(order.symbol, Action(order.side), Instrument.STOCK,
                            OrderType.MARKET, quantity, client_order_id=coid)
            # Recheck after intent/lookup I/O, immediately before placement.
            await call(order_guard)
            try:
                result = await broker_call(self.broker.place_order, request)
            except Exception:
                # A timeout/422 can follow acceptance. Recover this exact ID, never mint another.
                if hasattr(self.broker, "get_order_by_client_order_id"):
                    result = await self._lookup(coid)
                if result is not None:
                    await self._finish(row, result)
                raise
            if result.status == OrderStatus.REJECTED and hasattr(self.broker, "get_order_by_client_order_id"):
                existing = await self._lookup(coid)
                if existing is not None:
                    result = existing
        await self._finish(row, result)


async def execute_orders(
    broker, ledger: SleeveLedger, sleeve: str, orders: list[PlannedOrder], run_id: str,
    *, poll_seconds: float, wait_seconds: float,
    order_guard: Callable[[], None | Awaitable[None]],
    cancel_seconds: float = 5.0, sequence: int | None = None,
    notify: Callable[[Message], Awaitable[None]] | None = None,
    fills: list[dict] | None = None, unfilled: list[dict] | None = None,
    notifications=None, sale_costs: dict[str, float] | None = None,
    quote_source=None, quote_timeout: float = 3.0, quote_batch: QuoteBatch | None = None,
) -> tuple[list[dict], list[dict]]:
    """Execute in caller order; caller-owned lists retain observations on an exception.

    Poll interval and fill-wait timeout are separate from cancellation confirmation.
    The async guard supports checking durable sleeve state. ``sequence`` preserves
    an orchestration-specific client ID (hold off-list exits use 2).
    """
    executor = _Executor(broker, ledger, sleeve, poll_seconds, wait_seconds,
                         cancel_seconds, notify, fills, unfilled, notifications, sale_costs)
    if quote_batch is None and quote_source is not None:
        quote_batch = QuoteBatch((order.symbol for order in orders), quote_source, quote_timeout)
    if quote_batch is not None:
        quote_batch.register_intents(
            make_client_order_id(sleeve, order.symbol, run_id,
                                 sequence if sequence is not None else (0 if order.side == "sell" else 1))
            for order in orders
        )
    try:
        for order in orders:
            await executor._submit(order, run_id, order_guard, sequence, quote_batch)
            if executor.unfilled:
                break
    except Exception as exc:
        try:
            exc.details = {**executor.problem_details, **getattr(exc, "details", {}),
                           "had_fills": bool(executor.fills)}
        except Exception:
            logger.exception("Order failure details could not be captured")
        raise
    return executor.fills, executor.unfilled


async def recover_orders(
    broker, ledger: SleeveLedger, sleeve: str, *, poll_seconds: float,
    wait_seconds: float, cancel_seconds: float = 5.0, dry_run: bool = False,
    notify: Callable[[Message], Awaitable[None]] | None = None,
    fills: list[dict] | None = None, unfilled: list[dict] | None = None,
    notifications=None, sale_costs: dict[str, float] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Recover before reconciliation; dry runs inspect unfinished work without writes."""
    executor = _Executor(broker, ledger, sleeve, poll_seconds, wait_seconds,
                         cancel_seconds, notify, fills, unfilled, notifications, sale_costs)
    try:
        await executor._recover(dry_run)
    except Exception as exc:
        try:
            exc.details = {**executor.problem_details, **getattr(exc, "details", {}),
                           "had_fills": bool(executor.fills)}
        except Exception:
            logger.exception("Recovery failure details could not be captured")
        raise
    return executor.fills, executor.unfilled
