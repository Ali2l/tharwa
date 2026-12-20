"""Durable crypto intents; terminal fees and dust are booked exactly once."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update

from mrmrktkt.crypto_swing.alpaca import (
    SubmissionAcceptedUnknown,
    SubmissionRejected,
    failure,
)
from mrmrktkt.crypto_swing.amounts import (
    buy_notional,
    buy_reservation,
    compare_quantity,
    decimal,
    money_difference,
    quantity_difference,
)
from mrmrktkt.execution.base import BrokerUnavailableError, OrderStatus
from mrmrktkt.sleeves.execution import call
from mrmrktkt.sleeves.ledger import make_client_order_id
from mrmrktkt.storage.models import EventRecord, SleeveTransaction
from mrmrktkt.storage.operator_audit import record_reconciliation

TERMINAL = {OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED}
logger = logging.getLogger(__name__)


def _reservation(row, data):
    if "reserved_cash" in data:
        return decimal(data["reserved_cash"])
    # Pre-reservation intents must protect cash immediately, including after restart.
    if (data["side"] == "buy" and data.get("notional") is not None
            and (not row.acted_on and data.get("submission_attempted")
                 or data.get("status") == "not_accepted")):
        return buy_reservation(data["notional"], data["cost_bps"])
    return decimal(0)


async def read_reserved_cash(ledger):
    """Read durable reservations without needing a connected broker or executor."""
    async with ledger._db.session() as session:
        rows = await session.scalars(select(EventRecord).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "order_intent"))
        return float(sum((_reservation(row, json.loads(row.content_snippet)) for row in rows), decimal(0)))


class CryptoExecutor:
    def __init__(self, broker, ledger, cost_bps, *, poll_seconds=2, wait_seconds=60,
                 cancel_seconds=60, clock=None, monotonic_clock=None):
        self.broker, self.ledger, self.cost_bps = broker, ledger, cost_bps
        self.poll_seconds, self.wait_seconds = poll_seconds, wait_seconds
        self.cancel_seconds = cancel_seconds
        self.fills, self.unfilled = [], []
        self.problems, self.blocked_symbols = [], set()
        self.pending = {}
        self.clock = clock or (lambda: datetime.now(UTC))
        self.monotonic_clock = monotonic_clock or time.monotonic
        self._absence_windows = {}
        self._retired_cursor = 0
        self._owner_task = None
        self._owner_token = None
        self._owner_lock = asyncio.Lock()
        self._lease_seconds = 300

    @asynccontextmanager
    async def ownership(self):
        """Fence all recovery and trading with one renewable SQLite owner."""
        task = asyncio.current_task()
        if self._owner_task is task:
            yield
            return
        async with self._owner_lock:
            token = uuid.uuid4().hex
            async with self.ledger._db.session() as session:
                await session.execute(text("BEGIN IMMEDIATE"))
                row = await session.scalar(select(EventRecord).where(
                    EventRecord.source == "v2-crypto", EventRecord.event_type == "execution_owner",
                ).limit(1))
                previous = json.loads(row.content_snippet) if row else {}
                if previous.get("expires", 0) > time.time():
                    raise failure("Another crypto executor owns recovery and trading", "order_unclear")
                data = json.dumps({"token": token, "expires": time.time() + self._lease_seconds})
                if row is None:
                    row = EventRecord(source="v2-crypto", event_type="execution_owner",
                                      headline="crypto", content_snippet=data, acted_on=False)
                    session.add(row)
                else:
                    await session.execute(update(EventRecord).where(
                        EventRecord.id == row.id, EventRecord.content_snippet == row.content_snippet,
                    ).values(content_snippet=data))
                await session.commit()
                self._owner_id = row.id
            self._owner_task, self._owner_token = task, token
            self._lease_expires = time.time() + self._lease_seconds
            heartbeat = asyncio.create_task(self._heartbeat())
            try:
                yield
            finally:
                heartbeat.cancel()
                try:
                    try:
                        with suppress(asyncio.CancelledError):
                            await heartbeat
                    finally:
                        async with self.ledger._db.session() as session:
                            await session.execute(text("BEGIN IMMEDIATE"))
                            row = await session.get(EventRecord, self._owner_id)
                            if row and json.loads(row.content_snippet).get("token") == token:
                                await session.execute(update(EventRecord).where(
                                    EventRecord.id == row.id, EventRecord.content_snippet == row.content_snippet,
                                ).values(content_snippet=json.dumps({"token": token, "expires": 0})))
                            await session.commit()
                finally:
                    self._owner_task = self._owner_token = None

    async def _heartbeat(self):
        while True:
            await asyncio.sleep(self._lease_seconds / 3)
            await self._check_owner()

    async def _fence(self, session):
        row = await session.get(EventRecord, getattr(self, "_owner_id", None))
        data = json.loads(row.content_snippet) if row else {}
        if (self._owner_token is None or data.get("token") != self._owner_token
                or data.get("expires", 0) <= time.time()):
            raise failure("Crypto execution ownership expired", "order_unclear")
        self._lease_expires = time.time() + self._lease_seconds
        await session.execute(update(EventRecord).where(
            EventRecord.id == row.id, EventRecord.content_snippet == row.content_snippet,
        ).values(content_snippet=json.dumps({"token": self._owner_token,
                                            "expires": self._lease_expires})))

    async def _check_owner(self):
        async with self.ledger._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await self._fence(session)
            await session.commit()

    async def _intents(self):
        async with self.ledger._db.session() as session:
            rows = await session.scalars(select(EventRecord).where(
                EventRecord.source == "v2-crypto", EventRecord.event_type == "order_intent"
            ).order_by(EventRecord.id))
            return {r.headline: r for r in rows}

    async def _save(self, row, data, *, complete=False):
        """Compare-and-set the exact snapshot; a loser must re-read and decide."""
        if complete and (data.get("status") != "not_accepted" or "booking" in data):
            data["reserved_cash"] = 0
        content = json.dumps(data)
        async with self.ledger._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await self._fence(session)
            changed = await session.execute(update(EventRecord).where(
                EventRecord.id == row.id, EventRecord.content_snippet == row.content_snippet,
                EventRecord.acted_on == row.acted_on,
            ).values(content_snippet=content, acted_on=complete))
            if not changed.rowcount:
                stored = await session.get(EventRecord, row.id)
                if stored is None:
                    raise failure("Crypto intent disappeared", "order_unclear")
                row.content_snippet, row.acted_on = stored.content_snippet, stored.acted_on
                await session.commit()
                return False
            await session.commit()
        row.content_snippet, row.acted_on = content, complete
        return True

    async def reserved_cash(self):
        return await read_reserved_cash(self.ledger)

    async def _refresh_reservations(self, intents, now):
        cutoff = now.astimezone(UTC) - timedelta(days=7)
        for row in intents.values():
            data = json.loads(row.content_snippet)
            reserved = _reservation(row, data)
            if not reserved:
                continue
            retired_at = data.get("retired_at") or data.get("submission_attempted_at") or data.get("at")
            expired = (row.acted_on and data.get("status") == "not_accepted"
                       and not data.get("accepted_order_id") and not data.get("accepted_snapshot_unknown")
                       and not self.broker.submission_in_flight(row.headline)
                       and retired_at is not None
                       and datetime.fromisoformat(retired_at).astimezone(UTC) < cutoff)
            if expired:
                data.update(reserved_cash=0, reservation_expired_at=now.isoformat())
            elif "reserved_cash" not in data:
                data["reserved_cash"] = float(reserved)
            else:
                continue
            if await self._save(row, data, complete=row.acted_on) is False:
                raise failure("Crypto reservation changed during recovery", "order_unclear")
            if expired:
                logger.info("Crypto cash reservation expired after 7 days without an order: %s", row.headline)

    def _increment(self, data):
        asset = self.broker.known_assets.get(data["symbol"])
        return data.get("min_trade_increment") or (asset.min_trade_increment if asset else None)

    def _validate(self, row, result):
        data = json.loads(row.content_snippet)
        increment = self._increment(data)
        notional = data.get("notional") if data["side"] == "buy" else None
        if notional is not None:
            size_valid = (result.notional is not None and math.isfinite(result.notional)
                          and money_difference(result.notional, notional) == 0)
        else:  # Existing quantity intents still recover, but are never resubmitted.
            size_valid = (increment is not None and math.isfinite(result.quantity)
                          and math.isfinite(result.filled_quantity)
                          and compare_quantity(result.quantity, data["quantity"], increment) == 0
                          and compare_quantity(result.filled_quantity, data["quantity"], increment) <= 0)
        if (result.client_order_id != row.headline or result.symbol != data["symbol"]
                or result.side != data["side"] or not result.order_id
                or not size_valid
                or not math.isfinite(result.filled_quantity) or result.filled_quantity < 0
                or (result.filled_quantity and (not math.isfinite(result.filled_price)
                                                or result.filled_price <= 0))):
            raise failure("Crypto order identity or fill is unclear", "order_unclear")

    async def _foreign_guard(self, intents):
        foreign = []
        for order in await self.broker.open_orders():
            row = intents.get(order.client_order_id)
            if row is None or row.acted_on:
                foreign.append(order.symbol)
                continue
            try:
                self._validate(row, order)
            except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
                foreign.append(order.symbol)
                continue
            data = json.loads(row.content_snippet)
            if not data.get("accepted_order_id"):
                data["accepted_order_id"] = order.order_id
                if await self._save(row, data) is False:
                    raise failure("Crypto open-order intent changed during recovery", "order_unclear")
        if foreign:
            raise failure("Unexpected open orders in crypto account", "mismatch",
                          foreign_orders=sorted(set(foreign)))

    async def prepare(self, now):
        async with self.ownership():
            await self._prepare(now)

    async def _prepare(self, now):
        """Recover only while owned; never submit an old day's intent."""
        self.fills.clear()
        self.unfilled.clear()
        self.problems.clear()
        self.blocked_symbols.clear()
        self.pending.clear()
        intents = await self._intents()
        await self._refresh_reservations(intents, now)
        await self._reopen_retired(intents, now)
        for row in intents.values():
            if not row.acted_on:
                await self.broker.asset(json.loads(row.content_snippet)["symbol"])
        await self._foreign_guard(intents)  # Never cancel while foreign orders exist.
        for row in intents.values():
            data = json.loads(row.content_snippet)
            if data.get("booking_problem"):
                self._problem(row, data["booking_problem"])
            if row.acted_on:
                continue
            try:
                await self._recover(row)
            except BrokerUnavailableError as exc:
                if exc.cause_code != "refused":
                    raise
                self.blocked_symbols.add(data["symbol"])
        await self.reconcile()

    async def _reopen_retired(self, intents, now):
        """Absence unblocks trading; recent contrary broker evidence overrides it."""
        cutoff = now.astimezone(UTC) - timedelta(days=7)
        candidates = []
        for row in intents.values():
            data = json.loads(row.content_snippet)
            if not row.acted_on or data.get("status") not in {"not_accepted", "rejected"}:
                continue
            retired_at = data.get("retired_at") or data.get("submission_attempted_at") or data.get("at")
            if retired_at is None or datetime.fromisoformat(retired_at).astimezone(UTC) >= cutoff:
                candidates.append(row)
        # Rotate bounded batches so a large recent history cannot starve later IDs.
        candidates.sort(key=lambda row: (row.id <= self._retired_cursor, row.id))
        for row in candidates[:100]:
            self._retired_cursor = row.id
            try:
                result = await self.broker.lookup(row.headline)
            except BrokerUnavailableError:
                continue
            if result is None:
                continue
            data = json.loads(row.content_snippet)
            await self.broker.asset(data["symbol"])
            self._validate(row, result)
            data.update(status="reopened", submission_attempted=True,
                        accepted_order_id=result.order_id, reopened_after_retirement=True)
            for key in ("retired_at", "reason", "status_code"):
                data.pop(key, None)
            if await self._save(row, data) is False:
                raise failure("Crypto retired intent changed during recovery", "order_unclear")

    async def _recover(self, row):
        while not row.acted_on:
            data = json.loads(row.content_snippet)
            if "booking" in data:
                return await self._book(row, data)
            try:
                result = await self.broker.lookup(row.headline)
            except BrokerUnavailableError:
                if not data.get("submission_attempted"):
                    raise
                self._pending(row, data)
                return None
            if result is None:
                if data.get("submission_attempted"):
                    return await self._missing(row, data)
                # CAS proves submission_attempted is STILL false in the database.
                data["status"] = "not_submitted"
                if await self._save(row, data, complete=True) is False:
                    continue
                return None
            return await self._finish(row, result)

    def _unfilled(self, row, data, status, reason):
        self.unfilled[:] = [f for f in self.unfilled if f["client_order_id"] != row.headline]
        self.unfilled.append({"client_order_id": row.headline, "symbol": data["symbol"],
                              "side": data["side"], "quantity": data["quantity"],
                              "status": status, "reason": reason})

    def _pending(self, row, data):
        self.pending[row.headline] = data["symbol"]
        self.blocked_symbols.add(data["symbol"])
        self._unfilled(row, data, "unresolved", "Crypto submission still needs recovery")

    async def _retire(self, row, data, status, reason, **details):
        if (self.broker.submission_in_flight(row.headline)
                or status == "rejected" and data.get("submission_ambiguous")):
            self._pending(row, data)
            return None
        data.update(status=status, reason=reason, submission_attempted=False,
                    retired_at=self.clock().isoformat(), **details)
        if await self._save(row, data, complete=True) is False:
            return await self._recover(row)
        self.pending.pop(row.headline, None)
        self.blocked_symbols.discard(data["symbol"])
        self._absence_windows.pop(row.headline, None)
        self._unfilled(row, data, status, reason)
        return None

    async def _missing(self, row, data):
        """Count only successful post-attempt absence observations, spaced apart."""
        if (data.get("accepted_order_id") or data.get("accepted_snapshot_unknown")
                or self.broker.submission_in_flight(row.headline)):
            self._pending(row, data)
            return None  # A once-observed real order always needs terminal recovery.
        now = self.clock().astimezone(UTC)
        # Old intents lack a trustworthy attempt timestamp. Start their evidence
        # window now rather than declaring an old submission absent immediately.
        attempted_at = data.setdefault("submission_attempted_at", now.isoformat())
        started_at = data.get("not_found_window_started_at", attempted_at)
        attempted = datetime.fromisoformat(started_at).astimezone(UTC)
        observations = data.setdefault("not_found_lookup_times", [])
        monotonic = self.monotonic_clock()
        window = self._absence_windows.get(row.headline)
        previous = (window["wall"] if window is not None else datetime.fromisoformat(
            data.get("not_found_last_observed_at") or (observations[-1] if observations else started_at)))
        jump = (now - previous).total_seconds()
        if jump < 0 or jump > 86400:
            # A wall-clock discontinuity is not evidence of ten minutes' absence.
            data["not_found_window_started_at"] = now.isoformat()
            data["not_found_lookup_times"] = observations = []
            attempted, window = now, None
        if window is None:
            last_age = ((now - datetime.fromisoformat(observations[-1])).total_seconds()
                        if observations else None)
            window = {"started": monotonic, "age": max(0, (now - attempted).total_seconds()),
                      "last": monotonic - last_age if last_age is not None else None}
            self._absence_windows[row.headline] = window
        window["wall"] = now
        data["not_found_last_observed_at"] = now.isoformat()
        if window["last"] is None or monotonic - window["last"] >= 60:
            observations.append(now.isoformat())
            data["not_found_lookup_times"] = observations = observations[-3:]
            window["last"] = monotonic
        if window["age"] + monotonic - window["started"] >= 600 and len(observations) >= 3:
            return await self._retire(row, data, "not_accepted",
                                      "Not accepted: no broker order after 10 minutes and 3 spaced lookups")
        if await self._save(row, data) is False:
            return await self._recover(row)
        self._pending(row, data)
        return None

    async def reconcile(self):
        async with self.ownership():
            checked_at = self.clock().astimezone(UTC)
            result = {"ok": None, "checked_at": checked_at.isoformat(), "differences": []}
            try:
                await self._reconcile()
                result["ok"] = None if self.blocked_symbols else True
            except BrokerUnavailableError as exc:
                if exc.cause_code == "mismatch" and exc.details.get("mismatches"):
                    result["ok"] = False
                    result["differences"] = [
                        {"symbol": row["symbol"], "recorded": row["recorded"], "account": row["alpaca"]}
                        for row in exc.details.get("mismatches", [])]
                raise
            finally:
                # Keep this beside the sleeve's state events, independently of a
                # daily claim: a failed check must survive a restart as well.
                async with self.ledger._db.session() as session:
                    await session.execute(text("BEGIN IMMEDIATE"))
                    await self._fence(session)
                    session.add(EventRecord(source="v2-crypto", event_type="account_reconciliation",
                                            headline="crypto", content_snippet=json.dumps(result),
                                            acted_on=True, created_at=checked_at))
                    await session.commit()

    async def _reconcile(self):
        recorded = {p.symbol: p.quantity for p in await self.ledger.positions("crypto")}
        actual = {}
        mismatches = []
        for pos in await self.broker.positions():
            if not pos.is_crypto:
                mismatches.append({"symbol": pos.symbol, "recorded": 0, "alpaca": pos.quantity})
                continue
            actual[pos.symbol] = actual.get(pos.symbol, 0) + pos.quantity
        for symbol in sorted(recorded.keys() | actual.keys()):
            if symbol in self.blocked_symbols:
                continue  # A verified real fill needs booking; other coins can exit.
            asset = await self.broker.asset(symbol)
            expected, found = recorded.get(symbol, 0), actual.get(symbol, 0)
            difference = abs(quantity_difference(expected, found, asset.min_trade_increment))
            if ((compare_quantity(expected, 0, asset.min_trade_increment) == 0
                 and compare_quantity(found, 0, asset.min_trade_increment) > 0)
                    or compare_quantity(difference, asset.min_trade_increment, asset.min_trade_increment) > 0):
                mismatches.append({"symbol": symbol, "recorded": expected, "alpaca": found})
        if mismatches or not self.blocked_symbols:
            # Unbooked fills leave part of the account unchecked, not verified.
            await record_reconciliation(self.ledger._db, source="v2-crypto", account="crypto",
                                        ok=not mismatches, now=self.clock(),
                                        symbols=(item["symbol"] for item in mismatches))
        if mismatches:
            description = "; ".join(f"{p['symbol']}: ledger {p['recorded']:g}, broker {p['alpaca']:g}"
                                    for p in mismatches)
            raise failure(description, "mismatch", mismatches=mismatches)

    async def execute(self, symbol, side, quantity, price, now, seq, order_guard=None, *,
                      notional=None, send_guard=None):
        async with self.ownership():
            return await self._execute(symbol, side, quantity, price, now, seq, order_guard,
                                       notional=notional, send_guard=send_guard)

    async def _execute(self, symbol, side, quantity, price, now, seq, order_guard=None, *,
                       notional=None, send_guard=None):
        if side not in ("buy", "sell") or not all(math.isfinite(v) and v > 0 for v in (quantity, price)):
            raise ValueError("Invalid crypto order")
        coid = make_client_order_id("crypto", symbol.split("/")[0], now.strftime("%Y%m%d"), seq)
        intents = await self._intents()
        await self._refresh_reservations(intents, now)
        for intent in intents.values():
            prior = json.loads(intent.content_snippet)
            if prior.get("booking_problem"):
                self._problem(intent, prior["booking_problem"])
                if not intent.acted_on and self._meaningful_problem(prior["booking_problem"]):
                    self.blocked_symbols.add(prior["symbol"])
            if not intent.acted_on and prior.get("submission_attempted") and "booking" not in prior:
                self._pending(intent, prior)
        if symbol in self.blocked_symbols or side == "buy" and (self.problems or self.pending):
            return None
        row = intents.get(coid)
        if row is not None and row.acted_on:
            return None
        if any(not r.acted_on and r.headline != coid and not (
                side == "sell" and (json.loads(r.content_snippet).get("booking_problem")
                                    or json.loads(r.content_snippet).get("submission_attempted"))
                and json.loads(r.content_snippet)["symbol"] != symbol) for r in intents.values()):
            raise failure("An earlier crypto order still needs recovery", "order_unclear")
        await self._foreign_guard(intents)
        if row is None:
            await self.reconcile()
            asset = await self.broker.asset(symbol)
            if side == "buy" and symbol not in self.broker.buy_assets:
                return None
            before = sum(p.quantity for p in await self.broker.positions()
                         if p.is_crypto and p.symbol == symbol)
            held = {p.symbol: p for p in await self.ledger.positions("crypto")}
            if side == "buy":
                cash = await self.ledger.cash("crypto")
                budget = decimal(quantity) * decimal(price) if notional is None else notional
                if not math.isfinite(budget) or budget <= 0:
                    raise ValueError("Invalid crypto notional")
                notional = buy_notional(budget, cash, self.cost_bps, await self.reserved_cash())
                price = await self.broker.reference_price(symbol, "buy")
                if price is None or money_difference(notional, max(
                        decimal(1), decimal("1.02") * decimal(asset.min_order_size) * decimal(price))) < 0:
                    return None
                quantity = notional / price
            else:
                quantity = min(quantity, before, held[symbol].quantity if symbol in held else 0)
                quantity = self.broker.round_quantity(symbol, quantity)
                if quantity <= 0 or compare_quantity(quantity, asset.min_order_size, asset.min_trade_increment) < 0:
                    return None
            data = {"symbol": symbol, "side": side, "quantity": quantity,
                    "position_before": before, "cost_bps": self.cost_bps,
                    "min_order_size": asset.min_order_size, "min_trade_increment": asset.min_trade_increment,
                    "at": now.isoformat()}
            if side == "buy":
                data.update(notional=notional, reference_price=price)
            if side == "sell" and symbol in held:
                data["avg_cost"] = held[symbol].avg_cost
            row = EventRecord(source="v2-crypto", event_type="order_intent", headline=coid,
                              content_snippet=json.dumps(data), acted_on=False)
            async with self.ledger._db.session() as session:
                await session.execute(text("BEGIN IMMEDIATE"))
                await self._fence(session)
                session.add(row)
                await session.commit()
        data = json.loads(row.content_snippet)
        if data["symbol"] != symbol or data["side"] != side:
            raise failure("Crypto order ID was reused", "order_unclear")
        if "booking" in data:
            return await self._book(row, data)
        result = await self.broker.lookup(coid)
        if result is None:
            if data.get("submission_attempted"):
                return await self._missing(row, data)
            if side == "buy" and data.get("notional") is None:
                data["status"] = "not_submitted"
                if await self._save(row, data, complete=True) is False:
                    return await self._recover(row)
                return None
            if order_guard is not None:
                allowed = await call(order_guard)
                if allowed is False:
                    data.update(status="not_submitted", submission_attempted=False)
                    if await self._save(row, data, complete=True) is False:
                        return await self._recover(row)
                    return None
            data.update(submission_attempted=True, submission_attempted_at=self.clock().isoformat())
            if side == "buy":
                data["reserved_cash"] = float(buy_reservation(data["notional"], data["cost_bps"]))
            if await self._save(row, data) is False:
                return await self._recover(row)
            if order_guard is not None and await call(order_guard) is False:
                # This owner has not submitted. Retire the just-written attempt,
                # rather than leaving restart recovery with an ambiguous order.
                data.update(status="not_submitted", submission_attempted=False)
                if await self._save(row, data, complete=True) is False:
                    return await self._recover(row)
                return None
            if self._lease_expires <= time.time():
                raise failure("Crypto execution ownership expired before submission", "order_unclear")
            self._absence_windows[coid] = {"started": self.monotonic_clock(), "age": 0,
                                           "last": None, "wall": self.clock().astimezone(UTC)}
            try:
                result = await self.broker.submit(symbol, side, data["quantity"], coid,
                                                  notional=data.get("notional"), send_guard=send_guard)
            except asyncio.CancelledError:
                data["submission_ambiguous"] = True
                await self._save(row, data)
                raise
            except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
                data["submission_ambiguous"] = True
                if await self._save(row, data) is False:
                    return await self._recover(row)
                try:
                    result = await self.broker.lookup(coid)
                except BrokerUnavailableError:
                    self._pending(row, data)
                    return None
                if result is None:
                    return await self._missing(row, data)
            if isinstance(result, SubmissionAcceptedUnknown):
                data["accepted_snapshot_unknown"] = True
                if await self._save(row, data) is False:
                    return await self._recover(row)
                return await self._recover(row)
            if isinstance(result, SubmissionRejected):
                if data.get("submission_ambiguous"):
                    return await self._recover(row)
                return await self._retire(row, data, "rejected", result.reason,
                                          status_code=result.status_code)
            if result is None:
                # The worker checked live state and definitively did not call the SDK.
                data.update(status="not_submitted", submission_attempted=False)
                if await self._save(row, data, complete=True) is False:
                    return await self._recover(row)
                self._absence_windows.pop(coid, None)
                return None
        return await self._finish(row, result)

    async def _finish(self, row, result):
        self._validate(row, result)
        data = json.loads(row.content_snippet)
        if not data.get("accepted_order_id"):
            data["accepted_order_id"] = result.order_id
            if await self._save(row, data) is False:
                return await self._recover(row)
        deadline = asyncio.get_running_loop().time() + self.wait_seconds
        while result.status not in TERMINAL and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(min(self.poll_seconds, max(0, deadline - asyncio.get_running_loop().time())))
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                observed = await asyncio.wait_for(self.broker.lookup(row.headline), remaining)
            except (TimeoutError, BrokerUnavailableError):
                break
            result = observed
            if result is None:
                raise failure("Crypto order disappeared", "order_unclear")
            self._validate(row, result)
        if result.status not in TERMINAL:
            await self._check_owner()
            await self._foreign_guard(await self._intents())
            try:
                await self.broker.cancel(result.order_id)
            except Exception:  # noqa: BLE001, S110 -- confirm cancellation through lookup
                pass  # Only a subsequent terminal snapshot confirms cancellation.
            deadline = asyncio.get_running_loop().time() + self.cancel_seconds
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                try:
                    result = await asyncio.wait_for(self.broker.lookup(row.headline), max(0, remaining))
                except TimeoutError:
                    raise failure("Crypto cancellation is unconfirmed", "order_unclear") from None
                if result is None:
                    raise failure("Cancelled crypto order disappeared", "order_unclear")
                self._validate(row, result)
                if result.status in TERMINAL:
                    break
                if asyncio.get_running_loop().time() >= deadline:
                    raise failure("Crypto cancellation is unconfirmed", "order_unclear")
                await asyncio.sleep(self.poll_seconds)
        data = json.loads(row.content_snippet)
        increment = self._increment(data)
        filled, price = result.filled_quantity, result.filled_price
        booking_qty, fees = filled, filled * price * data["cost_bps"] / 10000
        if filled and data["side"] == "buy":
            if data.get("reopened_after_retirement"):
                if any(other.headline != row.headline and not other.acted_on
                       and json.loads(other.content_snippet)["symbol"] == data["symbol"]
                       for other in (await self._intents()).values()):
                    self._pending(row, data)
                    return None  # Other unsettled fills prevent fee attribution.
                data["position_before"] = sum(p.quantity for p in await self.ledger.positions("crypto")
                                               if p.symbol == data["symbol"])
            after = sum(p.quantity for p in await self.broker.positions()
                        if p.is_crypto and p.symbol == data["symbol"])
            received = after - data["position_before"]
            difference = compare_quantity(received, filled, increment)
            if compare_quantity(received, 0, increment) <= 0 or difference > 0:
                raise failure("Crypto received quantity is unclear", "order_unclear")
            if difference < 0:
                booking_qty, fees = received, (filled - received) * price
        if filled and data["side"] == "sell":
            held = next((p.quantity for p in await self.ledger.positions("crypto")
                         if p.symbol == data["symbol"]), 0)
            if compare_quantity(held, filled, increment) < 0:
                raise failure("Crypto sale exceeds the recorded holding", "order_unclear")
        remaining_notional = None
        if data.get("notional") is not None:
            remaining_notional = (0 if result.status == OrderStatus.FILLED else float(
                max(decimal(0), money_difference(data["notional"], decimal(filled) * decimal(price)))))
            remaining = remaining_notional / data["reference_price"]
        else:
            remaining = float(max(0, quantity_difference(data["quantity"], filled, increment)))
        if compare_quantity(remaining, 0, increment) <= 0:
            remaining = 0
        data["booking"] = {"quantity": booking_qty, "price": price, "fees": fees,
                           "at": result.timestamp.isoformat(), "filled_quantity": filled,
                           "unfilled_quantity": remaining, "status": str(result.status)}
        if remaining_notional is not None:
            data["booking"]["unfilled_notional"] = remaining_notional
        # Persist fee attribution and dust before ledger mutation, so replay is identical.
        if await self._save(row, data) is False:
            return await self._recover(row)
        return await self._book(row, data)

    def _problem(self, row, problem):
        self.problems[:] = [p for p in self.problems if p["client_order_id"] != row.headline]
        if self._meaningful_problem(problem):
            self.problems.append({"client_order_id": row.headline, **problem})

    @staticmethod
    def _meaningful_problem(problem):
        return "fee_shortfall" not in problem or money_difference(problem["fee_shortfall"], 0) > 0

    async def _book(self, row, data):
        await self._check_owner()
        booking = data["booking"]
        increment = self._increment(data)
        if booking["quantity"] and data["side"] == "buy":
            # A crash can leave either an unbooked snapshot or an already-booked
            # fill. Only the outstanding amount may consume current cash.
            async with self.ledger._db.session() as session:
                previous = list(await session.scalars(select(SleeveTransaction).where(
                    SleeveTransaction.client_order_id == row.headline,
                )))
            booked = max((p.filled_qty_total for p in previous), default=0)
            if compare_quantity(booked, booking["quantity"], increment) < 0:
                cash = await self.ledger.cash("crypto")
                gross = booking["quantity"] * booking["price"] - math.fsum(p.quantity * p.price for p in previous)
                affordable_fee = math.fsum(p.fees for p in previous) + max(0, cash - gross)
                shortfall = decimal(booking["fees"]) - decimal(affordable_fee)
                if shortfall > 0:
                    booking["fees"] = affordable_fee
                    if money_difference(shortfall, 0) > 0:
                        booking["fee_shortfall"] = booking.get("fee_shortfall", 0) + float(shortfall)
                        data["booking_problem"] = {"symbol": data["symbol"],
                                                   "fee_shortfall": booking["fee_shortfall"],
                                                   "reason": "Crypto buy fee reduced to fit ledger cash"}
                    if await self._save(row, data) is False:
                        return await self._recover(row)
        if data.get("booking_problem"):
            self._problem(row, data["booking_problem"])
        fill = None
        if booking["quantity"]:
            try:
                await self.ledger.record_fill(
                    "crypto", data["symbol"], data["side"], booking["quantity"],
                    booking["price"], booking["fees"], row.headline,
                    datetime.fromisoformat(booking["at"]), _ownership_guard=self._fence,
                    _quantity_increment=increment)
            except ValueError:
                data["booking_problem"] = {"symbol": data["symbol"],
                                           "reason": "Crypto ledger refused a real fill"}
                if await self._save(row, data) is False:
                    return await self._recover(row)
                self._problem(row, data["booking_problem"])
                self.blocked_symbols.add(data["symbol"])
                raise failure("Crypto ledger refused a real fill; new buys are blocked", "refused") from None
            fill = {"symbol": data["symbol"], "side": data["side"],
                    "client_order_id": row.headline, **booking}
            if data["side"] == "sell" and "avg_cost" in data:
                fill["avg_cost"] = data["avg_cost"]
            self.fills[:] = [f for f in self.fills if f["client_order_id"] != row.headline]
            self.fills.append(fill)
        if booking["unfilled_quantity"]:
            remainder = {"symbol": data["symbol"], "side": data["side"],
                         "client_order_id": row.headline, "quantity": booking["unfilled_quantity"],
                         "status": booking["status"], "reason": "Unfilled remainder cancelled"}
            self.unfilled[:] = [f for f in self.unfilled if f["client_order_id"] != row.headline]
            self.unfilled.append(remainder)
        if await self._save(row, data, complete=True) is False:
            return await self._recover(row)
        self.pending.pop(row.headline, None)
        self.blocked_symbols.discard(data["symbol"])
        self._absence_windows.pop(row.headline, None)
        return fill
