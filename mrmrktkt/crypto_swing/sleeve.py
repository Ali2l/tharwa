"""Durable daily crypto execution, retrying only explicitly aborted, fill-free runs.

A retry uses the same closed daily signal bar, but fills at the current price at
retry time, later than the next-open fill used by the study.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select, text

from mrmrktkt.analysis.ut_bot import compute_ut_bot
from mrmrktkt.core.config import V2Config
from mrmrktkt.crypto_swing.amounts import buy_notional
from mrmrktkt.crypto_swing.market import SKIP_CATEGORIES, BinancePublic, with_cause
from mrmrktkt.crypto_swing.positions import is_dust
from mrmrktkt.crypto_swing.rules import (
    decide,
    drop_unclosed,
    flip_signal,
    slot_quantity,
    utc,
    valid_candles,
)
from mrmrktkt.dashboard import messages as m
from mrmrktkt.sleeves.execution import call
from mrmrktkt.sleeves.ledger import SleeveLedger, make_client_order_id, sleeve_control
from mrmrktkt.sleeves.monitor import SleeveMonitor
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import EventRecord, SleeveDaily, SleeveTransaction

logger = logging.getLogger(__name__)


def validate_mode(mode: str) -> None:
    if mode == "live":
        raise NotImplementedError("Crypto swing live trading is not implemented; use mode='paper'")
    if mode not in ("paper", "alpaca_paper"):
        raise ValueError("Crypto swing supports mode='paper' or mode='alpaca_paper'")


@dataclass
class SwingReport:
    date: str
    ran: bool = False
    attempts: int = 0
    sells: list[dict] = field(default_factory=list)
    buys: list[dict] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    universe_skipped: dict = field(default_factory=lambda: {"count": 0, "examples": {}})
    universe_warnings: list[str] = field(default_factory=list)
    aborted_reason: str | None = None
    cause_code: str | None = None
    cause_details: dict = field(default_factory=dict)
    unfilled: list[dict] = field(default_factory=list)
    reserved_cash: float = 0
    dust_valuation_basis: dict[str, str] = field(default_factory=dict)


class CryptoSwingSleeve:
    def __init__(self, cfg: V2Config, ledger: SleeveLedger, market: BinancePublic,
                 db: Database, notify=None, *, notifications=None, stock_broker=None,
                 broker=None) -> None:
        validate_mode(cfg.crypto_swing.mode)
        self.cfg, self.ledger, self.market, self.db, self.notify = cfg, ledger, market, db, notify
        self.notifications = notifications
        self.stock_broker, self.broker = stock_broker, broker
        self._executor = None
        self._assets = {}
        self.monitor = SleeveMonitor(ledger, None, None, cfg, notify, crypto_market=market,
                                     notifications=notifications)
        self._notice_tasks: set[asyncio.Task] = set()
        self.orders_allowed = lambda: True
        self.running = lambda: True
        self._lock = asyncio.Lock()
        self._coin_list_notice_lock = asyncio.Lock()

    @property
    def position_assets(self):
        """Read retained size limits locally, including before the first run after restart."""
        if self.cfg.crypto_swing.mode != "alpaca_paper":
            return {}
        if self.broker is None:
            cache_dir = getattr(self.market, "cache_dir", None)
            if cache_dir is None:
                return {}
            from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker

            self.broker = AlpacaCryptoBroker(cache_dir)
        read_cache = getattr(self.broker, "_read_cache", None)
        if read_cache is not None:
            read_cache()
        return getattr(self.broker, "known_assets", {})

    def holdings(self, positions):
        """Keep dust in accounting while excluding it from trading and holding counts."""
        assets = self.position_assets
        return [position for position in positions if not is_dust(
            position.symbol, position.quantity, mode=self.cfg.crypto_swing.mode, assets=assets)]

    async def _send(self, message):
        if not message.html:
            return
        if self.notifications is not None:
            return await self.notifications.send(message)
        elif self.notify:
            return await call(self.notify, message)

    def _publish_later(self, now, report, state, recorded_fills):
        # Only immutable copies cross into the notification task. No message-only
        # database read, template, or transport can block the trading loop.
        try:
            if self.notifications is None and self.notify is None:
                return
            if len(self._notice_tasks) >= 8:
                logger.error("Crypto notification work queue full")
                return
            metadata = {
                "build": copy.deepcopy(getattr(self.market, "universe_build", None)),
                "warnings": list(getattr(self.market, "universe_warning_pairs", [])),
                "fixed_list": copy.deepcopy(state.get("fixed_coin_list")),
                "entry_mode": "fixed_list" if self.cfg.crypto_swing.coins else "top_coins",
                "max_coins": self.cfg.crypto_swing.max_positions,
            }
            task = asyncio.create_task(self._publish_safely(
                now, copy.deepcopy(report), copy.deepcopy(state), recorded_fills, metadata))
            self._notice_tasks.add(task)
            task.add_done_callback(self._notice_tasks.discard)
        except Exception:
            logger.exception("Could not schedule Crypto notification")

    async def flush_notifications(self):
        """Drain message work for tests and an orderly shutdown, never for a trade."""
        if self._notice_tasks:
            await asyncio.gather(*tuple(self._notice_tasks), return_exceptions=True)

    async def _publish_safely(self, now, report, state, recorded_fills, metadata):
        try:
            await asyncio.wait_for(self._publish(now, report, state, recorded_fills, metadata), 5)
        except Exception:
            logger.exception("Crypto notification facts or template failed")

    async def _publish(self, now, report, state, recorded_fills, metadata):
        key = "problem:crypto:run"
        # Message data is read only after the existing trading commit. Failure
        # here suppresses an optional fact; it cannot turn success into an abort.
        held = getattr(report, "_held_symbols", None)
        positions = set(held or ())
        effective_fills = recorded_fills or ([dict(fill, side="sell") for fill in report.sells]
                                             + [dict(fill, side="buy") for fill in report.buys])
        for fill in effective_fills:
            if fill["side"] == "buy":
                positions.add(fill["symbol"])
            else:
                positions.discard(fill["symbol"])
        # A partial sale does not remove a holding or free its slot.
        if hasattr(report, "_remaining_symbols"):
            positions = set(report._remaining_symbols)
        daily, transactions = None, []
        try:
            async with self.db.session() as session:
                daily = await session.get(SleeveDaily, ("crypto", report.date))
                transactions = list(await session.scalars(select(SleeveTransaction).where(
                    SleeveTransaction.sleeve == "crypto", SleeveTransaction.at <= now,
                ).order_by(SleeveTransaction.at, SleeveTransaction.id)))
        except Exception:
            logger.exception("Crypto receipt details could not be read")
        if self.notifications is not None:
            if report.aborted_reason:
                await self.notifications.report(key, report.cause_code or "unknown", {
                    "domain": "crypto", "raw_text": report.aborted_reason,
                    "coins_held": len(positions) if held is not None else None,
                    **report.cause_details,
                })
            else:
                await self.notifications.clear(key)
        await self._publish_coin_list(now, metadata, positions)
        if self.notifications is not None:
            for position in set(state.get("missing", {})) | set(held or ()):
                missing = state.get("missing", {}).get(position, {})
                nights = missing.get("count", 0)
                prior_day = (now.date() - timedelta(days=1)).isoformat()
                await self.notifications.add_summary_line(
                    f"crypto:missing:{prior_day}:{position}", m.Message("", kind="fragment"))
                fragment = m.Message("", kind="fragment")
                if position in positions and nights == self.cfg.crypto_swing.missing_data_exit_days - 1:
                    fragment = replace(m.crypto_coin_data_missing(m.CryptoCoinDataMissingFacts(
                        coin=position, nights=nights, held=True)), metadata={"summary_once": True})
                await self.notifications.add_summary_line(
                    f"crypto:missing:{report.date}:{position}", fragment, priority=3)
        sales, purchases = [], []
        known_sales = {fill["symbol"]: fill for fill in report.sells}
        for fill in effective_fills:
            gross = fill["quantity"] * fill["price"]
            if fill["side"] == "buy":
                purchases.append(m.Purchase(symbol=fill["symbol"], amount=gross + fill["fees"]))
                continue
            original = known_sales.get(fill["symbol"], fill)
            basis, buy_fees, started = self._holding_before(transactions, fill, now)
            avg_cost = original.get("avg_cost", basis)
            cost = fill["quantity"] * avg_cost + buy_fees if avg_cost is not None else None
            proceeds = gross - fill["fees"]
            result = (m.Change(proceeds - cost, (proceeds / cost - 1) * 100)
                      if cost is not None and cost > 0 else None)
            sales.append(m.Sale(symbol=fill["symbol"], proceeds=proceeds, result=result,
                                cost=cost, days=(now.date() - started.date()).days if started else None,
                                missing_nights=original.get("missing_nights", 0)))
        if sales or purchases:
            await self._send(m.crypto_daily_run(m.CryptoDailyRunFacts(
                now=now, value=daily.value if daily else None,
                coins_held=len(positions) if held is not None else None, sales=tuple(sales), purchases=tuple(purchases),
                max_coins=metadata["max_coins"], entry_mode=metadata["entry_mode"],
                late_at=now if report.attempts > 1 else None,
                stopped=bool(report.aborted_reason), cause_code=report.cause_code or "unknown")))

    @staticmethod
    def _holding_before(transactions, fill, now):
        """Recover the current holding's age and unspent buy fees from its audit."""
        quantity, cost, fees, started = 0.0, 0.0, 0.0, None
        for row in transactions:
            if row.symbol != fill["symbol"]:
                continue
            if row.side == "sell" and utc(row.at) == now and (
                    row.client_order_id == fill.get("client_order_id")
                    or not fill.get("client_order_id")):
                break
            if row.side == "buy":
                if quantity <= 1e-12:
                    started = utc(row.at)
                quantity += row.quantity
                cost += row.quantity * row.price
                fees += row.fees
            elif row.side == "sell" and quantity > 0:
                fraction = max(0.0, 1 - row.quantity / quantity)
                quantity *= fraction
                cost *= fraction
                fees *= fraction
                if quantity <= 1e-12:
                    started = None
        if quantity <= 0:
            return None, 0.0, None
        return cost / quantity, fees * min(1.0, fill["quantity"] / quantity), started

    async def _publish_coin_list(self, now, metadata, positions):
        if metadata["entry_mode"] == "fixed_list":
            fixed = metadata["fixed_list"]
            if not fixed:
                return
            message = m.crypto_fixed_coin_list(m.CryptoFixedCoinListFacts(
                coins=tuple(fixed["coins"]), change_id=fixed["change_id"]))
            async with self._coin_list_notice_lock:
                if self.notifications is not None:
                    if self.notifications.delivery_state(message.key) != "sent":
                        # The notification service owns delivery retries and its
                        # durable sent marker. Enqueuing is not delivery success.
                        await self._send(message)
                else:
                    async with self.db.session() as session:
                        sent = await session.scalar(select(EventRecord.id).where(
                            EventRecord.source == "v2-crypto",
                            EventRecord.event_type == "fixed_coin_list_notice",
                            EventRecord.headline == fixed["change_id"],
                        ).limit(1))
                    if sent is None and await self._send(message) is not False:
                        async with self.db.session() as session:
                            session.add(EventRecord(
                                source="v2-crypto", event_type="fixed_coin_list_notice",
                                headline=fixed["change_id"], acted_on=True, created_at=now))
                            await session.commit()
            return
        build, excluded = metadata["build"], metadata["warnings"]
        month = date.fromisoformat(build["month"] + "-01") if build else now.date().replace(day=1)
        key = "crypto:coinlist:" + month.strftime("%Y-%m")
        status = self.notifications.delivery_state(key) if self.notifications is not None else None
        if build and status != "sent":
            previous_month = (month - timedelta(days=1)).strftime("%Y-%m")
            previous = self.notifications.sent_coin_list(previous_month) if self.notifications is not None else None
            if previous is None and hasattr(self.market, "_read"):
                prefix = "alpaca-" if self.cfg.crypto_swing.mode == "alpaca_paper" else ""
                cached = await asyncio.to_thread(self.market._read, f"universe-{prefix}{previous_month}.json")
                previous = cached.get("members") if cached else None
            message = m.crypto_monthly_coin_list(m.CryptoMonthlyCoinListFacts(
                month=month, members=tuple(build["members"]),
                previous_members=tuple(previous) if previous is not None else None,
                held=tuple(positions), excluded=tuple(excluded)))
            if message.html:
                message = replace(message, metadata={
                    "coinlist_month": build["month"], "coinlist_members": list(build["members"]),
                    "summary_once_keys": ([f"crypto:guard:{month:%Y-%m}:{pair}" for pair in excluded]
                                          if previous is not None else []),
                })
                await self._send(message)
                # The first-list template has no exclusion line. Preserve the
                # warning for the morning instead of silently dropping it.
                if previous is not None:
                    return
        if self.notifications is not None:
            for pair in excluded:
                await self.notifications.add_summary_line(
                    f"crypto:guard:{month:%Y-%m}:{pair}",
                    replace(m.crypto_universe_guard_warning(m.CryptoUniverseGuardWarningFacts(
                        coin=pair, month=month)), metadata={"summary_once": True}), priority=5)

    async def has_run(self, now: datetime) -> bool:
        async with self.db.session() as session:
            return await session.scalar(select(EventRecord.id).where(
                EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_run",
                EventRecord.headline == utc(now).date().isoformat(),
            ).limit(1)) is not None

    async def _has_fills(self, session, now):
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        # A ledger commit can succeed before its caller raises. Report lists alone
        # cannot prove that an aborted attempt was safe to repeat.
        return await session.scalar(select(SleeveTransaction.id).where(
            SleeveTransaction.sleeve == "crypto", SleeveTransaction.side.in_(("buy", "sell")),
            SleeveTransaction.quantity > 0, SleeveTransaction.at >= start,
            SleeveTransaction.at < start + timedelta(days=1),
        ).limit(1)) is not None

    async def _claim_data(self, session, row):
        if row.content_snippet != "claimed before fills":
            try:
                claim = json.loads(row.content_snippet)
                if (not isinstance(claim, dict) or type(claim.get("attempts")) is not int
                        or claim["attempts"] < 1 or type(claim.get("has_fills")) is not bool
                        or claim.get("status") not in ("running", "aborted", "completed")):
                    return None
                utc(datetime.fromisoformat(claim["last_attempt_at"]))
                return claim
            except (TypeError, ValueError, KeyError):
                return None
        # The old literal claim needs a completed report to establish its outcome.
        # Missing/unknown reports or in-flight claims stay blocked, never leased out.
        previous = await session.scalar(select(EventRecord).where(
            EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_report",
            EventRecord.headline == row.headline,
        ).order_by(EventRecord.id.desc()).limit(1))
        if previous is None:
            return None
        try:
            report = json.loads(previous.content_snippet)
            if (not isinstance(report, dict) or report.get("ran") is not True
                    or not isinstance(report.get("buys"), list)
                    or not isinstance(report.get("sells"), list)
                    or "aborted_reason" not in report):
                return None
            attempted_at = row.created_at or previous.created_at
            return {"attempts": 1, "last_attempt_at": utc(attempted_at).isoformat(),
                    "status": "aborted" if report["aborted_reason"] else "completed",
                    "has_fills": bool(report["buys"] or report["sells"])}
        except (TypeError, ValueError):
            return None

    async def _claim(self, now, *, recovered=False):
        day = now.date().isoformat()
        async with self.db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            row = await session.scalar(select(EventRecord).where(
                EventRecord.source == "v2-crypto", EventRecord.event_type == "daily_run",
                EventRecord.headline == day,
            ).limit(1))
            attempts = 0
            if row is not None:
                claim = await self._claim_data(session, row)
                if claim is None:
                    return None
                if await self._has_fills(session, now):
                    claim["has_fills"] = True
                row.content_snippet = json.dumps(claim)
                await session.flush()
                attempts = claim["attempts"]
                if recovered and claim.get("status") == "running":
                    # Finish recovered decisions without replaying them. Pending
                    # recovery still permits the run's exits of other coins below.
                    previous = await session.scalar(select(EventRecord.content_snippet).where(
                        EventRecord.source == "v2-crypto", EventRecord.event_type == "state",
                    ).order_by(EventRecord.id.desc()).limit(1))
                    state = json.loads(previous) if previous else {"missing": {}, "prices": {}}
                    claim["recovered_only"] = True
                    await session.commit()
                    return state, row.id, claim
                due = utc(datetime.fromisoformat(claim["last_attempt_at"])) + timedelta(
                    minutes=self.cfg.crypto_swing.retry_minutes)
                if (claim.get("status") != "aborted" or claim["has_fills"] or now < due
                        or attempts >= self.cfg.crypto_swing.max_attempts_per_day):
                    await session.commit()
                    return None
            previous = await session.scalar(select(EventRecord.content_snippet).where(
                EventRecord.source == "v2-crypto", EventRecord.event_type == "state",
            ).order_by(EventRecord.id.desc()).limit(1))
            state = json.loads(previous) if previous else {"missing": {}, "prices": {}}
            claim = {"attempts": attempts + 1, "last_attempt_at": now.isoformat(),
                     "status": "running", "has_fills": False}
            if row is None:
                row = EventRecord(source="v2-crypto", event_type="daily_run", headline=day,
                                  acted_on=True, created_at=now)
                session.add(row)
            row.content_snippet = json.dumps(claim)
            await session.commit()
            return state, row.id, claim

    async def value(self) -> float | None:
        try:
            positions = await self.ledger.positions("crypto")
            prices = await self.market.last_prices([p.symbol for p in positions]) if positions else {}
            if any(not _price(prices.get(p.symbol)) for p in positions):
                return None
            return await self.ledger.value("crypto", prices)
        except Exception:
            logger.warning("Crypto valuation unavailable", exc_info=True)
            return None

    async def reserved_cash(self) -> float:
        """Cash reserved for an unconfirmed order, including before restart recovery."""
        if self.cfg.crypto_swing.mode != "alpaca_paper":
            return 0
        from mrmrktkt.crypto_swing.execution import read_reserved_cash

        return await read_reserved_cash(self.ledger)

    async def account_summary(self):
        """Read the separate paper account without executing or recovering orders."""
        if self.cfg.crypto_swing.mode != "alpaca_paper":
            return None
        if self.broker is None:
            from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker

            self.broker = AlpacaCryptoBroker(self.market.cache_dir)
        return await self.broker.read_account_summary()

    async def run_daily(self, now: datetime) -> SwingReport:
        async with self._lock:
            if self.cfg.crypto_swing.mode != "alpaca_paper":
                return await self._run_daily_owned(now)
            from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker
            from mrmrktkt.crypto_swing.execution import CryptoExecutor
            from mrmrktkt.execution.base import BrokerUnavailableError

            if self.broker is None:
                self.broker = AlpacaCryptoBroker(self.market.cache_dir)
            self._executor = CryptoExecutor(self.broker, self.ledger, self.cfg.crypto_swing.cost_bps)
            try:
                async with self._executor.ownership():
                    return await self._run_daily_owned(now)
            except BrokerUnavailableError as exc:
                report = SwingReport(utc(now).date().isoformat(), aborted_reason=str(exc),
                                     cause_code=exc.cause_code, cause_details=exc.details,
                                     reserved_cash=await self.reserved_cash())
                self._publish_later(utc(now), report, {}, [])
                return report

    async def _run_daily_owned(self, now: datetime) -> SwingReport:
        now = utc(now)
        report = SwingReport(now.date().isoformat())
        if not self.cfg.enabled or not self.cfg.crypto_swing.enabled:
            report.aborted_reason = "Crypto swing sleeve disabled"
            report.cause_code = "off"
            return report
        if not await self.ledger.is_initialised():
            report.aborted_reason = "Sleeve ledger is not initialised"
            report.cause_code = "off"
            return report  # Initialisation may finish later today; do not poison its marker.
        prepared = False
        if self.cfg.crypto_swing.mode == "alpaca_paper":
            try:
                await self._prepare_alpaca(now, report)
                prepared = True
            except Exception as exc:  # noqa: BLE001 - never simulate after a broker failure
                report.aborted_reason = str(exc) or type(exc).__name__
                report.cause_code = getattr(exc, "cause_code", "alpaca")
                report.cause_details = getattr(exc, "details", {})
            self._capture_execution(report, include_problems=False)
            report.reserved_cash = await self.reserved_cash()
        claimed = await self._claim(now, recovered=prepared)
        if claimed is None:
            self._capture_execution(report)
            report.reserved_cash = await self.reserved_cash()
            if report.buys or report.sells or report.unfilled:
                # Recovery can finish an order whose daily claim was already
                # closed. Keep its receipt durable without replaying decisions.
                report.ran = True
                async with self.db.session() as session:
                    session.add(EventRecord(source="v2-crypto", event_type="daily_report",
                                            headline=report.date, content_snippet=json.dumps(asdict(report)),
                                            acted_on=True, created_at=now))
                    await session.commit()
            if report.aborted_reason or report.buys or report.sells:
                report._held_symbols = tuple(p.symbol for p in self.holdings(
                    await self.ledger.positions("crypto")))
                report._remaining_symbols = report._held_symbols
                self._publish_later(now, report, {}, [])
            return report
        state, claim_id, claim = claimed
        report.ran = True
        report.attempts = claim["attempts"]
        # This run owns fresh display metadata even when data fails before the scan.
        # Prior prices/missing counts remain necessary for safe exits and valuation.
        state["date"], state["universe"] = report.date, []
        try:
            if not report.aborted_reason and (not claim.get("recovered_only")
                                              or self._executor is not None and (
                                                  self._executor.problems or self._executor.pending)):
                await self._run(now, state, report)
            elif (not report.aborted_reason and claim.get("recovered_only")
                  and not claim["has_fills"]):
                # An interrupted fill-free run remains eligible for the normal
                # same-day retry window, with a new sequence range.
                report.aborted_reason = "Interrupted crypto run recovered"
                report.cause_code = "unknown"
        except asyncio.CancelledError:
            report.aborted_reason = "Crypto daily run cancelled"
            report.cause_code = "off"
            raise
        except Exception as exc:  # noqa: BLE001 - only fill-free aborts can later retry
            report.aborted_reason = str(exc) or type(exc).__name__
            report.cause_code = getattr(exc, "cause_code", "unknown")
            report.cause_details = getattr(exc, "details", {})
            logger.warning("Crypto daily run stopped: %s", exc)
        finally:
            self._capture_execution(report)
            report.reserved_cash = await self.reserved_cash()
            report._remaining_symbols = tuple(p.symbol for p in self.holdings(
                await self.ledger.positions("crypto")))
            recorded_fills = []
            async with self.db.session() as session:
                await session.execute(text("BEGIN IMMEDIATE"))
                claim["has_fills"] = bool(report.buys or report.sells) or await self._has_fills(session, now)
                claim["status"] = "aborted" if report.aborted_reason else "completed"
                if (report.aborted_reason or claim.get("recovered_only")) and claim["has_fills"]:
                    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
                    fills = await session.scalars(select(SleeveTransaction).where(
                        SleeveTransaction.sleeve == "crypto",
                        SleeveTransaction.side.in_(("buy", "sell")),
                        SleeveTransaction.quantity > 0, SleeveTransaction.at >= start,
                        SleeveTransaction.at < start + timedelta(days=1),
                    ).order_by(SleeveTransaction.id))
                    recorded_fills = [{"symbol": fill.symbol, "side": fill.side,
                                       "quantity": fill.quantity, "price": fill.price,
                                       "fees": fill.fees, "client_order_id": fill.client_order_id} for fill in fills]
                    if claim.get("recovered_only"):
                        reported = {fill["client_order_id"] for fill in report.buys + report.sells}
                        for fill in recorded_fills:
                            if fill["client_order_id"] not in reported:
                                (report.buys if fill["side"] == "buy" else report.sells).append(fill)
                row = await session.get(EventRecord, claim_id)
                row.content_snippet = json.dumps(claim)
                session.add(EventRecord(source="v2-crypto", event_type="state",
                                        headline=report.date, content_snippet=json.dumps(state),
                                        acted_on=True, created_at=now))
                session.add(EventRecord(source="v2-crypto", event_type="daily_report",
                                        headline=report.date, content_snippet=json.dumps(asdict(report)),
                                        acted_on=True, created_at=now))
                await session.commit()
            try:
                check_waiting = getattr(self.monitor, "check_comparison_waiting", None)
                queue_notice = getattr(self.monitor, "_queue_notice", None)
                if check_waiting is not None and queue_notice is not None:
                    queue_notice(check_waiting, "crypto", now.date())
            except Exception:
                logger.exception("Crypto comparison waiting check failed")
            self._publish_later(now, report, state, recorded_fills)
        return report

    async def _prepare_alpaca(self, now, report):
        from mrmrktkt.crypto_swing.alpaca import AlpacaCryptoBroker
        from mrmrktkt.crypto_swing.execution import CryptoExecutor

        if self.broker is None:
            self.broker = AlpacaCryptoBroker(self.market.cache_dir)
        if self._executor is None:
            self._executor = CryptoExecutor(self.broker, self.ledger, self.cfg.crypto_swing.cost_bps)
        await self.broker.ensure_account(self.stock_broker)
        self._assets = await self.broker.assets(now)
        await self._executor.prepare(now)

    def _capture_execution(self, report, *, include_problems=True):
        if self._executor is None:
            return
        recorded = {fill["client_order_id"] for fill in report.buys + report.sells}
        for fill in self._executor.fills:
            if fill["client_order_id"] not in recorded:
                (report.buys if fill["side"] == "buy" else report.sells).append(fill)
                recorded.add(fill["client_order_id"])
        report.unfilled = list(self._executor.unfilled)
        for item in report.unfilled:
            if item["status"] in {"rejected", "not_accepted", "unresolved"}:
                report.skipped[item["symbol"]] = item["reason"]
        incomplete = [item for item in report.unfilled if item["status"] not in {"rejected", "not_accepted"}]
        if include_problems and incomplete and not report.aborted_reason:
            report.aborted_reason = "Crypto orders were not completely filled"
            report.cause_code = "crypto_unfilled"
        if report.cause_code == "crypto_unfilled":
            report.cause_details.update(unfilled=report.unfilled,
                                        had_fills=bool(report.buys or report.sells))
        if include_problems and self._executor.problems:
            report.aborted_reason = "Crypto booking needs attention; new buys are blocked"
            report.cause_code = "refused"
            report.cause_details.update(booking_problems=list(self._executor.problems))
        elif include_problems and self._executor.pending:
            report.aborted_reason = "Crypto submission needs recovery; new buys are blocked"
            report.cause_code = "order_unclear"

    async def _execution_price(self, symbol, side):
        if self.cfg.crypto_swing.mode == "alpaca_paper":
            return await self.broker.reference_price(symbol, side)
        return (await self.market.last_prices([symbol])).get(symbol)

    async def _order_allowed(self, side):
        if side == "sell":
            return self._send_allowed(side)
        state = await self.ledger.state("crypto")
        # State reads can yield while an immediate pause or shutdown takes effect.
        return state == "active" and self._send_allowed(side)

    def _send_allowed(self, side):
        """Check the existing synchronous controls at the actual SDK call boundary."""
        if side == "sell":
            return self.running()
        control = getattr(self.ledger, "trading_control", None)
        return (not sleeve_control(self.ledger, "crypto").paused
                and (control is None or not control.is_paused("crypto") and not control.paused)
                and self.orders_allowed() and self.running())

    async def _execute(self, symbol, side, quantity, price, now, seq, *, notional=None):
        if self.cfg.crypto_swing.mode == "alpaca_paper":
            return await self._executor.execute(
                symbol, side, quantity, price, now, seq,
                order_guard=lambda: self._order_allowed(side),
                send_guard=lambda: self._send_allowed(side), notional=notional)
        return await self._fill(symbol, side, quantity, price, now, seq)

    async def _run(self, now, state, report):
        cfg = self.cfg.crypto_swing
        try:
            options = {"offered": set(self._assets)} if cfg.mode == "alpaca_paper" else {}
            universe = await self.market.universe(now, cfg, attempt=report.attempts, **options)
        finally:
            skipped = getattr(self.market, "universe_skipped", {})
            categories = getattr(self.market, "universe_skip_categories", {})
            report.universe_skipped = {"count": len(skipped),
                                      "examples": dict(list(skipped.items())[:5]),
                                      "categories": {category: sum(value == category for value in categories.values())
                                                     for category in SKIP_CATEGORIES}}
            report.universe_warnings = list(getattr(self.market, "universe_warnings", []))
        if not universe and cfg.mode != "alpaca_paper":
            raise with_cause(ValueError("Crypto universe unavailable; no trades"), "coin_list")
        if cfg.coins:
            universe = [coin + "/USDT" for coin in cfg.coins]
            fixed = state.get("fixed_coin_list")
            if not fixed or fixed["coins"] != cfg.coins:
                state["fixed_coin_list"] = {"coins": list(cfg.coins), "change_id": uuid4().hex}
        else:
            state.pop("fixed_coin_list", None)
        coin_list = {"mode": "fixed" if cfg.coins else "top_coins", "coins": list(cfg.coins)}
        previous = state.get("coin_list", {})
        if any(previous.get(key) != value for key, value in coin_list.items()):
            state["coin_list"] = {**coin_list, "effective_date": now.date().isoformat()}
        coin_list_problems = dict(skipped) if cfg.coins else {}
        if cfg.coins:
            report.skipped.update(skipped)
        state["universe"] = [
            {"pair": pair, "state": None, "days_since_flip": None,
             "volume_rank": None if cfg.coins else rank}
            for rank, pair in enumerate(universe, 1)
        ]
        coin_states = {row["pair"]: row for row in state["universe"]}
        all_positions = {p.symbol: p for p in await self.ledger.positions("crypto")}
        positions = {p.symbol: p for p in self.holdings(all_positions.values())}
        try:
            report._held_symbols = tuple(positions)
        except Exception:
            logger.exception("Crypto holding count could not be captured")
        symbols = sorted(set(universe) | all_positions.keys() | {"BTC/USDT"})
        prices = await self.market.last_prices(symbols)
        if not any(_price(prices.get(s)) for s in symbols):
            raise with_cause(ValueError("Crypto prices unavailable; no trades"), "prices")
        signals, histories, missing, indicator_states = {}, {}, {}, {}
        fresh_valuation_symbols = {symbol for symbol in symbols if _price(prices.get(symbol))}
        last_prices = state.setdefault("prices", {})
        # Pre-existing ledger positions without a saved snapshot use their actual fill price.
        for symbol, position in all_positions.items():
            last_prices.setdefault(symbol, position.avg_cost)
        # Valuation only needs a usable quote, independently of tradability or
        # enough history for an indicator. Protective exits keep their own checks.
        valuation_prices = state.setdefault("valuation_prices", dict(last_prices))
        valuation_prices.update({symbol: prices[symbol] for symbol in fresh_valuation_symbols})
        yesterday = now.date() - timedelta(days=1)
        # Dust cannot be sold, but remains part of the reconciled account. Its
        # valuation needs a usable price, not tradability or indicator history.
        missing_prices = state.setdefault("missing_prices", {})
        for symbol in tuple(missing_prices):
            if symbol not in all_positions:
                missing_prices.pop(symbol)
        for symbol in all_positions:
            if _price(prices.get(symbol)):
                missing_prices.pop(symbol, None)
            else:
                prior = missing_prices.get(symbol, {})
                if prior.get("date") == report.date:
                    count = prior.get("count", 1)
                else:
                    count = prior.get("count", 0) + 1 if prior.get("date") == yesterday.isoformat() else 1
                # Skipping a run cannot revive dust already marked at zero.
                if prior.get("count", 0) >= cfg.missing_data_exit_days:
                    count = max(count, cfg.missing_data_exit_days)
                missing_prices[symbol] = {"count": count, "date": report.date}

        def dust_values(symbols):
            values = {}
            report.dust_valuation_basis.clear()
            for symbol in symbols:
                if _price(prices.get(symbol)):
                    last_prices[symbol] = prices[symbol]
                stale = missing_prices.get(symbol, {}).get("count", 0) >= cfg.missing_data_exit_days
                basis = "zero" if stale or not _price(last_prices.get(symbol)) else "last_price"
                report.dust_valuation_basis[symbol] = basis
                values[symbol] = 0 if basis == "zero" else last_prices[symbol]
            return values

        unavailable = set(getattr(self.market, "untradable", set()))
        tradable = getattr(self.market, "tradable_pairs", None)
        if tradable is not None:
            unavailable.update(set(symbols) - tradable)
        volume_errors = getattr(self.market, "universe_errors", {})
        for symbol in symbols:
            if not self.running():
                raise with_cause(ValueError("Crypto engine stopped"), "off")
            try:
                candles = drop_unclosed(await self.market.daily_candles(
                    symbol, limit=max(500, cfg.min_candles + 1)), now)
                if (not valid_candles(candles)
                        or utc(candles[-1].timestamp).date() != yesterday):
                    raise ValueError("Closed daily bars missing, invalid, or stale")
                histories[symbol] = candles
                if not _price(prices.get(symbol)):
                    raise ValueError("Latest price missing or invalid")
                if symbol in unavailable:
                    raise ValueError("Pair is no longer tradable")
                signal = flip_signal(candles, cfg)
                signals[symbol] = signal
                if signal is None:
                    report.skipped[symbol] = "Insufficient signal history (requires 365 daily bars)"
                    if cfg.coins and symbol in coin_states:
                        reason = f"{symbol.split('/')[0]} has insufficient daily candle history"
                        coin_list_problems[symbol] = reason
                        report.skipped[symbol] = reason
                else:
                    indicator = compute_ut_bot(
                        candles, key_value=cfg.key_value, atr_period=cfg.atr_period,
                        use_heikin_ashi=cfg.heikin_ashi,
                    )
                    indicator_states[symbol] = indicator.position
                    if symbol in coin_states:
                        coin_states[symbol].update(
                            state={1: "bull", -1: "bear"}.get(indicator.position),
                            days_since_flip=indicator.days_since_flip,
                        )
                state["missing"].pop(symbol, None)
                last_prices[symbol] = prices[symbol]
                fresh_valuation_symbols.add(symbol)
                if cfg.coins and symbol in skipped:
                    signals[symbol] = None
                    report.skipped[symbol] = skipped[symbol]
                elif not cfg.coins and symbol in volume_errors and signal == 1:
                    signals[symbol] = None
                    report.skipped[symbol] = f"Entry volume unavailable: {volume_errors[symbol]}"
            except Exception as exc:  # noqa: BLE001 - isolate incomplete per-coin market data
                signals[symbol] = None
                report.skipped[symbol] = str(exc)
                if cfg.coins and symbol in coin_states:
                    reason = skipped.get(symbol, f"{symbol.split('/')[0]} has no usable daily candle or price data")
                    coin_list_problems[symbol] = reason
                    report.skipped[symbol] = reason
                prior = state["missing"].get(symbol, {})
                if prior.get("date") == report.date:
                    count = prior.get("count", 1)  # A retry is not another missing-data day.
                else:
                    count = prior.get("count", 0) + 1 if prior.get("date") == yesterday.isoformat() else 1
                state["missing"][symbol] = {"count": count, "date": report.date}
                missing[symbol] = count
                if symbol in unavailable:
                    missing[symbol] = cfg.missing_data_exit_days
        if cfg.coins:
            report.universe_skipped["count"] = len(coin_list_problems)
            report.universe_skipped["examples"] = dict(list(coin_list_problems.items())[:5])
            report.universe_skipped["categories"] = {
                category: sum(categories.get(pair, "data quality") == category
                              for pair in coin_list_problems)
                for category in SKIP_CATEGORIES
            }
        if not histories:
            raise with_cause(ValueError("Crypto klines unavailable; no trades"), "history")
        valuation = {**last_prices, **valuation_prices}
        valuation.update(dust_values(all_positions.keys() - positions.keys()))
        # Unpriceable real holdings retain their last usable mark for drawdown
        # only; value_complete blocks their stale value from comparison rules.
        await self.monitor.record_crypto_day(now.date(), valuation, universe, histories,
                                             finalize=False, holdings_count=len(positions),
                                             value_complete=positions.keys() <= fresh_valuation_symbols,
                                             missing_valuation_symbols=sorted(positions.keys() - fresh_valuation_symbols))
        paused = await self.ledger.state("crypto") != "active" or not self.orders_allowed()
        decision = decide(signals, set(positions), universe, missing, paused, cfg,
                          states=indicator_states)
        for symbol, reason in decision.skipped.items():
            report.skipped.setdefault(symbol, reason)
        # Explicitly aborted zero-fill attempts may retry only on this UTC date.
        list_size = len(cfg.coins) if cfg.coins else cfg.universe_size
        # A mode switch can leave more old holdings than the new slot limit.
        # Reserve room for all possible exits even when none fills on an attempt.
        sequence_slots = max(cfg.max_positions, len(positions)) if cfg.coins else cfg.max_positions
        seq = ((report.attempts - 1) * (list_size + sequence_slots + 1)
               if cfg.mode == "alpaca_paper" else 0)
        for symbol in decision.sells:
            if self._executor is not None and symbol in self._executor.blocked_symbols:
                report.skipped[symbol] = "A previous order still needs recovery"
                continue
            if not self.running():
                raise with_cause(ValueError("Crypto engine stopped"), "off")
            forced = missing.get(symbol, 0) >= cfg.missing_data_exit_days
            if forced and cfg.mode == "paper":
                price = last_prices.get(symbol)
            else:
                try:
                    price = await self._execution_price(symbol, "sell")
                except Exception as exc:  # noqa: BLE001 - a quote failure skips only this coin
                    report.skipped[symbol] = f"Execution price unavailable: {exc}"
                    continue
            if not _price(price):
                report.skipped[symbol] = "Execution price unavailable"
                continue
            seq += 1
            avg_cost = None
            try:
                avg_cost = positions[symbol].avg_cost
            except Exception:
                logger.exception("Crypto sale cost could not be captured")
            try:
                fill = await self._execute(symbol, "sell", positions[symbol].quantity, price, now, seq)
            except Exception as exc:
                if cfg.mode != "alpaca_paper" or getattr(exc, "cause_code", None) != "refused":
                    raise
                report.skipped[symbol] = "A real fill still needs booking"
                continue
            if fill is None:
                continue
            fill["reason"] = "untradable/missing data" if forced else "bear state"
            fill["avg_cost"] = avg_cost
            fill["missing_nights"] = missing.get(symbol, 0) if forced else 0
            report.sells.append(fill)
            if cfg.mode == "paper":
                valuation[symbol] = last_prices[symbol] = price
        # Re-evaluate free slots: a failed sell never authorises an extra position.
        for symbol in decision.buys:
            if self._executor is not None and (self._executor.problems or self._executor.pending or any(
                    item["status"] not in {"rejected", "not_accepted"} for item in self._executor.unfilled)):
                break
            if not self.running():
                raise with_cause(ValueError("Crypto engine stopped"), "off")
            held = self.holdings(await self.ledger.positions("crypto"))
            if (len(held) >= cfg.max_positions or not self.orders_allowed()
                    or await self.ledger.state("crypto") != "active"):
                break
            try:
                price = await self._execution_price(symbol, "buy")
            except Exception as exc:  # noqa: BLE001 - a quote failure skips only this coin
                report.skipped[symbol] = f"Execution price unavailable: {exc}"
                continue
            if not _price(price):
                report.skipped[symbol] = "Execution price unavailable"
                continue
            if cfg.mode == "paper":
                valuation[symbol] = last_prices[symbol] = price
            value = await self.ledger.value("crypto", valuation)
            notional = None
            if cfg.mode == "alpaca_paper":
                notional = buy_notional(value * cfg.slot_pct / 100,
                                        await self.ledger.cash("crypto"), cfg.cost_bps,
                                        await self.reserved_cash())
                quantity = notional / price
            else:
                quantity = slot_quantity(value, await self.ledger.cash("crypto"), price, cfg)
            if quantity <= 0:
                report.skipped[symbol] = "Insufficient cash"
                continue
            seq += 1
            fill = await self._execute(symbol, "buy", quantity, price, now, seq, notional=notional)
            if fill is not None:
                report.buys.append(fill)
        holdings_count, value_complete = None, False
        missing_valuation_symbols = sorted(positions.keys() - fresh_valuation_symbols)
        try:
            remaining = await self.ledger.positions("crypto")
            holdings = self.holdings(remaining)
            holdings_count = len(holdings)
            missing_valuation_symbols = sorted(p.symbol for p in holdings if p.symbol not in fresh_valuation_symbols)
            value_complete = not missing_valuation_symbols
            valuation.update(dust_values({p.symbol for p in remaining} - {p.symbol for p in holdings}))
        except Exception:
            logger.exception("Crypto safety holding count could not be captured")
        await self.monitor.record_crypto_day(now.date(), valuation, universe, histories,
                                             holdings_count=holdings_count, value_complete=value_complete,
                                             missing_valuation_symbols=missing_valuation_symbols)

    async def _fill(self, symbol, side, quantity, price, now, seq):
        fees = quantity * price * self.cfg.crypto_swing.cost_bps / 10000
        client_id = make_client_order_id("crypto", symbol.split("/")[0], now.strftime("%Y%m%d"), seq)
        await self.ledger.record_fill("crypto", symbol, side, quantity, price, fees, client_id, now)
        return {"symbol": symbol, "quantity": quantity, "price": price, "fees": fees,
                "client_order_id": client_id}


def _price(value) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0
