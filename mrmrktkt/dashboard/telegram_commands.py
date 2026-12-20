"""Read-only v2 command facts, plus the existing shared pause controls.

All owner-facing text lives in messages. The notifier bounds this adapter's reads
and contains failures, independently of either trading engine.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta
from math import fsum, isfinite
from zoneinfo import ZoneInfo

from sqlalchemy import select

from mrmrktkt.core.scheduler import ET, get_market_phase, is_trading_day
from mrmrktkt.dashboard import messages as m
from mrmrktkt.dashboard.controls import change_sleeve_state, set_global_paused
from mrmrktkt.dashboard.notification_snapshots import (
    MorningSnapshots,
    _change,
    _payload,
    _utc,
)
from mrmrktkt.dashboard.v2_views import (
    _client_run,
    crypto_view,
    hold_view,
    next_rebalance_date,
)
from mrmrktkt.sleeves.price_cache import cached_prices
from mrmrktkt.storage.models import EventRecord, Sleeve, SleeveTransaction, ThesisEvent

logger = logging.getLogger(__name__)
ZONE = ZoneInfo("Asia/Riyadh")
LABELS = {"hold": "Hold", "crypto": "Crypto", "hunt": "Hunting"}
ALIASES = {"status": "money", "today": "money", "performance": "money", "sleeves": "money",
           "positions": "stocks", "theses": "hunting", "judge": "hunting"}
MENU = (("money", "Your money and today's change"), ("stocks", "Your stocks"),
        ("crypto", "Your coins and their trends"), ("trades", "Recent trades"),
        ("health", "Bot health and open problems"), ("pause", "Pause all buying"),
        ("resume", "Resume buying"), ("help", "Commands and message guide"))
MENU += (("inbox", "Things that need you"),)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def _sum(values):
    values = list(values)
    return fsum(values) if all(_number(value) for value in values) else None


def _rows(positions):
    return tuple(m.HoldingRow(symbol=row.get("symbol", row.get("pair", "")),
                              value=row.get("value"), pct=row.get("pnl_pct")) for row in positions)


def _session(day):
    return is_trading_day(datetime.combine(day, time(12), ET))


def _stock_next(now, *, at=time(10)):
    day = now.astimezone(ET).date()
    when = datetime.combine(day, at, ET)
    if when <= now:
        day += timedelta(days=1)
    while not _session(day):
        day += timedelta(days=1)
    return datetime.combine(day, at, ET)


def _days(opened, now):
    if not opened:
        return None
    day, end = _utc(opened).astimezone(ET).date(), _utc(now).astimezone(ET).date()
    count = 0
    while day < end:
        day += timedelta(days=1)
        count += _session(day)
    return count


class V2Commands:
    def __init__(self, bootstrap, notifier):
        self.b, self.notifier = bootstrap, notifier

    @property
    def hunting_enabled(self):
        return bool(self.b.config.v2.hunt.enabled)

    def now(self):
        return self.b.notifications.now()

    def morning(self):
        centre = self.b.notifications
        if getattr(centre, "morning", None) is None:
            centre.morning = MorningSnapshots(self.b.db, self.b.config, self.now, self.b)
        return centre.morning

    async def accounts(self):
        from mrmrktkt.sleeves.ledger import sleeve_control

        async with self.b.db.session() as session:
            accounts = {row.name: row for row in await session.scalars(select(Sleeve))}
        for name, account in accounts.items():
            control = sleeve_control(self.b.sleeve_ledger, name)
            if control.paused:
                account.state, account.state_reason = "paused", control.reason
        return accounts

    async def events(self):
        async with self.b.db.session() as session:
            return list(await session.scalars(select(EventRecord).where(
                EventRecord.source.in_(("v2-monitor", "v2-hold", "v2-crypto", "v2-hunt", "v2-controls")),
            ).order_by(EventRecord.id)))

    @staticmethod
    def latest(events, source, kind, prefix=None):
        rows = [row for row in events if row.source == source and row.event_type == kind
                and (prefix is None or row.headline.startswith(prefix))]
        return _payload(rows[-1]) if rows else {}

    def rebalance(self, events):
        today = self.now().astimezone(ET).date()
        complete = any(row.source == "v2-hold" and row.event_type == "rebalance_complete"
                       and row.headline == today.strftime("%Y%m") and row.acted_on for row in events)
        return date.fromisoformat(next_rebalance_date(today, complete))

    async def valuations(self, accounts, events):
        try:
            summaries = {row["name"]: row for row in await asyncio.wait_for(
                self.b.sleeve_monitor.summaries(), 1,
            )}
        except Exception:
            logger.exception("Command valuation summaries unavailable")
            summaries = {}
        result = {}
        live_stocks = get_market_phase(self.now()).value == "market_open"
        for name in LABELS:
            account = accounts.get(name)
            if account is None:
                result[name] = {"value": None, "cash": None, "positions": [], "prices": {}, "stale": False}
                continue
            cash, positions = await self.b.sleeve_ledger.snapshot(name)
            saved = self.latest(events, "v2-monitor", "daily_prices", name + ":")
            prices, stale = saved, False
            if positions and (name == "crypto" or live_stocks):
                provider = self.b.crypto_swing_market if name == "crypto" else self.b.sleeve_monitor.bars
                try:
                    live = await asyncio.wait_for(
                        cached_prices(provider, [row.symbol for row in positions]), 1,
                    )
                    if not all(_number(live.get(row.symbol)) and live[row.symbol] > 0 for row in positions):
                        raise ValueError("Incomplete command valuation")
                    prices = live
                except Exception:
                    logger.exception("Live command prices unavailable for %s", name)
                    stale = True
            latest = summaries.get(name, {})
            complete = all(_number(prices.get(row.symbol)) and prices[row.symbol] > 0 for row in positions)
            if complete:
                value = cash + fsum(row.quantity * prices[row.symbol] for row in positions)
            else:
                value, stale = None, True
            result[name] = {**latest, "value": value, "cash": cash,
                            "positions": [asdict(row) for row in positions], "prices": prices, "stale": stale}
        return result

    @staticmethod
    def changes_control(command):
        return command in ("pause", "resume") or command.startswith(("pause_", "resume_"))

    async def execute(self, command, args):
        command = ALIASES.get(command, command)
        if command == "help":
            return m.cmd_help(m.CmdHelpFacts(hunting_enabled=self.hunting_enabled))
        if command == "start":
            return m.start_welcome(m.StartWelcomeFacts(
                hunting_enabled=self.hunting_enabled, account_type=self.b.config.account_type,
                crypto_enabled=self.b.config.v2.crypto_swing.enabled,
                crypto_mode=self.b.config.v2.crypto_swing.mode,
            ))
        if command == "signals":
            return m.cmd_signals()
        if command == "health":
            return await self.health()
        if command == "inbox":
            return await self.inbox()
        if command.startswith("done_"):
            number = command.removeprefix("done_")
            if number.isascii() and number.isdigit() and len(number) <= 18:
                return await self.request_done(int(number))
            return m.cmd_request_done(None)
        if command in ("pause", "resume"):
            return await self.global_pause(command)
        if command.startswith(("pause_", "resume_")):
            action, name = command.split("_", 1)
            if name == "sleeve":
                name = args[0].lower() if len(args) == 1 else ""
            if name in ("hold", "crypto", "hunt", "hunting", ""):
                return await self.strategy_pause(name, resume=action == "resume")
            if command in ("pause_sleeve", "resume_sleeve"):
                return await self.strategy_pause("", resume=action == "resume")
        if command == "thesis" or command.startswith("idea_"):
            number = command.removeprefix("idea_") if command.startswith("idea_") else (args[0] if len(args) == 1 else "")
            if number.isdigit():
                return await self.idea(int(number))
            return m.unknown_command(m.UnknownCommandFacts(command="/" + command, hunting_enabled=self.hunting_enabled))
        if command in ("money", "stocks", "crypto", "trades", "hunting"):
            return await getattr(self, command)()
        return m.unknown_command(m.UnknownCommandFacts(command="/" + command, hunting_enabled=self.hunting_enabled))

    async def money(self):
        now = self.now()
        accounts, events = await self.accounts(), await self.events()
        values = await self.valuations(accounts, events)
        baseline = await self.morning().command_baseline()
        snapshots = {name: m.StrategySnapshot(value=row["value"], cash=row["cash"],
            change=m.Change(_change(row["value"], baseline["strategies"][name]["value"]).amount),
            enabled=name != "hunt" or self.hunting_enabled) for name, row in values.items()}
        total = _sum(row["value"] for row in values.values())
        local = now.astimezone(ET)
        market = "closed" if not _session(local.date()) else "before_open" if local.time() < time(9, 30) else "open"
        attention = []
        for problem in self.b.notifications.open_problems():
            attention.append(m.CommandAttention(kind="problem" if problem.get("level") == "alarm" else "warning",
                strategy=LABELS.get(problem.get("domain"), "Hold"), cause_code=problem.get("cause", "unknown")))
        if self.b.notifications.pause_state().get("paused"):
            attention.append(m.CommandAttention(kind="global"))
        for name, account in accounts.items():
            if account.state == "paused" and (name != "hunt" or self.hunting_enabled):
                attention.append(m.CommandAttention(kind="manual" if account.state_reason == "manual" else "safety",
                    strategy=LABELS[name], drop_pct=values[name].get("drawdown_pct")))
        started = min((_utc(row.started_at) for row in accounts.values()), default=None)
        launch_base = all("value_date" in row and row["value_date"] is None
                          for row in baseline["strategies"].values())
        first = launch_base or bool(started and started >= datetime.combine(
            date.fromisoformat(baseline["date"]), time(8), ZONE))
        return m.cmd_status(m.CmdStatusFacts(now=now, total=total,
            today=_change(total, baseline["total"]), hold=snapshots["hold"], crypto=snapshots["crypto"],
            hunting=snapshots["hunt"], launch_date=started,
            since=_change(total, _sum(row.budget for row in accounts.values())),
            hold_gap=values["hold"].get("relative_return_pts"), crypto_gap=values["crypto"].get("relative_return_pts"),
            market=market, market_open=datetime.combine(local.date(), time(9, 30), ET), first_day=first,
            no_coins=first and not values["crypto"]["positions"],
            prices_stale=values["hold"]["stale"] or (self.hunting_enabled and values["hunt"]["stale"]),
            crypto_prices_stale=values["crypto"]["stale"],
            attention=tuple(attention)))

    async def stocks(self):
        accounts, events = await self.accounts(), await self.events()
        values = await self.valuations(accounts, events)
        row, account = values["hold"], accounts.get("hold")
        view = hold_view(row["positions"], row["prices"], {}, today=self.now().date(),
                         month_complete=False, cash=row["cash"])
        hunting = values["hunt"]
        hunt_view = hold_view(hunting["positions"], hunting["prices"], {}, today=self.now().date(),
                              month_complete=False, cash=hunting["cash"])
        return m.cmd_positions(m.CmdPositionsFacts(now=self.now(), value=row["value"],
            since=_change(row["value"], account.budget if account else None),
            launch_date=_utc(account.started_at) if account else None, holdings=_rows(view["positions"]),
            stock_count=len(row["positions"]), stocks_value=_sum(item["value"] for item in view["positions"]),
            cash=row["cash"], next_rebalance=self.rebalance(events), prices_stale=row["stale"],
            hunting_enabled=self.hunting_enabled, hunting_holdings=_rows(hunt_view["positions"]),
            hunting_value=_sum(item["value"] for item in hunt_view["positions"])))

    async def crypto(self):
        accounts, events = await self.accounts(), await self.events()
        row = (await self.valuations(accounts, events))["crypto"]
        account = accounts.get("crypto")
        state = self.latest(events, "v2-crypto", "state")
        report = self.latest(events, "v2-crypto", "daily_report")
        view = crypto_view(row["positions"], row["prices"], state, report, enabled=True,
                           mode=self.b.config.v2.crypto_swing.mode,
                           cfg=self.b.config.v2.crypto_swing,
                           assets=getattr(getattr(self.b, "crypto_swing_sleeve", None),
                                          "position_assets", {}))
        paused = "manual" if account and account.state_reason == "manual" else "safety"
        return m.cmd_crypto(m.CmdCryptoFacts(now=self.now(), value=row["value"],
            since=_change(row["value"], account.budget if account else None),
            launch_date=_utc(account.started_at) if account else None, holdings=_rows(view["positions"]),
            coins_held=len(view["positions"]), cash=row["cash"], max_coins=self.b.config.v2.crypto_swing.max_positions,
            gap=row.get("relative_return_pts"), bitcoin_pct=row.get("btc_return_pct"),
            trends=tuple(m.CoinTrend(symbol=item["pair"],
                trend={"bull": "up", "bear": "down"}.get(item["state"], "no_data"),
                days=int(item["days_since_flip"]) if item["days_since_flip"] is not None else None,
                held=item["held"]) for item in view["universe"]),
            up_count=sum(item["state"] == "bull" for item in view["universe"]),
            universe_count=len(view["universe"]) or 20,
            entry_mode=view["rule"]["mode"],
            paused=paused if account and account.state == "paused" else None,
            failed=bool(report.get("aborted_reason")), cause_code=report.get("cause_code", "unknown"),
            prices_stale=row["stale"],
            not_bought=tuple(m.CoinNotBought(symbol=symbol, cause_code=reason)
                for symbol, reason in ({symbol: m.legacy_cause_code(reason, domain="crypto_skip")
                    for symbol, reason in report.get("skipped", {}).items()} | report.get("skipped_codes", {})).items())))

    async def trades(self):
        async with self.b.db.session() as session:
            transactions = list(await session.scalars(select(SleeveTransaction).order_by(SleeveTransaction.at, SleeveTransaction.id)))
            idea_events = list(await session.scalars(select(ThesisEvent).where(
                ThesisEvent.kind.in_(("fill", "entry_plan", "close_plan")),
            ).order_by(ThesisEvent.id)))
        ideas = {event.detail.get("transaction_id"): event.thesis_id
                 for event in idea_events if event.kind == "fill"}
        positions, grouped, runs = {}, {}, {}
        cutoff = self.now() - timedelta(days=30)
        events = await self.events()
        intents = {event.headline: _payload(event) for event in events if event.event_type == "order_intent"}
        for event in idea_events:
            if event.kind in ("entry_plan", "close_plan"):
                operation = "entry" if event.kind == "entry_plan" else "close"
                for order in event.detail.get("orders") or []:
                    if order.get("client_order_id"):
                        runs[order["client_order_id"]] = f"{event.thesis_id}-{operation}"
        for event in events:
            data = _payload(event)
            if event.event_type == "order_intent" and data.get("run_id"):
                runs[event.headline] = str(data["run_id"])
            elif event.source == "v2-hold" and event.event_type == "rebalance_snapshot":
                run = str(data.get("run_id") or data.get("date") or event.headline)
                for fill in (data.get("report") or {}).get("fills") or []:
                    if fill.get("client_order_id"):
                        runs[fill["client_order_id"]] = run
            elif event.source == "v2-crypto" and event.event_type == "daily_report":
                run = str(data.get("date") or event.headline).replace("-", "")
                for fill in [*(data.get("buys") or []), *(data.get("sells") or [])]:
                    if fill.get("client_order_id"):
                        runs[fill["client_order_id"]] = run
        for tx in transactions:
            key = tx.sleeve, tx.symbol
            quantity, cost, known = positions.get(key, (0.0, 0.0, True))
            basis = None
            if tx.side == "adjustment":
                positions[key] = tx.filled_qty_total, cost, known and quantity > 0
                continue
            amount = tx.quantity * tx.price
            if tx.side == "buy":
                if quantity == 0:
                    known = True
                quantity, cost = quantity + tx.quantity, cost + amount + tx.fees
                amount += tx.fees
            elif tx.side == "sell":
                basis = cost * tx.quantity / quantity if quantity > 0 and quantity + 1e-8 >= tx.quantity and known else None
                if quantity > 0:
                    cost *= max(0.0, quantity - tx.quantity) / quantity
                known = known and quantity + 1e-8 >= tx.quantity
                quantity = max(0.0, quantity - tx.quantity)
                amount -= tx.fees
            else:
                continue
            positions[key] = quantity, cost, known
            if _utc(tx.at) < cutoff or tx.quantity <= 0:
                continue
            reason = intents.get(tx.client_order_id, {}).get("reason") or tx.note
            group = "Crypto" if tx.sleeve == "crypto" else "Hunting" if tx.sleeve == "hunt" else "halal" if reason == "exit_off_list" else "rebalance"
            run = runs.get(tx.client_order_id) or _client_run(tx.client_order_id, tx.sleeve, tx.symbol)
            # Without run evidence, only combine the same order's partial fills.
            run = run or (f"order:{tx.client_order_id}" if tx.client_order_id else f"transaction:{tx.id}")
            idea_id = ideas.get(tx.id)
            row = grouped.setdefault((tx.sleeve, run, group, tx.side, tx.symbol, idea_id),
                                     {"at": _utc(tx.at), "amounts": [], "bases": []})
            row["at"] = _utc(tx.at)
            row["amounts"].append(amount)
            row["bases"].append(basis)
        rows = []
        for (_, run, group, side, symbol, idea_id), row in grouped.items():
            amount, basis = _sum(row["amounts"]), _sum(row["bases"])
            pct = (amount / basis - 1) * 100 if side == "sell" and basis and basis > 0 else None
            rows.append(m.TradeRow(at=row["at"], group=group, side="Bought" if side == "buy" else "Sold",
                                  symbol=symbol, amount=amount, pct=pct, idea_id=idea_id, run_id=run))
        return m.cmd_trades(m.CmdTradesFacts(now=self.now(), trades=tuple(rows), next_rebalance=self.rebalance(events)))

    async def health(self):
        centre, now = self.b.notifications, self.now()
        open_problems, problems = centre.open_problems(), []
        for row in open_problems:
            facts = row.get("facts") or {}
            kind = facts.get("health_check")
            kind = "crypto" if row.get("domain") == "crypto" else "disk" if kind == "disk_space" else kind if kind in ("disk", "memory") else "stock" if row.get("domain") in ("hold", "hunt") else "other"
            problems.append(m.HealthProblem(kind=kind, severity="alarm" if row.get("level") == "alarm" else "warning",
                since=_utc(row["first_seen"]) if row.get("first_seen") else None,
                cause_code=row.get("cause", "unknown"), symbol=facts.get("symbol"), amount_gb=facts.get("free_gb"),
                symbols=tuple(facts.get("symbols", ())), days=facts.get("days"),
                tries=facts.get("tries"), strategy=facts.get("strategy") if facts.get("strategy") in LABELS.values() else LABELS.get(facts.get("sleeve"), "Hold"),
                action="fix" if row.get("level") == "alarm" else "retry"))
        jobs, pause = centre.jobs_today(), centre.pause_state()
        checks = self.b.system_state.get("health", {})
        lives = [_utc(value) for key, value in centre.signs_of_life().items() if key in ("v2", "crypto")]
        events = await self.events()
        local = now.astimezone(ET)
        def job(name):
            latest = None
            for row in events:
                success = (name == "crypto" and row.source == "v2-crypto" and row.event_type == "daily_report"
                           and _payload(row).get("ran") is True and not _payload(row).get("aborted_reason")) or (
                           name != "crypto" and row.source == "v2-hold" and row.acted_on
                           and row.event_type == ("off_list_complete" if name == "halal" else "rebalance_complete"))
                if success:
                    latest = _utc(row.created_at)
            saved = jobs.get(name)
            if isinstance(saved, (str, datetime)):
                latest = max(latest, _utc(saved)) if latest else _utc(saved)
            if name == "crypto":
                next_at = datetime.combine(now.date(), time(0, 5), UTC)
                if next_at <= now:
                    next_at += timedelta(days=1)
                previous = next_at - timedelta(days=1)
                report = self.latest(events, "v2-crypto", "daily_report")
                failed = bool(report.get("aborted_reason")) and report.get("date") == previous.date().isoformat()
                # Before retries finish, missing completion is still pending.
                state = "done" if latest and latest >= previous else "missed" if failed or now >= previous + timedelta(hours=3) else "next"
                return m.HealthJob(state=state, at=latest, next_at=next_at)
            if name == "halal":
                if pause.get("paused"):
                    return m.HealthJob(state="paused")
                if any(row.get("domain") == "hold" for row in open_problems):
                    return m.HealthJob(state="blocked")
                done = latest and latest.astimezone(ET).date() == local.date()
                due = _session(local.date()) and local.time() >= time(10)
                return m.HealthJob(state="done" if done else "missed" if due else "next",
                                   at=latest, next_at=_stock_next(now))
            scheduled = self.rebalance(events)
            if pause.get("paused") and scheduled <= local.date():
                return m.HealthJob(state="waiting")
            return m.HealthJob(state="done" if latest else "next", at=latest,
                               next_at=datetime.combine(scheduled, time(10), ET))
        summaries = tuple(item["message"] for item in centre.summary_lines()
                          if item.get("message") and not any(item.get("key") == row.get("key") for row in open_problems))
        since = pause.get("since") or pause.get("at")
        return m.cmd_health(m.CmdHealthFacts(now=now, last_life=max(lives) if lives else None,
            running=not any(row.get("cause") == "stuck" for row in open_problems), problems=tuple(problems),
            crypto=job("crypto"), halal=job("halal"), rebalance=job("rebalance"),
            alpaca_ok=checks.get("broker"), internet_ok=checks.get("internet"), records_ok=checks.get("database"),
            paused=bool(pause.get("paused")), paused_since=_utc(since) if since else None,
            summary_messages=summaries))

    async def global_pause(self, action):
        # A failed read must never prevent the owner's fail-safe pause.
        result = await set_global_paused(self.notifier._shared_control(), action == "pause")
        now = self.now()
        facts = {"now": now, "action": action, "changed": result["changed"], "since": result.get("since"),
                 "hunting_enabled": self.hunting_enabled, "pause_persistent": result["persistent"],
                 "pause_save_pending": action == "pause" and not result["persistent"],
                 "superseded": result.get("superseded", False), "timed_out": result.get("timed_out", False),
                 "in_progress": result.get("in_progress", False), "failed": result.get("failed", False),
                 "resume_paused": result["state"] == "paused",
                 "superseded_by_pause": result.get("superseded_by_pause", False)}
        return m.cmd_pause_resume_reply(m.CmdPauseResumeReplyFacts(**facts))

    async def strategy_pause(self, name, *, resume):
        name = "hunt" if name in ("hunt", "hunting") else name
        label = LABELS.get(name)
        monitor = getattr(self.b, "sleeve_monitor", None)
        base = {"now": self.now(), "strategy": label, "started": monitor is not None,
                "hunting_enabled": self.hunting_enabled}
        if not label or monitor is None or (name == "hunt" and not self.hunting_enabled):
            return m.cmd_resume_sleeve(m.CmdResumeSleeveFacts(**base)) if resume else m.cmd_pause_sleeve(m.CmdPauseSleeveFacts(**base))
        try:
            # Register every valid intent before any database or price read.
            self.notifier._shared_control().attach(ledger=monitor.ledger, monitor=monitor)
            result = await change_sleeve_state(monitor, name, resume=resume)
        except ValueError as exc:
            if not resume or not getattr(exc, "symbol", None):
                raise
            return m.cmd_resume_sleeve(m.CmdResumeSleeveFacts(**base, missing_symbol=exc.symbol))
        base["started"] = result.get("started", True)
        if resume:
            cfg = getattr(self.b.config.v2, "crypto_swing" if name == "crypto" else name)
            return m.cmd_resume_sleeve(m.CmdResumeSleeveFacts(**base, value=result.get("value"),
                limit_pct=cfg.drawdown_pause_pct, was_paused=result.get("status") != "not_paused",
                superseded=result.get("superseded", False), timed_out=result.get("timed_out", False),
                in_progress=result.get("in_progress", False), failed=result.get("failed", False),
                missing_symbol=result.get("missing_symbol"),
                resume_paused=result["state"] == "paused",
                superseded_by_pause=result.get("superseded_by_pause", False)))
        return m.cmd_pause_sleeve(m.CmdPauseSleeveFacts(**base, already_paused=not result.get("changed", True),
            pause_reason="manual" if result.get("state_reason") == "manual" else "safety",
            pause_persistent=result["persistent"], superseded=result.get("superseded", False),
            in_progress=result.get("in_progress", False),
            paused=result["state"] == "paused", superseded_by_pause=result.get("superseded_by_pause", False)))

    @staticmethod
    def idea_amounts(row):
        bought, sold, holdings, history = 0.0, 0.0, {}, []
        gross_costs = {}
        for event in sorted(row.get("events", ()), key=lambda item: (_utc(item["at"]), item.get("id", 0))):
            detail, kind = event.get("detail") or {}, event.get("kind")
            at = _utc(event["at"])
            if kind == "fill":
                symbol, qty = detail["symbol"], detail["shares"]
                amount = qty * detail["average_price"]
                fees = detail.get("fees", 0)
                old_qty, old_cost = holdings.get(symbol, (0.0, 0.0))
                result = None
                if detail["side"] == "buy":
                    bought += amount + fees
                    holdings[symbol] = old_qty + qty, old_cost + amount + fees
                    gross_costs[symbol] = gross_costs.get(symbol, 0.0) + amount
                    action = "bought"
                else:
                    sold += amount - fees
                    basis = old_cost * qty / old_qty if old_qty >= qty and old_qty > 0 else None
                    result = _change(amount - fees, basis)
                    remaining = max(0.0, old_qty - qty)
                    holdings[symbol] = remaining, old_cost * remaining / old_qty if old_qty else 0.0
                    gross_costs[symbol] = gross_costs.get(symbol, 0.0) * remaining / old_qty if old_qty else 0.0
                    action = "sold"
                history.append(m.IdeaHistoryEvent(at=at, kind=action, symbol=symbol, shares=qty,
                    amount=amount + fees if action == "bought" else amount - fees, result=result))
            elif kind == "review" and detail.get("verdict") in ("keep", "renew"):
                history.append(m.IdeaHistoryEvent(at=at, kind="kept" if detail["verdict"] == "keep" else "extended"))
        remaining_cost = fsum(cost for qty, cost in holdings.values() if qty > 1e-9)
        pct = row.get("marked_return_pct")
        # Reporting's mark excludes fees. Reconstruct its market value before
        # comparing that value with the remaining purchases' actual cash cost.
        marked_value = fsum(gross_costs.values()) * (1 + pct / 100) if _number(pct) else None
        result = _change(marked_value, remaining_cost) if marked_value is not None and remaining_cost else None
        if row.get("status") == "closed" and bought:
            result = _change(sold, bought)
        return bought, sold, holdings, tuple(history), result

    async def hunting(self):
        accounts = await self.accounts()
        account = accounts.get("hunt")
        cash = account.cash if account else None
        if not self.hunting_enabled:
            return m.cmd_theses(m.CmdThesesFacts(cash=cash))
        events = await self.events()
        value = (await self.valuations(accounts, events))["hunt"]["value"]
        reporting = self.b.hunt_reporting
        rows = [row for row in await reporting.theses() if row["status"] in ("open", "closing", "waiting", "pending_entry")]
        ideas, results = [], []
        for row in rows:
            row = {**row, "events": await reporting.store.events(row["id"])}
            *_, result = self.idea_amounts(row)
            waiting = row["status"] in ("waiting", "pending_entry")
            ideas.append(m.HuntingIdea(idea_id=row["id"], title=row["proposal"]["title"], waiting=waiting,
                                      result=None if waiting else result,
                                      days=None if waiting else _days(row.get("opened_at"), self.now())))
            if not waiting:
                results.append(result.amount if result else None)
        baseline = await self.morning().command_baseline()
        start = datetime.combine(date.fromisoformat(baseline["date"]), time(8), ZONE)
        runs = await reporting.store.runs(start, self.now())
        failures = [row for row in runs if not row["ok"]]
        limits, rejections = {}, []
        for event in events:
            if event.source != "v2-hunt" or event.event_type != "cap_deferred" or _utc(event.created_at) < start:
                continue
            payload = _payload(event)
            for key, number in payload.get("counts", {}).items():
                previous, limit = limits.get(key, (0, payload.get("limits", {}).get(key)))
                limits[key] = previous + number, limit
            for item in payload.get("rejected", []):
                rejections.append(m.HuntingRejection(symbol=item.get("symbol") or "",
                    title=str(item.get("item")) if item.get("item") is not None else None,
                    idea_id=item.get("idea_id"), cause_code=item.get("reason_code", "unknown"), limit=item.get("limit")))
        moves = []
        if self.now().astimezone(ZONE).weekday() == 5:
            report = self.latest(events, "v2-hunt", "weekly_report")
            for item in report.get("missed_opportunities", []):
                reason = "hold" if item.get("held_hold") else "hunting" if item.get("held_hunt") else "not_chosen" if item.get("had_thesis") else "unseen"
                if _number(item.get("ret_5d")):
                    moves.append(m.HuntingMove(symbol=item["symbol"], pct=item["ret_5d"] * 100, reason=reason))
        return m.cmd_theses(m.CmdThesesFacts(enabled=True, value=value, cash=cash, ideas=tuple(ideas),
            open_result=m.Change(_sum(results)) if results else None, runs=len(runs), failed_runs=len(failures),
            failure_code={"bad_output": "ai_error"}.get(failures[-1].get("error"), failures[-1].get("error")) if failures else None,
            spent=fsum(row["cost_usd"] for row in runs), budget=self.b.config.v2.hunt.daily_spend_cap_usd,
            market_closed=not runs and not _session(self.now().astimezone(ET).date()),
            limits=tuple(m.HuntLimit(number=number, kind="sales" if "close" in key else "ideas", limit=limit,
                period="day" if "day" in key else "run") for key, (number, limit) in limits.items() if limit is not None),
            rejections=tuple(rejections), moves=tuple(moves), paused=bool(account and account.state == "paused")))

    async def idea(self, number):
        account = (await self.accounts()).get("hunt")
        base = {"now": self.now(), "idea_id": number, "enabled": self.hunting_enabled,
                "cash": account.cash if account else None}
        if not self.hunting_enabled:
            return m.cmd_thesis(m.CmdThesisFacts(**base))
        try:
            row = await self.b.hunt_reporting.thesis(number)
        except KeyError:
            return m.cmd_thesis(m.CmdThesisFacts(**base, found=False))
        proposal = row["proposal"]
        bought, sold, holdings, history, result = self.idea_amounts(row)
        closed = row["status"] == "closed"
        waiting = row["status"] in ("waiting", "pending_entry", "rejected")
        symbols = tuple(symbol for symbol, (qty, _) in holdings.items() if closed or qty > 1e-9)
        if waiting:
            symbols = tuple(dict.fromkeys(pick["symbol"] for scenario in proposal.get("scenarios", []) for pick in scenario.get("picks", [])))
        end = date.fromisoformat(proposal["deadline"]) if proposal.get("deadline") else None
        reason = "unknown"
        for event in sorted(row.get("events", ()), key=lambda item: (_utc(item["at"]), item.get("id", 0))):
            detail = event.get("detail") or {}
            if event["kind"] in ("status", "close_plan"):
                reason = detail.get("reason_code", detail.get("reason", reason))
        return m.cmd_thesis(m.CmdThesisFacts(**base, state="closed" if closed else "waiting" if waiting else "open",
            title=proposal.get("title", ""), story=proposal.get("story", ""),
            wrong_if=proposal.get("proven_wrong_if", ""), trigger=proposal.get("trigger", ""),
            symbols=symbols, amount=bought or None, proceeds=sold if closed else None, result=result,
            days=_days(row.get("opened_at"), row.get("closed_at") or self.now()), end_date=end,
            days_left=max(0, (end - self.now().astimezone(ET).date()).days) if end else None,
            close_reason=reason, max_days=self.b.config.v2.hunt.max_hold_days, history=history))

    async def inbox(self):
        from mrmrktkt.dashboard.console import list_requests

        return m.cmd_inbox(await list_requests(self.b.db))

    async def request_done(self, number):
        from mrmrktkt.dashboard.console import finish_request, get_request

        current = await get_request(self.b.db, number)
        if current is None or current["status"] != "open":
            return m.cmd_request_done(current, already_closed=current is not None)
        row = await finish_request(self.b.db, number, via="telegram", now=self.now())
        return m.cmd_request_done(row)
