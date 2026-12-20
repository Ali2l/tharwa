"""Sleeve scheduler; the legacy stock pipeline never runs here."""
from __future__ import annotations

import asyncio
import json
import logging
import math
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import select

from mrmrktkt.core.scheduler import (
    ET,
    MarketPhase,
    get_market_close,
    get_market_phase,
    is_trading_day,
)
from mrmrktkt.dashboard import messages
from mrmrktkt.dashboard.controls import trading_paused
from mrmrktkt.data.base import Quote
from mrmrktkt.execution.base import (
    BrokerUnavailableError,
    Order,
    OrderStatus,
    OrderType,
)
from mrmrktkt.sleeves.execution import call
from mrmrktkt.sleeves.hold_sleeve import open_orders
from mrmrktkt.storage.models import EventRecord
from mrmrktkt.strategy.signals import Action, Instrument

logger = logging.getLogger(__name__)


def _launch_error(message: str, cause: str = "unknown") -> BrokerUnavailableError:
    error = BrokerUnavailableError(message)
    error.cause_code = cause
    return error


class V2Engine:
    def __init__(self, bootstrap) -> None:
        self.b = bootstrap
        self._stop = asyncio.Event()
        self.launch_timeout = 300.0
        self.poll_interval = 1.0
        self._clock = lambda: datetime.now(UTC)
        self._hunt_last = None
        self._hold_retry_after = datetime.min.replace(tzinfo=UTC)
        self._ranking_retry_after = datetime.min.replace(tzinfo=UTC)
        self._ranking_task: asyncio.Task | None = None
        self._ranking_eligible = False
        self._notification_tasks: set[asyncio.Task] = set()
        self._comparison_notice_day = None
        self._launch_old_symbols: set[str] = set()
        self._launch_cause = "unknown"
        if bootstrap.hold_sleeve is not None:
            bootstrap.hold_sleeve.orders_allowed = self._allowed
            bootstrap.hold_sleeve.running = lambda: not self._stop.is_set()
            bootstrap.hold_sleeve.globally_paused = lambda: trading_paused(self.b)
        hunt = getattr(bootstrap, "hunt_sleeve", None)
        if hunt is not None:
            hunt.orders_allowed = self._trading_allowed
            hunt.running = lambda: not self._stop.is_set()

    def request_shutdown(self) -> None:
        self._stop.set()
        if self._ranking_task is not None:
            self._ranking_task.cancel()

    def _allowed(self) -> bool:
        return self._trading_allowed() and self.b.config.v2.hold.enabled

    def _trading_allowed(self) -> bool:
        return not self._stop.is_set() and not trading_paused(self.b)

    def _order_guard(self) -> None:
        if not self._allowed() or get_market_phase(self._clock()) != MarketPhase.MARKET_OPEN:
            raise _launch_error("Launch paused or market closed", "off")

    def _queue_notice(self, producer, *args) -> None:
        if getattr(self.b, "notifications", None) is None:
            return
        if len(self._notification_tasks) >= 8:
            logger.warning("Engine notification tasks full; dropping optional work")
            return
        async def run():
            try:
                async with asyncio.timeout(5):
                    await producer(*args)
            except Exception:
                logger.exception("Could not build engine notification")
        try:
            task = asyncio.create_task(run())
            self._notification_tasks.add(task)
            task.add_done_callback(self._notification_tasks.discard)
        except Exception:
            logger.exception("Could not queue engine notification")

    def _remember_old_stocks(self, positions) -> None:
        try:
            self._launch_old_symbols.update(position.symbol for position in positions)
        except Exception:
            logger.exception("Could not count legacy stocks for launch notification")

    async def _launch_call(self, method, *args):
        try:
            return await method(*args)
        except Exception as exc:
            if not getattr(exc, "cause_code", None):
                exc.cause_code = "alpaca"
            raise

    async def _launch_problem(self, cause, raw_text) -> None:
        try:
            centre = getattr(self.b, "notifications", None)
            if centre is not None and cause != "off":
                await centre.report("problem:launch", cause, {
                    "catalogue": "launch_announcement", "domain": "launch",
                    "raw_text": raw_text, "escalate_after_hours": 2,
                    "receipt_follows": True,
                    "old_symbols": sorted(self._launch_old_symbols),
                })
        except Exception:
            logger.exception("Could not report launch problem")

    async def _announce_launch(self, budgets, old_stocks) -> None:
        centre = self.b.notifications
        await centre.clear("problem:launch")
        await centre.send(messages.launch_announcement(messages.LaunchAnnouncementFacts(
            total=math.fsum(budgets.values()), hold_money=budgets["hold"],
            crypto_money=budgets["crypto"], hunting_money=budgets["hunt"],
            hunting_enabled=self.b.config.v2.hunt.enabled,
            holdings=self.b.config.v2.hold.holdings, old_stocks=old_stocks,
        )))

    async def _global_pause_notice(self, eastern) -> None:
        first = eastern.replace(day=1)
        while not is_trading_day(first):
            first += timedelta(days=1)
        if (eastern.date() < first.date()
                or await self._completed("rebalance_complete", eastern.strftime("%Y%m"))):
            return
        count = None
        try:
            count = len(await self.b.sleeve_ledger.positions("hold"))
        except Exception:
            logger.exception("Could not count Hold stocks for pause notification")
        await self.b.notifications.send(messages.global_pause_skipped_rebalance(
            messages.GlobalPauseSkippedRebalanceFacts(month=eastern.date(), stock_count=count,
                                                       halal_sales_continue=True)))

    async def _halal_age_notice(self, now) -> None:
        data_dir = getattr(self.b, "data_dir", None)
        if data_dir is None:
            return
        try:
            stat = await asyncio.to_thread((data_dir / ".halal_list_spus.csv").stat)
        except FileNotFoundError:
            return  # No saved list gives no evidence of its age.
        updated = datetime.fromtimestamp(stat.st_mtime, UTC)
        age = max(0, (now - updated).days)
        centre = self.b.notifications
        key = "problem:halal:stale"
        if age >= 9 or any(problem["key"] == key for problem in centre.open_problems()):
            await centre.report(key, "stale", {
                "catalogue": "halal_list_stale", "domain": "hold", "age_days": age,
                "limit_date": (updated + timedelta(days=30)).isoformat(),
                "updated_at": updated.isoformat(),
                "raw_text": f"Saved halal list age: {age} days",
            })
            if age < 9:
                await centre.clear(key)

    async def _wait(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except TimeoutError:
            pass

    async def _launch(self, now: datetime) -> bool:
        """Bound the whole cancel/flatten/initialise attempt to five minutes."""
        try:
            async with asyncio.timeout(self.launch_timeout):
                return await self._launch_account(now)
        except TimeoutError:
            logger.error("V2 flatten timed out; ledger remains uninitialised, retrying next cycle")
            await self._launch_problem(self._launch_cause, "V2 flatten timed out")
            return False

    async def _launch_account(self, now: datetime) -> bool:
        ledger, broker, cfg = self.b.sleeve_ledger, self.b.broker, self.b.config.v2
        if await ledger.is_initialised():
            return True
        if not self._allowed() or get_market_phase(now) != MarketPhase.MARKET_OPEN:
            return False
        try:
            centre = getattr(self.b, "notifications", None)
            if centre is not None:
                for problem in centre.open_problems():
                    if problem["key"] == "problem:launch":
                        self._launch_old_symbols.update(problem["facts"].get("old_symbols", ()))
        except Exception:
            logger.exception("Could not restore old-stock count for launch notification")
        try:
            deadline = asyncio.get_running_loop().time() + self.launch_timeout
            shares = (cfg.hold_share_pct, cfg.hunt_share_pct, cfg.crypto_share_pct)
            if (any(not math.isfinite(share) or share < 0 for share in shares)
                    or cfg.hold_share_pct + cfg.hunt_share_pct <= 0):
                raise _launch_error("Nonnegative sleeve shares and a stock allocation required")
            self._launch_cause = "alpaca"
            positions = await self._launch_call(broker.get_positions)
            if not cfg.flatten_legacy_on_launch:
                if positions:
                    logger.error("V2 ledger not initialised: legacy positions exist and "
                                 "v2.flatten_legacy_on_launch is false")
                    await self._launch_problem("old_stocks", "Legacy positions exist and flattening is disabled")
                    return False
                if await self._launch_call(open_orders, broker):
                    raise _launch_error("Open orders prevent ledger initialisation", "old_orders")
            else:
                self._remember_old_stocks(positions)
                if positions:
                    await self._launch_problem("old_stocks", "Legacy stocks are being sold before launch")
                self._order_guard()
                if hasattr(broker, "cancel_all_orders"):
                    await self._launch_call(broker.cancel_all_orders)
                else:
                    for order in await self._launch_call(open_orders, broker):
                        await self._launch_call(broker.cancel_order, order.order_id)
                while await self._launch_call(open_orders, broker):
                    self._launch_cause = "old_orders"
                    self._order_guard()
                    if asyncio.get_running_loop().time() >= deadline:
                        await self._launch_problem("old_orders", "Old orders remain open before launch")
                        return False
                    await self._wait(self.poll_interval)
                positions = await self._launch_call(broker.get_positions)
                self._remember_old_stocks(positions)
                # Validate the whole account before placing the first flatten order.
                for position in positions:
                    if (position.instrument != Instrument.STOCK
                            or not math.isfinite(position.quantity) or position.quantity <= 0
                            or not float(position.quantity).is_integer()):
                        raise _launch_error(
                            f"Cannot flatten non-whole long stock holding {position.symbol}: "
                            f"{position.quantity}; ledger remains uninitialised"
                        )
                    if hasattr(broker, "update_quote"):
                        price = position.market_value / position.quantity
                        if not math.isfinite(price) or price <= 0:
                            raise _launch_error(f"Invalid flatten price for {position.symbol}")
                for position in positions:
                    self._order_guard()
                    if hasattr(broker, "update_quote"):
                        price = position.market_value / position.quantity
                        broker.update_quote(Quote(position.symbol, price, price, price, 0))
                    # Reuse the same identity after an ambiguous response or restart.
                    # A confirmed partial fill changes the remaining quantity only
                    # after all previous orders have been cancelled and settled.
                    identity = f"{position.symbol}:{int(position.quantity)}"
                    digest = sha256(identity.encode()).hexdigest()[:16]
                    base_tag = f"v2-legacy-{now.astimezone(ET):%Y%m%d}-{digest}"
                    tag = base_tag
                    result = None
                    if hasattr(broker, "get_order_by_client_order_id"):
                        # The account-wide cancellation above has been confirmed.
                        # Only a terminal, zero-fill order permits another identity;
                        # a fill or ambiguous state must settle before sizing again.
                        for attempt in range(100):
                            tag = base_tag if attempt == 0 else f"{base_tag}-{attempt}"
                            result = await self._launch_call(broker.get_order_by_client_order_id, tag)
                            if result is None or not (
                                result.status in (OrderStatus.CANCELLED, OrderStatus.REJECTED)
                                and result.filled_quantity == 0
                            ):
                                break
                        else:
                            raise _launch_error(
                                f"Legacy flatten retry limit reached for {position.symbol}", "old_stocks"
                            )
                    if result is None:
                        self._order_guard()
                        result = await self._launch_call(broker.place_order, Order(
                            position.symbol, Action.SELL, Instrument.STOCK, OrderType.MARKET,
                            int(position.quantity), client_order_id=tag,
                        ))
                    if result.status == OrderStatus.REJECTED:
                        raise _launch_error(
                            f"Legacy flatten rejected for {position.symbol}: {result.message}", "old_stocks"
                        )
                while True:
                    positions = await self._launch_call(broker.get_positions)
                    pending = await self._launch_call(open_orders, broker)
                    if not positions and not pending:
                        break
                    self._launch_cause = "old_stocks" if positions else "old_orders"
                    self._order_guard()
                    if asyncio.get_running_loop().time() >= deadline:
                        logger.error("V2 flatten unfinished; retrying next cycle without initialising")
                        await self._launch_problem(self._launch_cause, "V2 flatten unfinished")
                        return False
                    await self._wait(self.poll_interval)
            self._order_guard()
            equity = (await self._launch_call(broker.get_account)).net_liquidation
            stock_share = cfg.hold_share_pct + cfg.hunt_share_pct
            if not math.isfinite(equity) or equity <= 0 or stock_share <= 0:
                raise _launch_error("Positive account equity and stock allocation required")
            total = equity * 100 / stock_share
            budgets = {"hold": total * cfg.hold_share_pct / 100,
                       "hunt": total * cfg.hunt_share_pct / 100,
                       "crypto": total * cfg.crypto_share_pct / 100}
            self._launch_cause = "unknown"
            await ledger.initialise(budgets)
            logger.info("V2 sleeves initialised from Alpaca equity %.2f", equity)
            self._queue_notice(self._announce_launch, budgets, len(self._launch_old_symbols))
            return True
        except Exception as exc:
            logger.exception("V2 launch failed; ledger remains uninitialised, retrying next cycle")
            await self._launch_problem(getattr(exc, "cause_code", None) or self._launch_cause, str(exc))
            return False

    async def _completed(self, event_type: str, key: str, source: str = "v2-hold") -> bool:
        async with self.b.db.session() as session:
            return await session.scalar(select(EventRecord.id).where(
                EventRecord.source == source, EventRecord.event_type == event_type,
                EventRecord.headline == key, EventRecord.acted_on.is_(True),
            ).limit(1)) is not None

    async def _mark_completed(self, event_type: str, key: str, source: str = "v2-hold") -> None:
        async with self.b.db.session() as session:
            session.add(EventRecord(source=source, event_type=event_type,
                                    headline=key, acted_on=True))
            await session.commit()

    async def _monthly_report(self, eastern: datetime, monitor) -> None:
        if (monitor is None or not is_trading_day(eastern) or eastern.hour < 10
                or not await self.b.sleeve_ledger.is_initialised()):
            return
        first = eastern.replace(day=1)
        while not is_trading_day(first):
            first += timedelta(days=1)
        month = eastern.strftime("%Y%m")
        if eastern.date() >= first.date() and not await self._completed("monthly_report_complete", month):
            await monitor.monthly_report()
            await self._mark_completed("monthly_report_complete", month)

    async def _hunt_needs_recovery(self) -> bool:
        pending, current = [], None
        try:
            async with self.b.db.session() as session:
                pending = list(await session.scalars(select(EventRecord).where(
                    EventRecord.source == "v2-hunt", EventRecord.event_type == "order_intent",
                    EventRecord.acted_on.is_(False),
                )))
            for current in pending:
                lookup = getattr(self.b.broker, "get_order_by_client_order_id", None)
                if lookup is None or await call(lookup, current.headline) is not None:
                    return True
        except Exception as exc:
            try:
                centre = getattr(self.b, "notifications", None)
                if centre is not None:
                    facts = {**(getattr(exc, "details", None) or {}), "domain": "hunt",
                             "strategy": "Hunting", "catalogue": "hunt_recovery_aborted",
                             "hold_waits": True, "raw_text": str(exc)}
                    row = current if current is not None else next(iter(pending), None)
                    if row is not None:
                        facts["client_order_id"] = row.headline
                        try:
                            data = json.loads(row.content_snippet or "{}")
                            if isinstance(data, dict):
                                facts.update({key: data[key] for key in ("symbol", "side") if key in data})
                        except (TypeError, ValueError):
                            pass
                    cause = getattr(exc, "cause_code", None) or ("alpaca" if current is not None else "unknown")
                    self._queue_notice(centre.report, "problem:hunt:order", cause, facts)
            except Exception:
                logger.exception("Could not capture hunt recovery probe failure")
            raise
        # An intent preceding failed submission has no fill to recover. Let normal
        # scheduling reach its pending entry instead of trapping it in recovery.
        return False

    @staticmethod
    def _ranking_window_open(now: datetime) -> bool:
        eastern = now.astimezone(ET)
        ranking_start = datetime.combine(eastern.date(), get_market_close(eastern.date())) + timedelta(minutes=15)
        return not (is_trading_day(eastern)
                    and (9, 0) <= (eastern.hour, eastern.minute)
                    <= (ranking_start.hour, ranking_start.minute))

    async def _ranking_snapshot(self, now: datetime) -> None:
        """Read rankings outside 09:00 through 15 minutes after the NY close.

        Engine exit cancels and awaits this task for up to five seconds; cancelling
        it cannot stop an HTTP request already running in an asyncio.to_thread worker.
        """
        if (self._stop.is_set() or self.b.hold_sleeve is None
                or not self.b.config.v2.hold.enabled or now < self._ranking_retry_after
                or not self._ranking_window_open(now)
                or not self._ranking_window_open(self._clock())):
            return
        failed = True
        try:
            key = now.astimezone(ET).date().isoformat()
            if (not await self.b.sleeve_ledger.is_initialised()
                    or await self._completed("ranking_snapshot", key)):
                failed = False
                return
            if not self._ranking_window_open(self._clock()):
                failed = False
                return
            report = await self.b.hold_sleeve.rebalance(dry_run=True, now=now)
            if (self._stop.is_set() or not self.b.config.v2.hold.enabled
                    or report.aborted_reason or not report.selection.candidates):
                return
            payload = {"date": key, "selection": asdict(report.selection)}
            async with self.b.db.session() as session:
                session.add(EventRecord(
                    source="v2-hold", event_type="ranking_snapshot", headline=key,
                    content_snippet=json.dumps(payload, allow_nan=False), acted_on=True,
                    created_at=now.astimezone(UTC),
                ))
                await session.commit()
            failed = False
        except Exception:
            logger.exception("Hold ranking snapshot failed; retrying in at least 30 minutes")
        finally:
            if failed:
                # Count cancellation as a failed attempt; measure from completion.
                self._ranking_retry_after = self._clock() + timedelta(minutes=30)

    async def _cycle(self, now: datetime) -> None:
        # A previous read must release Hold's shared lock before any real orders.
        if self._ranking_task is not None:
            self._ranking_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._ranking_task
            self._ranking_task = None
        self._ranking_eligible = False
        await self._trading_cycle(now)
        if (self._ranking_eligible and not self._stop.is_set()
                and self._ranking_window_open(now)
                and self._ranking_window_open(self._clock())):
            self._ranking_task = asyncio.create_task(self._ranking_snapshot(now))

    async def _comparison_waiting_notice(self, monitor, today) -> None:
        check = getattr(monitor, "check_comparison_waiting", None)
        if check is not None:
            for sleeve in ("hold", "hunt"):
                if getattr(self.b.config.v2, sleeve).enabled:
                    await check(sleeve, today)
        self._comparison_notice_day = today

    async def _trading_cycle(self, now: datetime) -> None:
        eastern = now.astimezone(ET)
        monitor = getattr(self.b, "sleeve_monitor", None)
        hunt = getattr(self.b, "hunt_sleeve", None) if self.b.config.v2.hunt.enabled else None
        initialised = await self.b.sleeve_ledger.is_initialised()
        self._ranking_eligible = initialised
        if initialised:
            self._queue_notice(self._halal_age_notice, now)
            if monitor is not None and self._comparison_notice_day != eastern.date():
                self._queue_notice(self._comparison_waiting_notice, monitor, eastern.date())
        day, month = eastern.strftime("%Y%m%d"), eastern.strftime("%Y%m")
        if (initialised and trading_paused(self.b) and is_trading_day(eastern)
                and eastern.hour >= 10 and get_market_phase(now) == MarketPhase.MARKET_OPEN):
            self._queue_notice(self._global_pause_notice, eastern)
        # Keep both daily jobs at 16:10 on half days too, preserving their schedule
        # and allowing daily-bar providers the same publication buffer.
        if (monitor is not None and is_trading_day(eastern)
                and (eastern.hour, eastern.minute) >= (16, 10)
                and initialised):
            # Valuation continues during a manual trading pause and after market hours.
            for sleeve in ("hold", "hunt", "crypto"):
                await monitor.record_day(sleeve, eastern.date())
        if (hunt is not None and initialised and is_trading_day(eastern)
                and (eastern.hour, eastern.minute) >= (16, 10)
                and not await self._completed("score_complete", day, "v2-hunt")):
            await hunt.score_closed(now)
            if not await hunt.has_pending_scores():
                await self._mark_completed("score_complete", day, "v2-hunt")
        await self._monthly_report(eastern, monitor)
        if self._stop.is_set() or get_market_phase(now) != MarketPhase.MARKET_OPEN:
            return
        if not initialised and (not self._allowed() or not await self._launch(now)):
            return
        # A first launch can initialise the ledger in this very cycle.
        await self._monthly_report(eastern, monitor)
        if hunt is not None and await self._hunt_needs_recovery():
            self._ranking_eligible = False
            # Unbooked hunt fills must not be mistaken for a split by hold reconciliation.
            await hunt.recover_pending(now)
            return
        if (self.b.hold_sleeve is not None and self.b.config.v2.hold.enabled and eastern.hour >= 10
                and now >= self._hold_retry_after):
            if not await self._completed("off_list_complete", day):
                self._ranking_eligible = False
                report = await self.b.hold_sleeve.sell_off_list(now=now)
                if report.aborted_reason or report.unfilled:
                    # Give interrupted hunt orders and exits a recovery pass before retrying hold.
                    self._hold_retry_after = now + timedelta(minutes=15)
                    return
                await self._mark_completed("off_list_complete", day)
            first = eastern.replace(day=1)
            while not is_trading_day(first):
                first += timedelta(days=1)
            if (self._allowed() and eastern.date() >= first.date()
                    and not await self._completed("rebalance_complete", month)):
                self._ranking_eligible = False
                report = await self.b.hold_sleeve.rebalance(now=now)
                paused_noop = (report.aborted_reason == "Hold sleeve is paused; no sells planned"
                               and not report.planned)
                if (not report.aborted_reason or paused_noop) and not report.unfilled:
                    await self._mark_completed("rebalance_complete", month)
                else:
                    self._hold_retry_after = now + timedelta(minutes=15)
                return  # A monthly rebalance and hunt never share a loop pass.
        if hunt is not None:
            due = []
            for slot in self.b.config.v2.hunt.run_times_et:
                try:
                    parsed = datetime.strptime(slot, "%H:%M").time()
                except (ValueError, TypeError):
                    logger.error("Ignoring invalid hunt slot: %r", slot)
                    continue
                if eastern.time().replace(tzinfo=None) >= parsed:
                    due.append(parsed)
            # Select first, then check the marker: older missed slots must never replay.
            key = f"{day}-{max(due):%H:%M}" if due else None
            judge_due = (key is not None and self._trading_allowed()
                         and await self.b.sleeve_ledger.state("hunt") == "active"
                         and not await self._completed("judge_complete", key, "v2-hunt"))
            if judge_due or self._hunt_last is None or now - self._hunt_last >= timedelta(minutes=15):
                report = await hunt.cycle(now, call_judge=judge_due)
                self._hunt_last = now
                if report.ran_judge:
                    await self._mark_completed("judge_complete", key, "v2-hunt")

    async def run(self) -> None:
        try:
            await self._run_cycles()
        finally:
            if self._ranking_task is not None:
                self._ranking_task.cancel()
                done, _ = await asyncio.wait({self._ranking_task}, timeout=5)
                if done:
                    try:
                        self._ranking_task.result()
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        logger.exception("Hold ranking failed while engine was stopping")
                    self._ranking_task = None
                else:
                    logger.warning("Hold ranking did not finish cancelling before engine exit")
            try:
                async with asyncio.timeout(5):
                    if self._notification_tasks:
                        await asyncio.gather(*tuple(self._notification_tasks), return_exceptions=True)
            except Exception:
                logger.exception("Could not finish engine notifications before stopping")

    async def _run_cycles(self) -> None:
        last_health = datetime.min.replace(tzinfo=UTC)
        while not self._stop.is_set():
            now = datetime.now(UTC)
            state = getattr(self.b, "system_state", {})
            state["market_phase"] = get_market_phase(now).value
            state["paused"] = not self._trading_allowed()
            if getattr(self.b, "health", None) is not None and now - last_health >= timedelta(minutes=5):
                try:
                    checks = await self.b.health.run_checks()
                    health = {check.name: check.is_healthy for check in checks}
                    state["health"] = {
                        "disk": health.get("disk_space", False),
                        "memory": health.get("memory", False),
                        "internet": health.get("internet", False),
                        "database": health.get("database", False),
                        "broker": health.get("broker", False),
                    }
                except Exception:
                    logger.exception("V2 health checks failed")
                last_health = now
            try:
                await self._cycle(now)
                if getattr(self.b, "notifications", None) is not None:
                    self.b.notifications.heartbeat("v2")
            except Exception:
                logger.exception("V2 cycle failed; retrying next cycle")
            delay = 60 if get_market_phase(datetime.now(UTC)) == MarketPhase.MARKET_OPEN else 900
            await self._wait(delay)
