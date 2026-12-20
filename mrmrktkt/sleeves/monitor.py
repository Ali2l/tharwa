"""Daily sleeve valuation, benchmark comparisons and persistent pause reporting."""
from __future__ import annotations

import asyncio
import json
import logging
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import pandas as pd
from sqlalchemy import select, text

from mrmrktkt.core.config import (
    CryptoSwingConfig,
    HoldSleeveConfig,
    HuntSleeveConfig,
    V2Config,
)
from mrmrktkt.core.scheduler import ET, get_market_close, is_trading_day
from mrmrktkt.dashboard import messages
from mrmrktkt.data.alpaca_bars import AlpacaDailyBars
from mrmrktkt.sleeves.ledger import (
    SleeveLedger,
    sleeve_control,
    sleeve_state_event,
)
from mrmrktkt.sleeves.price_cache import cached_prices
from mrmrktkt.storage.models import (
    EventRecord,
    Sleeve,
    SleeveDaily,
    SleevePosition,
    SleeveTransaction,
)

logger = logging.getLogger(__name__)

VALUATION_WARNING_DAYS = 2
CRYPTO_VALUATION_GRACE_DAYS = 4
STOCK_VALUATION_EXIT_DAYS = 5
STOCK_BENCHMARK_MIN_COVERAGE = 0.90
VALUATION_UNAVAILABLE_REASON = "valuation unavailable at required assessment"


class _IncompleteStockClose(ValueError):
    def __init__(self, prices: dict[str, float]) -> None:
        super().__init__("Missing or invalid daily close")
        self.prices = prices


def benchmark_step(prev_index: float, prev_closes: dict[str, float],
                   closes: dict[str, float]) -> float:
    """Apply the equally weighted return of members with both closes."""
    common = prev_closes.keys() & closes.keys()
    if not common:
        return prev_index
    return prev_index * (1 + math.fsum(closes[s] / prev_closes[s] - 1 for s in common)
                         / len(common))


def _elapsed_days(started: date | datetime, today: date | datetime) -> int:
    if isinstance(started, datetime):
        if not isinstance(today, datetime):
            today = datetime.combine(today, datetime.min.time(), started.tzinfo)
        return (today - started).days
    return ((today.date() if isinstance(today, datetime) else today) - started).days


def switch_off_reason(history: list[tuple[date, float, float]], peak_value: float,
                      started: date | datetime, today: date | datetime,
                      cfg: HoldSleeveConfig | HuntSleeveConfig | CryptoSwingConfig, *,
                      comparison_history: list[tuple[date, float, float]] | None = None) -> str | None:
    if not history:
        return None
    latest = history[-1][1]
    if peak_value > 0:
        drawdown = (1 - latest / peak_value) * 100
        if drawdown > cfg.drawdown_pause_pct + 1e-10:
            return "drawdown"
    comparison = history if comparison_history is None else comparison_history
    if comparison and _elapsed_days(started, today) >= cfg.underperform_after_days:
        first_value, first_benchmark = comparison[0][1:]
        if first_value > 0 and first_benchmark > 0:
            difference = (comparison[-1][2] / first_benchmark
                          - comparison[-1][1] / first_value) * 100
            if difference > cfg.underperform_pause_pts + 1e-10:
                return "underperformance"
    return None


def _started(row: Sleeve) -> date:
    timestamp = row.started_at
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(ET).date()


def _history(rows) -> list[tuple[date, float, float]]:
    return [(date.fromisoformat(row.date), row.value, row.benchmark_index) for row in rows]


def _close_at(sleeve: str, day: date) -> datetime:
    # Crypto's date labels the UTC boundary after the completed candle; stock
    # labels refer to that day's exchange close, including half days.
    if sleeve == "crypto":
        return datetime.combine(day, datetime.min.time(), UTC)
    return datetime.combine(day, get_market_close(day), ET).astimezone(UTC)


@dataclass(frozen=True)
class _Comparison:
    history: list[tuple[date, float, float]]
    started: date | datetime
    restart_id: int | None = None
    assessment_started: date | datetime | None = None

    def start_date(self, sleeve: str) -> date:
        if isinstance(self.started, datetime):
            return self.started.astimezone(UTC if sleeve == "crypto" else ET).date()
        return self.started


async def _latest_comparison_restart(session, sleeve: str):
    return await session.scalar(select(EventRecord).where(
        EventRecord.source == "v2-monitor", EventRecord.event_type == "comparison_restart",
        EventRecord.headline == sleeve,
    ).order_by(EventRecord.id.desc()).limit(1))


async def _crypto_coin_lists(session, today: date, cfg: CryptoSwingConfig):
    """Recover effective membership, including snapshots written before it was explicit."""
    explicit, legacy, recorded = [], [], []
    for event in await session.scalars(select(EventRecord).where(
        EventRecord.source == "v2-crypto", EventRecord.event_type.in_(("state", "coin_list")),
    ).order_by(EventRecord.id)):
        state = json.loads(event.content_snippet)
        info = state if event.event_type == "coin_list" else state.get("coin_list")
        if info is not None:
            explicit.append((date.fromisoformat(info["effective_date"]), event.id, info))
            if event.event_type == "coin_list":
                recorded.append(info)
        elif fixed := state.get("fixed_coin_list"):
            legacy.append((date.fromisoformat(event.headline), event.id,
                           {"mode": "fixed", "coins": fixed["coins"]}))
        elif state.get("universe"):
            # An empty universe can be an aborted run before list selection;
            # it does not prove that a previous fixed list was removed.
            legacy.append((date.fromisoformat(event.headline), event.id,
                           {"mode": "top_coins", "coins": []}))
    # Once explicit membership exists, stale legacy snapshots cannot override it.
    first_explicit = min((day for day, _, _ in explicit), default=date.max)
    snapshots = sorted(explicit + [item for item in legacy if item[0] < first_explicit],
                       key=lambda item: (item[0], item[1]))
    timeline = []
    for day, _, info in snapshots:
        membership = {key: info[key] for key in ("mode", "coins")}
        if not timeline or any(timeline[-1][1][key] != val for key, val in membership.items()):
            timeline.append((day, {**membership, "effective_date": day.isoformat()}))
    current = {"mode": "fixed" if cfg.coins else "top_coins", "coins": list(cfg.coins)}
    prior = next((info for day, info in reversed(timeline) if day <= today), None)
    if prior is None or any(prior[key] != val for key, val in current.items()):
        prior = {**current, "effective_date": today.isoformat()}
        timeline.append((today, prior))
        timeline.sort(key=lambda item: item[0])
    event = None
    if prior not in recorded:
        event = EventRecord(source="v2-crypto", event_type="coin_list", headline=prior["effective_date"],
                            content_snippet=json.dumps(prior), acted_on=True)
    return timeline, event


async def _comparison(session, sleeve: str, history, started: date | datetime, *,
                      complete_dates: set[date] | None = None) -> _Comparison:
    """Derive the window from complete closes, never from frozen restart values."""
    restart = await _latest_comparison_restart(session, sleeve)
    if restart is not None:
        resumed_at = datetime.fromisoformat(json.loads(restart.content_snippet)["resumed_at"])
        if resumed_at.tzinfo is None:
            resumed_at = resumed_at.replace(tzinfo=UTC)
        started = resumed_at
    if isinstance(started, datetime):
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        history = [row for row in history if _close_at(sleeve, row[0]) >= started]
    else:
        history = [row for row in history if row[0] >= started]
    for offset, (day, value, benchmark) in enumerate(history):
        if ((complete_dates is None or day in complete_dates)
                and all(math.isfinite(number) and number > 0 for number in (value, benchmark))):
            # Stock assessments count daily closes across DST changes; elapsed
            # UTC hours would otherwise make a spring interval one day short.
            return _Comparison(history[offset:], _close_at(sleeve, day) if sleeve == "crypto" else day,
                               restart.id if restart else None, started)
    # Until a baseline exists, retain the start for the missing-data deadline.
    return _Comparison([], started, restart.id if restart else None, started)


def _percent(value) -> str:
    return "unavailable" if value is None else f"{value:+.2f}%"


def format_sleeves(rows: list[dict], monthly: bool = False) -> str:
    """Shared plain-text presentation; callers escape it for Telegram HTML."""
    lines = ["Monthly sleeve report (since first recorded close)" if monthly else "Sleeves"]
    for row in rows:
        state = row["state"] + (f" ({row['state_reason']})" if row["state_reason"] else "")
        value = "unavailable" if row["value"] is None else f"${row['value']:,.2f}"
        relative = ("unavailable" if row["relative_return_pts"] is None
                    else f"{row['relative_return_pts']:+.2f} points")
        lines.extend([
            f"{row['name']}: {state}; close {row['recorded_date'] or 'unavailable'}",
            f"Recorded value {value}; current cash ${row['cash']:,.2f}",
            (f"Return {_percent(row['return_pct'])}; benchmark {_percent(row['benchmark_return_pct'])}; "
             f"vs benchmark {relative}"),
            f"Drawdown {_percent(row['drawdown_pct'])}",
        ])
        if monthly:
            lines.append(f"Worst drawdown {_percent(row['max_drawdown_pct'])}")
        if row["name"] == "crypto":
            lines.append(f"Bitcoin {_percent(row.get('btc_return_pct'))}")
            if row.get("benchmark_complete") is False:
                lines.append("Basket benchmark incomplete; comparison unavailable")
            for position in row.get("positions", []):
                price = position.get("last_price")
                shown = f"${price:,.8f}" if price is not None else "unavailable"
                lines.append(f"{position['symbol']}: {position['quantity']:.8f}; price {shown}")
    return "\n".join(lines)


class SleeveMonitor:
    def __init__(self, ledger: SleeveLedger, bars: AlpacaDailyBars, halal_list_fn,
                 cfg: V2Config, notify=None, crypto_market=None, *, notifications=None) -> None:
        self.ledger, self.bars, self.halal_list_fn = ledger, bars, halal_list_fn
        self.cfg, self.notify = cfg, notify
        self.notifications = notifications
        self._lock = asyncio.Lock()
        self.crypto_market = crypto_market
        self.hunt_prices_fn = None
        self._notification_lock = asyncio.Lock()
        self._notification_tasks: set[asyncio.Task] = set()

    def _queue_notice(self, producer, *args) -> None:
        """Optional reads and formatting never hold up a valuation or an order."""
        if self.notifications is None and self.notify is None:
            return
        if len(self._notification_tasks) >= 8:
            logger.warning("Sleeve notification tasks full; dropping optional work")
            return
        async def run():
            try:
                async with asyncio.timeout(5), self._notification_lock:
                    await producer(*args)
            except Exception:
                logger.exception("Could not build sleeve notification")
        try:
            task = asyncio.create_task(run())
            self._notification_tasks.add(task)
            task.add_done_callback(self._notification_tasks.discard)
        except Exception:
            logger.exception("Could not queue sleeve notification")

    async def _send(self, message: messages.Message) -> None:
        if self.notifications is not None:
            await self.notifications.send(message)
        elif self.notify is not None:
            await self.notify(message)

    async def flush_notifications(self) -> None:
        """Finish bounded optional producers before closing their database."""
        if self._notification_tasks:
            await asyncio.gather(*tuple(self._notification_tasks), return_exceptions=True)

    async def _clear_pause(self, sleeve: str) -> None:
        if self.notifications is not None:
            name = "hunting" if sleeve == "hunt" else sleeve
            await self.notifications.clear(f"problem:{name}:safety_pause")
        async with self.ledger._db.session() as session:
            restart = await _latest_comparison_restart(session, sleeve)
        if restart is not None:
            await self._restart_warning(sleeve, restart.id)

    async def _safety_notice(self, sleeve, today, reason, value, high, history,
                             started, cfg, active, holdings=None, complete=True,
                             comparison_restart_id=None, valuation_days=None, valuation_symbols=()):
        # Notice producers are serialized by _notification_lock, independently
        # of trading. Skip queued old windows; if resume arrives during a send,
        # its queued _clear_pause runs next and removes/rearms the old warning.
        async with self.ledger._db.session() as session:
            restart = await _latest_comparison_restart(session, sleeve)
        if (restart.id if restart else None) != comparison_restart_id:
            return
        await self._build_safety_notice(sleeve, today, reason, value, high, history,
                                        started, cfg, active, holdings, complete,
                                        comparison_restart_id, valuation_days, valuation_symbols)

    async def _restart_warning(self, sleeve, restart_id):
        if restart_id is None:
            return
        name = "hunting" if sleeve == "hunt" else sleeve
        key = f"warn:{name}:underperformance"
        async with self.ledger._db.session() as session:
            previous = await session.scalar(select(EventRecord).where(
                EventRecord.source == "v2-monitor", EventRecord.event_type == "safety_warning",
                EventRecord.headline == key,
            ).order_by(EventRecord.id.desc()).limit(1))
            if previous and json.loads(previous.content_snippet).get("comparison_restart_id") == restart_id:
                return
        if self.notifications is not None:
            rearm = getattr(self.notifications, "rearm", None)
            if rearm is not None:
                await rearm(key)
            await self.notifications.add_summary_line(key, messages.Message("", kind="fragment"), priority=9)
        async with self.ledger._db.session() as session:
            session.add(EventRecord(source="v2-monitor", event_type="safety_warning",
                                    headline=key, acted_on=True,
                                    content_snippet=json.dumps({"warned": False,
                                                               "comparison_restart_id": restart_id})))
            await session.commit()

    async def _build_safety_notice(self, sleeve, today, reason, value, high, history,
                                    started, cfg, active, holdings, complete,
                                    comparison_restart_id, valuation_days=None, valuation_symbols=()):
        name = {"hold": "Hold", "hunt": "Hunting", "crypto": "Crypto"}[sleeve]
        fixed_list = sleeve == "crypto" and bool(self.cfg.crypto_swing.coins)
        await self._comparison_waiting(sleeve, today, started, bool(history))
        now = datetime.combine(today, datetime.min.time(), UTC)
        drop = (1 - value / high) * 100 if high > 0 else None
        first_value, first_market = history[0][1:] if history else (0, 0)
        own = (value / first_value - 1) * 100 if first_value > 0 else None
        market = (history[-1][2] / first_market - 1) * 100 if first_market > 0 and complete else None
        gap = market - own if own is not None and market is not None else None
        # Reset even while the new window is too young to issue a warning or
        # before its first close. Launch-to-date dashboard figures stay intact.
        await self._restart_warning(sleeve, comparison_restart_id)
        if (reason or not active) and self.notifications is not None:
            try:
                for rule in ("drawdown", "underperformance"):
                    await self.notifications.add_summary_line(f"warn:{name.lower()}:{rule}",
                        messages.Message("", kind="fragment"), priority=9)
            except Exception:
                logger.exception("Could not remove an expired safety warning")
        if reason:
            if holdings is None:
                try:
                    holdings = len(await self.ledger.positions(sleeve))
                except Exception:
                    logger.exception("Could not read holdings for safety notification")
            rule = ("valuation_missing" if reason == VALUATION_UNAVAILABLE_REASON else
                    reason if reason in ("drawdown", "underperformance") else "comparison_missing")
            await self._send(messages.sleeve_auto_paused(messages.SleeveAutoPausedFacts(
                strategy=name, rule=rule, now=now, value=value, high=high,
                limit=cfg.drawdown_pause_pct if rule == "drawdown" else cfg.underperform_pause_pts,
                drop_pct=drop, gap=gap, own_pct=own, market_pct=market,
                start_date=started, holdings=holdings,
                valuation_days=valuation_days, symbols=tuple(valuation_symbols),
                fixed_list=fixed_list,
            )))
            return
        if not active:
            return
        check_start = started + timedelta(days=cfg.underperform_after_days)
        for rule, amount, limit in (("drawdown", drop, cfg.drawdown_pause_pct),
                                    ("underperformance", gap, cfg.underperform_pause_pts)):
            if amount is None or limit <= 0:
                continue
            if rule == "underperformance" and today < check_start - timedelta(days=30):
                continue
            key = f"warn:{name.lower()}:{rule}"
            facts = {"strategy": name, "rule": rule, "now": now, "value": value,
                     "high": high, "limit": limit, "drop_pct": drop, "gap": gap,
                     "own_pct": own, "market_pct": market, "start_date": started,
                     "check_start": check_start if today < check_start else None,
                     "fixed_list": fixed_list}
            warning = messages.safety_early_warning(messages.SafetyEarlyWarningFacts(**facts))
            async with self.ledger._db.session() as session:
                previous = await session.scalar(select(EventRecord).where(
                    EventRecord.source == "v2-monitor", EventRecord.event_type == "safety_warning",
                    EventRecord.headline == key,
                ).order_by(EventRecord.id.desc()).limit(1))
                warned = bool(previous and json.loads(previous.content_snippet)["warned"])
                reset = warned and amount < limit / 3 - 1e-10
                crossing = not warned and amount >= limit * 2 / 3 - 1e-10
                if reset or crossing:
                    session.add(EventRecord(source="v2-monitor", event_type="safety_warning",
                                            headline=key, acted_on=True,
                                            content_snippet=json.dumps({"warned": crossing,
                                                "comparison_restart_id": comparison_restart_id
                                                if rule == "underperformance" else None})))
                    await session.commit()
            if reset and self.notifications is not None:
                rearm = getattr(self.notifications, "rearm", None)
                if rearm is not None:
                    await rearm(key)
            if crossing:
                await self._send(warning)
            if amount >= limit * 2 / 3 - 1e-10 and self.notifications is not None:
                await self.notifications.add_summary_line(key, messages.safety_early_warning(
                    messages.SafetyEarlyWarningFacts(**facts, summary=True)), priority=9)
            elif self.notifications is not None:
                await self.notifications.add_summary_line(key, messages.Message("", kind="fragment"), priority=9)

    async def _comparison_waiting(self, sleeve, today, started, has_baseline):
        if self.notifications is None:
            return
        name = {"hold": "Hold", "hunt": "Hunting", "crypto": "Crypto"}[sleeve]
        key = f"problem:{name.lower()}:comparison_waiting"
        if has_baseline:
            clear = getattr(self.notifications, "clear", None)
            if clear is not None:
                await clear(key)
        elif _elapsed_days(started, today) >= 14:
            report = getattr(self.notifications, "report", None)
            if report is not None:
                await report(key, "comparison_waiting", {
                    "domain": sleeve, "strategy": name, "days": 14,
                })

    async def check_comparison_waiting(self, sleeve, today):
        """Check even when a failed run could not save any valuation."""
        if sleeve == "hunt" and not self.cfg.hunt.enabled:
            return
        async with self.ledger._db.session() as session:
            account = await session.get(Sleeve, sleeve)
            if account is None:
                return
            if sleeve == "hunt" and await session.scalar(select(SleeveTransaction.id).where(
                SleeveTransaction.sleeve == sleeve).limit(1)) is None:
                return
            rows = list(await session.scalars(select(SleeveDaily).where(
                SleeveDaily.sleeve == sleeve).order_by(SleeveDaily.date)))
            complete_dates = None
            started = account.started_at
            if sleeve == "crypto":
                metadata = {row.headline.split(":", 1)[1]: json.loads(row.content_snippet)
                            for row in await session.scalars(select(EventRecord).where(
                                EventRecord.source == "v2-monitor",
                                EventRecord.event_type == "crypto_benchmark",
                            ).order_by(EventRecord.id))}
                rows = [row for row in rows if row.date in metadata]
                complete_dates = {date.fromisoformat(day) for day, info in metadata.items()
                                  if (info.get("market_complete") or info.get("benchmark_complete"))
                                  and info.get("value_complete", True)}
                if rows:
                    started = date.fromisoformat(rows[0].date)
            comparison = await _comparison(session, sleeve, _history(rows), started,
                                           complete_dates=complete_dates)
        await self._comparison_waiting(sleeve, today, comparison.start_date(sleeve),
                                       bool(comparison.history))

    async def _valuation_assessment(self, session, sleeve, today, symbols, *, record_skipped=False):
        """Persist consecutive dates; pre-fill/final calls and retries count once."""
        headline = f"{sleeve}:{today.isoformat()}"
        previous = await session.scalar(select(EventRecord).where(
            EventRecord.source == "v2-monitor", EventRecord.event_type == "valuation_assessment",
            EventRecord.headline.like(f"{sleeve}:%"), EventRecord.headline < headline,
        ).order_by(EventRecord.headline.desc(), EventRecord.id.desc()).limit(1))
        prior = json.loads(previous.content_snippet) if previous else {}
        preceding = today - timedelta(days=1)
        if sleeve != "crypto":
            while not is_trading_day(datetime.combine(preceding, datetime.min.time(), ET)):
                preceding -= timedelta(days=1)
        if prior.get("date") != preceding.isoformat():
            prior = {}
        symbols = sorted(set(symbols))
        counts = {symbol: prior.get("symbols", {}).get(symbol, 0) + 1 for symbol in symbols}
        days = prior.get("days", 0) + 1 if symbols or record_skipped else 0
        detail = {"date": today.isoformat(), "days": days, "symbols": counts}
        current = await session.scalar(select(EventRecord).where(
            EventRecord.source == "v2-monitor", EventRecord.event_type == "valuation_assessment",
            EventRecord.headline == headline,
        ).order_by(EventRecord.id.desc()).limit(1))
        if current is None or json.loads(current.content_snippet) != detail:
            session.add(EventRecord(source="v2-monitor", event_type="valuation_assessment",
                                    headline=headline, content_snippet=json.dumps(detail), acted_on=True))
        return days, [symbol for symbol, count in counts.items() if count >= VALUATION_WARNING_DAYS]

    async def _valuation_notice(self, sleeve, days, symbols):
        if self.notifications is None:
            return
        name = {"hold": "Hold", "hunt": "Hunting", "crypto": "Crypto"}[sleeve]
        key = f"problem:{name.lower()}:valuation_unavailable"
        if symbols:
            await self.notifications.report(key, "valuation_unavailable", {
                "domain": sleeve, "strategy": name, "days": days, "symbols": list(symbols),
            })
        else:
            clear = getattr(self.notifications, "clear", None)
            if clear is not None:
                await clear(key)

    async def _record_stock_unavailable(self, sleeve, today, prices):
        """A skipped stock close is still a required safety assessment."""
        if sleeve == "crypto" or not is_trading_day(datetime.combine(today, datetime.min.time(), ET)):
            return
        positions = await self.ledger.positions(sleeve)
        async with self.ledger._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            account = await session.get(Sleeve, sleeve)
            if account is None or today < _started(account):
                return
            rows = list(await session.scalars(select(SleeveDaily).where(
                SleeveDaily.sleeve == sleeve).order_by(SleeveDaily.date)))
            if rows and rows[-1].date >= today.isoformat():
                return
            missing = [p.symbol for p in positions if p.symbol not in prices]
            # Even a failed benchmark reconstruction must not silently skip every
            # assessment while positions remain. The daily record is unavailable.
            days, problem_symbols = await self._valuation_assessment(
                session, sleeve, today, missing, record_skipped=bool(positions))
            marks = dict(prices)
            for saved in await session.scalars(select(EventRecord).where(
                EventRecord.source == "v2-monitor", EventRecord.event_type == "daily_prices",
                EventRecord.headline.like(f"{sleeve}:%"),
                EventRecord.headline <= f"{sleeve}:{today.isoformat()}",
            ).order_by(EventRecord.headline.desc(), EventRecord.id.desc())):
                for symbol, price in json.loads(saved.content_snippet).items():
                    if math.isfinite(price) and price > 0:
                        marks.setdefault(symbol, price)
            # Stale marks are used only for drawdown, never to invent a complete
            # close or comparison. A position without a recorded mark uses its fill.
            value = account.cash + math.fsum(
                p.quantity * marks.get(p.symbol, p.avg_cost) for p in positions)
            if prices:
                # Keep usable partial marks for a later drawdown assessment,
                # without creating a daily value or a comparison checkpoint.
                previous_prices = await session.scalar(select(EventRecord.content_snippet).where(
                    EventRecord.source == "v2-monitor", EventRecord.event_type == "daily_prices",
                    EventRecord.headline == f"{sleeve}:{today.isoformat()}",
                ).order_by(EventRecord.id.desc()).limit(1))
                if previous_prices is None or json.loads(previous_prices) != prices:
                    session.add(EventRecord(source="v2-monitor", event_type="daily_prices",
                                            headline=f"{sleeve}:{today.isoformat()}",
                                            content_snippet=json.dumps(prices), acted_on=True))
            comparison = await _comparison(session, sleeve, _history(rows), account.started_at)
            thresholds = self.cfg.hunt if sleeve == "hunt" else self.cfg.hold
            history = _history(rows) + [(today, value, rows[-1].benchmark_index if rows else 100.)]
            reason = None
            if positions and account.state == "active":
                reason = switch_off_reason(history, account.peak_value, comparison.started,
                                           _close_at(sleeve, today), thresholds, comparison_history=[])
                if (not reason and days >= STOCK_VALUATION_EXIT_DAYS
                        and _elapsed_days(comparison.assessment_started, _close_at(sleeve, today))
                        >= thresholds.underperform_after_days):
                    reason = VALUATION_UNAVAILABLE_REASON
            if reason:
                account.state, account.state_reason = "paused", reason
                state_event = sleeve_state_event(sleeve, "paused", reason, value)
                session.add(state_event)
                writer = getattr(self.ledger, "trading_control", None)
                if writer is not None:
                    safety_intent = writer.automatic_pause(sleeve)
            await session.commit()
            if reason and writer is not None:
                writer.automatic_saved(sleeve, state_event.id, reason, intent=safety_intent)
        self._queue_notice(self._valuation_notice, sleeve, days, problem_symbols)
        self._queue_notice(self._safety_notice, sleeve, today, reason, value, account.peak_value,
                           comparison.history, comparison.start_date(sleeve), thresholds,
                           account.state == "active", len(positions), False, comparison.restart_id,
                           days, missing or [p.symbol for p in positions])

    async def record_day(self, sleeve: str, today: date) -> None:
        """Skip incomplete data; the unique daily row makes repeated cycles harmless."""
        async with self._lock:
            try:
                await self._record_day(sleeve, today)
            except Exception as exc:  # noqa: BLE001 - incomplete data must skip the whole day
                logger.warning("Skipping %s sleeve close on %s: %s", sleeve, today, exc)
                try:
                    await self._record_stock_unavailable(sleeve, today, getattr(exc, "prices", {}))
                except Exception:
                    logger.exception("Could not assess %s safety after an unavailable close", sleeve)
                self._queue_notice(self.check_comparison_waiting, sleeve, today)

    async def _record_day(self, sleeve: str, today: date) -> None:
        if sleeve == "crypto" and self.cfg.crypto_swing.enabled:
            return  # Crypto has a UTC daily path; never request Alpaca or halal data.
        if not is_trading_day(datetime.combine(today, datetime.min.time(), ET)):
            return
        async with self.ledger._db.session() as session:
            account = await session.get(Sleeve, sleeve)
            if account is None:
                raise ValueError("Sleeve ledger is not initialised")
            rows = list(await session.scalars(select(SleeveDaily).where(
                SleeveDaily.sleeve == sleeve).order_by(SleeveDaily.date)))
            if sleeve == "hunt" and await session.scalar(select(SleeveTransaction.id).where(
                SleeveTransaction.sleeve == sleeve).limit(1)) is None:
                return  # An unused hunt allocation is not a performance history.
            previous_comparison = await _comparison(session, sleeve, _history(rows), account.started_at)
            previous_complete = await session.scalar(select(EventRecord.content_snippet).where(
                EventRecord.source == "v2-monitor", EventRecord.event_type == "stock_benchmark",
                EventRecord.headline == (f"{sleeve}:{rows[-1].date}" if rows else ""),
            ).order_by(EventRecord.id.desc()).limit(1))
        if rows and rows[-1].date >= today.isoformat():
            return
        if today < _started(account):
            return
        if sleeve == "hunt":
            members = [self.cfg.hunt.benchmark_symbol]
        else:
            members = sorted({symbol for symbol, _ in await asyncio.to_thread(self.halal_list_fn)})
            if not members:
                raise ValueError("Halal benchmark list unavailable")
        positions = await self.ledger.positions(sleeve)
        previous = date.fromisoformat(rows[-1].date) if rows else today
        symbols = sorted(set(members) | {p.symbol for p in positions})
        lookback_days = max(2, (today - previous).days + 2)
        if sleeve == "hunt":
            frame, _ = await self.bars.daily_bars(symbols, lookback_days)
        else:
            frame = await self.bars.closes(symbols, lookback_days)
        if frame.empty:
            raise ValueError("Daily closes unavailable")
        frame = frame.copy()
        index = pd.DatetimeIndex(frame.index)
        if index.tz is not None:
            index = index.tz_convert(ET)
        frame.index = index.date
        if frame.index.has_duplicates:
            raise ValueError("Duplicate daily close dates")

        minimum_coverage = 1.0 if sleeve == "crypto" else STOCK_BENCHMARK_MIN_COVERAGE

        def closes_on(day: date, required: list[str]) -> dict[str, float]:
            if day not in frame.index:
                raise ValueError(f"Missing daily closes on {day}")
            if sleeve == "crypto":
                result = {symbol: float(frame.loc[day, symbol]) for symbol in required}
            else:
                result = {symbol: float(frame.loc[day, symbol]) for symbol in required
                          if symbol in frame.columns and pd.notna(frame.loc[day, symbol])
                          and math.isfinite(float(frame.loc[day, symbol]))
                          and float(frame.loc[day, symbol]) > 0}
            if (len(result) < len(required) * minimum_coverage
                    or any(not math.isfinite(price) or price <= 0 for price in result.values())):
                raise ValueError(f"Missing or invalid daily price on {day}")
            return result

        prices = {symbol: float(frame.loc[today, symbol]) for symbol in symbols
                  if today in frame.index and symbol in frame.columns
                  and pd.notna(frame.loc[today, symbol])
                  and math.isfinite(float(frame.loc[today, symbol]))
                  and float(frame.loc[today, symbol]) > 0}
        if (any(position.symbol not in prices for position in positions)
                or len(prices.keys() & set(members)) < len(members) * minimum_coverage):
            raise _IncompleteStockClose(prices)
        if sleeve == "hunt" and self.hunt_prices_fn is not None:
            await self.hunt_prices_fn(prices, datetime.combine(today, get_market_close(today), ET))
        benchmark = rows[-1].benchmark_index if rows else 100.0
        benchmark_complete = not previous_complete or json.loads(previous_complete)["benchmark_complete"]
        if rows:
            try:
                prior_closes = closes_on(previous, members)
                day = previous + timedelta(days=1)
                while day <= today:
                    if is_trading_day(datetime.combine(day, datetime.min.time(), ET)):
                        closes = closes_on(day, members)
                        benchmark = benchmark_step(benchmark, prior_closes, closes)
                        prior_closes = closes
                    day += timedelta(days=1)
            except ValueError:
                if previous_comparison.history:
                    # Retain the no-gap rule and today's usable drawdown marks.
                    raise _IncompleteStockClose(prices) from None
                # A fresh comparison needs only this complete close. Keep the
                # launch index unavailable rather than inventing missing returns.
                benchmark, benchmark_complete = rows[-1].benchmark_index, False
        value = await self.ledger.value(sleeve, prices)
        cash = await self.ledger.cash(sleeve)
        history = _history(rows) + [(today, value, benchmark)]
        async with self.ledger._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            if await session.get(SleeveDaily, (sleeve, today.isoformat())) is not None:
                return
            await self._valuation_assessment(session, sleeve, today, [])
            account = await session.get(Sleeve, sleeve)
            account.peak_value = max(account.peak_value, value)
            transactions = select(SleeveTransaction.id).where(SleeveTransaction.sleeve == sleeve)
            if sleeve != "hunt":
                transactions = transactions.where(SleeveTransaction.side.in_(("buy", "sell")))
            traded = await session.scalar(transactions.limit(1)) is not None
            # Inactive crypto cash retains the pre-swing reporting behaviour.
            thresholds = self.cfg.hunt if sleeve == "hunt" else self.cfg.hold
            comparison = await _comparison(session, sleeve, history, account.started_at)
            if comparison.history:
                base = comparison.history[0][2]
                comparison = _Comparison([(day, own, market / base * 100)
                                          for day, own, market in comparison.history],
                                         comparison.started, comparison.restart_id,
                                         comparison.assessment_started)
            reason = switch_off_reason(history, account.peak_value, comparison.started,
                                       _close_at(sleeve, today), thresholds,
                                       comparison_history=comparison.history) if (
                traded and account.state == "active"
            ) else None
            if reason:
                account.state, account.state_reason = "paused", reason
                state_event = sleeve_state_event(sleeve, "paused", reason, value)
                session.add(state_event)
                writer = getattr(self.ledger, "trading_control", None)
                if writer is not None:
                    safety_intent = writer.automatic_pause(sleeve)
            session.add(SleeveDaily(sleeve=sleeve, date=today.isoformat(), value=value,
                                    cash=cash, benchmark_index=benchmark))
            # Keep actual close prices with their snapshot without changing the Task 1 schema.
            session.add(EventRecord(source="v2-monitor", event_type="daily_prices",
                                    headline=f"{sleeve}:{today.isoformat()}",
                                    content_snippet=json.dumps(prices), acted_on=True))
            session.add(EventRecord(source="v2-monitor", event_type="stock_benchmark",
                                    headline=f"{sleeve}:{today.isoformat()}",
                                    content_snippet=json.dumps({"benchmark_complete": benchmark_complete}),
                                    acted_on=True))
            await session.commit()
            if reason and writer is not None:
                writer.automatic_saved(sleeve, state_event.id, reason, intent=safety_intent)
        skipped = sorted(set(members) - prices.keys())
        if skipped:
            logger.info("Skipped unpriced %s benchmark members on %s: %s%s", sleeve, today,
                        ", ".join(skipped[:10]), ", ..." if len(skipped) > 10 else "")
        self._queue_notice(self._valuation_notice, sleeve, 0, [])
        self._queue_notice(self._safety_notice, sleeve, today, reason, value,
                           account.peak_value, comparison.history, comparison.start_date(sleeve), thresholds,
                           traded and account.state == "active", len(positions), True,
                           comparison.restart_id)

    async def record_crypto_day(self, today: date, prices: dict[str, float], universe: list[str],
                                histories: dict, *, finalize: bool = True,
                                holdings_count: int | None = None,
                                value_complete: bool = True,
                                missing_valuation_symbols: list[str] | None = None) -> None:
        """Mark every UTC day, with raw-close basket/BTC indices and no stock provider.

        Before fills, apply the switch-off to the current valuation. Finalization
        records the post-fee account. Missing returns are recovered from later
        raw history when possible, including the saved closes used as baselines.
        """
        async with self._lock:
            value = await self.ledger.value("crypto", prices)
            cash = await self.ledger.cash("crypto")
            async with self.ledger._db.session() as session:
                coin_lists, coin_list_event = await _crypto_coin_lists(session, today, self.cfg.crypto_swing)
                metadata = {row.headline.split(":", 1)[1]: json.loads(row.content_snippet)
                            for row in await session.scalars(select(EventRecord).where(
                                EventRecord.source == "v2-monitor",
                                EventRecord.event_type == "crypto_benchmark",
                            ).order_by(EventRecord.id))}
                rows = [row for row in await session.scalars(select(SleeveDaily).where(
                    SleeveDaily.sleeve == "crypto", SleeveDaily.date < today.isoformat(),
                ).order_by(SleeveDaily.date)) if row.date in metadata]
            start = date.fromisoformat(rows[0].date) if rows else today
            closes = {symbol: {c.timestamp.date(): c.close for c in bars}
                      for symbol, bars in histories.items()}
            membership = {}
            day, members, membership_month, list_index, active_list = start, None, None, 0, None
            while day <= today:
                key_day = day.isoformat()
                while list_index < len(coin_lists) and coin_lists[list_index][0] <= day:
                    active_list = coin_lists[list_index][1]
                    list_index += 1
                known = universe if day == today else metadata.get(key_day, {}).get("universe")
                if known is not None:
                    members, membership_month = known, key_day[:7]
                membership[day] = ([coin + "/USDT" for coin in active_list["coins"]]
                                   if active_list and active_list["mode"] == "fixed"
                                   else members if membership_month == key_day[:7] else None)
                day += timedelta(days=1)

            def returns_for(symbols, day):
                returns = []
                for symbol in symbols:
                    prices_by_day = closes.get(symbol, {})
                    current = prices_by_day.get(day - timedelta(days=1))
                    previous = prices_by_day.get(day - timedelta(days=2))
                    if any(price is None or not math.isfinite(price) or price <= 0
                           for price in (current, previous)):
                        return None
                    returns.append(current / previous - 1)
                return math.fsum(returns) / len(returns) if returns else None

            def market_complete(symbols, day):
                return bool(symbols) and all(
                    (price := closes.get(symbol, {}).get(day - timedelta(days=1))) is not None
                    and math.isfinite(price) and price > 0 for symbol in symbols)

            def index_through_today(bitcoin=False):
                key = "btc_complete" if bitcoin else "benchmark_complete"
                saved = {row.date: row for row in rows}
                index, continuous, complete = 100.0, True, False
                repairs = {}
                day = start
                while day <= today:
                    key_day = day.isoformat()
                    row = saved.get(key_day)
                    if row is not None and metadata[key_day].get(key):
                        # Saved complete checkpoints remain usable when older raw
                        # candles have aged out of the provider's history.
                        index = row.btc_index if bitcoin else row.benchmark_index
                        continuous = complete = True
                    else:
                        change = (returns_for(["BTC/USDT"] if bitcoin else membership[day], day)
                                  if bitcoin or membership[day]
                                  else None)
                        if day == start:
                            # Launch is anchored at 100, without a pre-launch return.
                            complete = change is not None
                        elif continuous and change is not None:
                            index *= 1 + change
                            complete = True
                        else:
                            continuous = complete = False
                        if complete and row is not None:
                            repairs[key_day] = index
                    day += timedelta(days=1)
                return index, complete, repairs

            benchmark, complete, benchmark_repairs = index_through_today()
            btc_index, btc_complete, btc_repairs = index_through_today(bitcoin=True)
            for row in rows:
                if row.date in benchmark_repairs:
                    row.benchmark_index = benchmark_repairs[row.date]
                    metadata[row.date]["benchmark_complete"] = True
                if row.date in btc_repairs:
                    row.btc_index = btc_repairs[row.date]
                    metadata[row.date]["btc_complete"] = True
            history = [(date.fromisoformat(r.date), r.value, r.benchmark_index)
                       for r in rows] + [(today, value, benchmark)]
            metadata_repairs = set(benchmark_repairs) | set(btc_repairs)
            complete_dates = set()
            for row in rows:
                info = metadata[row.date]
                day = date.fromisoformat(row.date)
                local_complete = (info.get("market_complete") or info.get("benchmark_complete")
                                  or market_complete(info.get("universe"), day))
                if local_complete and not info.get("market_complete"):
                    info["market_complete"] = True
                    metadata_repairs.add(row.date)
                if local_complete and info.get("value_complete", True):
                    complete_dates.add(day)
            today_market_complete = market_complete(universe, today)
            if finalize and today_market_complete and value_complete:
                complete_dates.add(today)
            async with self.ledger._db.session() as session:
                await session.execute(text("BEGIN IMMEDIATE"))
                if coin_list_event is not None:
                    session.add(coin_list_event)
                comparison = await _comparison(session, "crypto", history, start,
                                               complete_dates=complete_dates)
                comparison_complete = False
                comparison_indices = {}
                if comparison.history:
                    baseline = comparison.history[0][0]
                    baseline_key = baseline.isoformat()
                    baseline_global = metadata.get(baseline_key, {}).get("benchmark_complete")
                    baseline_index = comparison.history[0][2]
                    index, continuous = 100.0, True
                    day = baseline
                    saved = {row.date: row for row in rows}
                    while day <= today:
                        key_day = day.isoformat()
                        info = metadata.get(key_day, {})
                        checkpoint = (info.get("comparison_baseline") == baseline_key
                                      and info.get("comparison_restart_id") == comparison.restart_id
                                      and info.get("comparison_complete"))
                        if day == baseline:
                            index, continuous = 100.0, True
                        elif checkpoint:
                            index, continuous = info["comparison_index"], True
                        elif baseline_global and info.get("benchmark_complete") and key_day in saved:
                            index = saved[key_day].benchmark_index / baseline_index * 100
                            continuous = True
                        else:
                            change = returns_for(membership[day], day) if membership[day] else None
                            if continuous and change is not None:
                                index *= 1 + change
                            else:
                                continuous = False
                        comparison_indices[day] = index
                        if key_day in saved and continuous:
                            updated = {"comparison_baseline": baseline_key,
                                       "comparison_restart_id": comparison.restart_id,
                                       "comparison_index": index, "comparison_complete": True}
                            if any(info.get(key) != val for key, val in updated.items()):
                                info.update(updated)
                                metadata_repairs.add(key_day)
                        day += timedelta(days=1)
                    comparison_complete = continuous
                    comparison = _Comparison([(day, own, comparison_indices[day])
                                              for day, own, _ in comparison.history],
                                             comparison.started, comparison.restart_id,
                                             comparison.assessment_started)
                for day in metadata_repairs:
                    row = await session.get(SleeveDaily, ("crypto", day))
                    if day in benchmark_repairs:
                        row.benchmark_index = benchmark_repairs[day]
                    if day in btc_repairs:
                        row.btc_index = btc_repairs[day]
                    session.add(EventRecord(source="v2-monitor", event_type="crypto_benchmark",
                                            headline=f"crypto:{day}",
                                            content_snippet=json.dumps(metadata[day]), acted_on=True))
                missing_symbols = sorted(set(missing_valuation_symbols or []))
                if not value_complete and missing_valuation_symbols is None:
                    missing_symbols = [p.symbol for p in await self.ledger.positions("crypto")]
                valuation_days, problem_symbols = await self._valuation_assessment(
                    session, "crypto", today, missing_symbols if not value_complete else [])
                account = await session.get(Sleeve, "crypto")
                account.peak_value = max(account.peak_value, value)
                reason = None
                if account.state == "active":
                    # An incomplete benchmark cannot manufacture underperformance.
                    reason = switch_off_reason(history, account.peak_value, comparison.started,
                                               _close_at("crypto", today), self.cfg.crypto_swing,
                                               comparison_history=comparison.history
                                               if comparison_complete and value_complete else [])
                    assessment_due = (_elapsed_days(comparison.assessment_started, _close_at("crypto", today))
                                      >= self.cfg.crypto_swing.underperform_after_days)
                    if (not reason and not value_complete and assessment_due
                            and valuation_days >= self.cfg.crypto_swing.missing_data_exit_days
                            + CRYPTO_VALUATION_GRACE_DAYS):
                        reason = VALUATION_UNAVAILABLE_REASON
                    market_available = comparison_complete if comparison.history else today_market_complete
                    if (not reason and not market_available
                            and _elapsed_days(comparison.assessment_started, _close_at("crypto", today))
                            >= self.cfg.crypto_swing.underperform_after_days):
                        reason = "benchmark unavailable at required assessment"
                if reason:
                    account.state, account.state_reason = "paused", reason
                    state_event = sleeve_state_event("crypto", "paused", reason, value)
                    session.add(state_event)
                    writer = getattr(self.ledger, "trading_control", None)
                    if writer is not None:
                        safety_intent = writer.automatic_pause("crypto")
                if finalize:
                    row = await session.get(SleeveDaily, ("crypto", today.isoformat()))
                    if row is None:
                        row = SleeveDaily(sleeve="crypto", date=today.isoformat())
                        session.add(row)
                    row.value, row.cash = value, cash
                    row.benchmark_index, row.btc_index = benchmark, btc_index
                    session.add(EventRecord(source="v2-monitor", event_type="daily_prices",
                                            headline=f"crypto:{today.isoformat()}",
                                            content_snippet=json.dumps(prices), acted_on=True))
                    session.add(EventRecord(source="v2-monitor", event_type="crypto_benchmark",
                                            headline=f"crypto:{today.isoformat()}",
                                            content_snippet=json.dumps({"benchmark_complete": complete,
                                                "btc_complete": btc_complete, "universe": universe,
                                                "value_complete": value_complete,
                                                "market_complete": today_market_complete,
                                                "comparison_complete": comparison_complete,
                                                "comparison_index": comparison_indices.get(today),
                                                "comparison_baseline": comparison.history[0][0].isoformat()
                                                if comparison.history else None,
                                                "comparison_restart_id": comparison.restart_id}),
                                            acted_on=True))
                await session.commit()
                if reason and writer is not None:
                    writer.automatic_saved("crypto", state_event.id, reason, intent=safety_intent)
            self._queue_notice(self._valuation_notice, "crypto", valuation_days, problem_symbols)
            self._queue_notice(self._safety_notice, "crypto", today, reason, value,
                               account.peak_value, comparison.history, comparison.start_date("crypto"),
                               self.cfg.crypto_swing, account.state == "active", holdings_count,
                               comparison_complete and value_complete, comparison.restart_id,
                               valuation_days, missing_symbols)

    async def summaries(self) -> list[dict]:
        """Recorded valuations, marking first-day holdings when quotes are complete."""
        snapshots = []
        async with self.ledger._db.session() as session:
            accounts = list(await session.scalars(select(Sleeve).order_by(Sleeve.name)))
            for account in accounts:
                rows = list(await session.scalars(select(SleeveDaily).where(
                    SleeveDaily.sleeve == account.name).order_by(SleeveDaily.date)))
                metadata = {}
                if account.name == "crypto" and self.cfg.crypto_swing.enabled:
                    metadata = {row.headline.split(":", 1)[1]: json.loads(row.content_snippet)
                                for row in await session.scalars(select(EventRecord).where(
                                    EventRecord.source == "v2-monitor",
                                    EventRecord.event_type == "crypto_benchmark",
                                ).order_by(EventRecord.id))}
                    rows = [row for row in rows if row.date in metadata]
                elif account.name != "crypto":
                    metadata = {row.headline.split(":", 1)[1]: json.loads(row.content_snippet)
                                for row in await session.scalars(select(EventRecord).where(
                                    EventRecord.source == "v2-monitor",
                                    EventRecord.event_type == "stock_benchmark",
                                    EventRecord.headline.like(f"{account.name}:%"),
                                ).order_by(EventRecord.id))}
                latest = rows[-1] if rows else None
                prices = {}
                if latest:
                    payload = await session.scalar(select(EventRecord.content_snippet).where(
                        EventRecord.source == "v2-monitor", EventRecord.event_type == "daily_prices",
                        EventRecord.headline == f"{account.name}:{latest.date}",
                    ).order_by(EventRecord.id.desc()).limit(1))
                    if payload:
                        prices = json.loads(payload)
                positions = list(await session.scalars(select(SleevePosition).where(
                    SleevePosition.sleeve == account.name).order_by(SleevePosition.symbol)))
                snapshots.append((account, rows, metadata, prices, positions))

        # Release every database read before waiting on the shared quote cache/network.
        result = []
        for account, rows, metadata, prices, positions in snapshots:
            latest = rows[-1] if rows else None
            value = latest.value if latest else (account.cash if not positions else None)
            if latest is None and positions:
                provider = self.crypto_market if account.name == "crypto" else self.bars
                prices = await cached_prices(provider, [p.symbol for p in positions])
                if all(p.symbol in prices for p in positions):
                    value = account.cash + math.fsum(p.quantity * prices[p.symbol]
                                                   for p in positions)
            returns = (latest.value / rows[0].value - 1) * 100 if (
                latest and rows[0].value > 0) else None
            benchmark = (latest.benchmark_index / rows[0].benchmark_index - 1) * 100 if (
                len(rows) >= 2 and rows[0].benchmark_index > 0) else None
            btc_return = None
            complete = metadata.get(latest.date, {}).get("benchmark_complete") if latest else None
            if metadata and latest:
                meta = metadata[latest.date]
                if not complete:
                    benchmark = None
                if len(rows) >= 2 and meta.get("btc_complete") and rows[0].btc_index and latest.btc_index:
                    btc_return = (latest.btc_index / rows[0].btc_index - 1) * 100
            peak, worst = account.budget, 0.0
            for row in rows:
                peak = max(peak, row.value)
                if peak > 0:
                    worst = max(worst, (1 - row.value / peak) * 100)
            result.append({
                "name": account.name, "value": value, "cash": account.cash,
                "state": "paused" if sleeve_control(self.ledger, account.name).paused else account.state,
                "state_reason": sleeve_control(self.ledger, account.name).reason
                if sleeve_control(self.ledger, account.name).paused
                else account.state_reason,
                "return_pct": returns, "benchmark_return_pct": benchmark,
                "relative_return_pts": returns - benchmark if (
                    returns is not None and benchmark is not None) else None,
                "btc_return_pct": btc_return, "benchmark_complete": complete,
                "drawdown_pct": max(0.0, (1 - value / account.peak_value) * 100) if (
                    value is not None and account.peak_value > 0) else None,
                "max_drawdown_pct": worst if rows else None,
                "recorded_date": latest.date if latest else None,
                "positions": [{"symbol": p.symbol, "quantity": p.quantity,
                               "avg_cost": p.avg_cost, "last_price": prices.get(p.symbol)}
                              for p in positions],
            })
        return result

    async def prepare_resume(self, sleeve: str) -> float:
        """Read current holdings and the valuation used to re-base the high."""
        positions = await self.ledger.positions(sleeve)
        provider = self.crypto_market if sleeve == "crypto" else self.bars
        if positions and provider is None:
            raise ValueError("Crypto market unavailable; sleeve stays paused")
        prices = await provider.last_prices([p.symbol for p in positions]) if positions else {}
        for position in positions:
            price = prices.get(position.symbol)
            if price is None or not math.isfinite(price) or price <= 0:
                error = ValueError(f"Missing current price for {position.symbol}; sleeve stays paused")
                error.cause_code, error.symbol = "prices", position.symbol
                raise error
        return await self.ledger.value(sleeve, prices)

    async def resume(self, sleeve: str) -> float:
        """Compatibility entry point; only the shared worker changes control state."""
        from mrmrktkt.dashboard.controls import change_sleeve_state

        result = await change_sleeve_state(self, sleeve, resume=True)
        if result.get("status") not in ("saved", "not_paused"):
            raise ValueError(result["detail"])
        return result["value"]

    async def monthly_report(self) -> None:
        """Monthly delivery belongs to the independent notification clock."""
