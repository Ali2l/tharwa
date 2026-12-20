"""Crypto trading engine: 24/7 analysis -> strategy -> execution loop.

Runs independently alongside the stock TradingEngine. Shares infrastructure
(EventBus, Database, Dashboard) but uses its own broker, watchlist, regime
detector, and data source.  No market-phase gating -- crypto never sleeps.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from mrmrktkt.core.event_bus import (
    AnalysisCycleEvent,
    CycleCompleteEvent,
    MLTrainingEvent,
)
from mrmrktkt.core.health import HealthAlertEvent
from mrmrktkt.data.base import FundamentalData, Quote
from mrmrktkt.analysis.features import build_feature_vector, compute_correlation
from mrmrktkt.analysis.scorer import classify_crypto
from mrmrktkt.analysis.fundamental import FundamentalScore
from mrmrktkt.analysis.sentiment import SentimentScore
from mrmrktkt.analysis.regime import MarketRegime
from mrmrktkt.strategy.signals import Action, Instrument, TradeSignal
from mrmrktkt.strategy.risk import PortfolioState
from mrmrktkt.strategy.watchlist import WatchlistTier
from mrmrktkt.execution.manager import OrderFilledEvent, PositionUpdateEvent
from mrmrktkt.execution.ccxt_broker import CcxtBroker
from mrmrktkt.execution.paper import PaperBroker
from mrmrktkt.storage.models import AnalysisSnapshot, Position, Signal, Trade
from mrmrktkt.analysis.ml_training import retrain_models
from mrmrktkt.screening.halal import ScreeningResult
from mrmrktkt.analysis.ut_bot import compute_ut_bot

logger = logging.getLogger("mrmrktkt.crypto")


def _get_peak_equity_path() -> Path:
    """Resolve peak equity file using MRMRKTKT_DATA (same as main data dir)."""
    import os
    data_dir = (
        Path(os.environ["MRMRKTKT_DATA"])
        if os.environ.get("MRMRKTKT_DATA")
        else Path.home() / ".mrmrktkt"
    )
    return data_dir / "crypto_peak_equity.json"


def _load_peak_equity() -> float:
    """Load persisted peak equity from disk. Returns 0.0 if not found."""
    try:
        path = _get_peak_equity_path()
        if path.exists():
            data = json.loads(path.read_text())
            return float(data.get("peak_equity", 0.0))
    except Exception:
        logger.debug("Could not load peak equity from %s", _get_peak_equity_path())
    return 0.0


def _save_peak_equity(peak: float) -> None:
    """Persist peak equity to disk."""
    try:
        path = _get_peak_equity_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"peak_equity": peak, "updated": datetime.now(timezone.utc).isoformat()})
        )
    except Exception:
        logger.debug("Could not save peak equity to %s", _get_peak_equity_path())


# Human-readable names for news-search queries.
# Keys are the base ticker (left side of the trading pair, e.g. "BTC" from "BTC/USDT").
_CRYPTO_SEARCH_NAMES: dict[str, str] = {
    "BTC": "Bitcoin",
    "ETH": "Ethereum",
    "BNB": "Binance Coin",
    "SOL": "Solana",
    "XRP": "Ripple XRP",
    "ADA": "Cardano",
    "AVAX": "Avalanche crypto",
    "DOT": "Polkadot",
    "LINK": "Chainlink",
    "MATIC": "Polygon",
    "POL": "Polygon",
    "UNI": "Uniswap",
    "ATOM": "Cosmos ATOM",
    "LTC": "Litecoin",
    "NEAR": "NEAR Protocol",
    "APT": "Aptos crypto",
    "DOGE": "Dogecoin",
    "SHIB": "Shiba Inu",
    "ARB": "Arbitrum",
    "OP": "Optimism crypto",
    "FTM": "Fantom crypto",
}


class CryptoTradingEngine:
    """24/7 crypto trading loop, independent of US market hours.

    Runs alongside the stock TradingEngine.  Shares infrastructure
    (EventBus, Database, Dashboard) but has its own broker, watchlist,
    regime detector, and data source.
    """

    def __init__(self, bootstrap) -> None:
        self._b = bootstrap
        self._shutdown = asyncio.Event()
        self._last_retrain_date: datetime | None = None
        self._ml_last_retrain_iso: str | None = None  # ISO timestamp for WS push
        self._last_regime: MarketRegime | None = None
        self._last_daily_perf_date: datetime | None = None

        # Drawdown tracking — load persisted peak so restarts don't reset
        self._peak_equity: float = _load_peak_equity()
        self._weekly_start_equity: float = 0.0
        self._weekly_start_date: date | None = None
        self._halted: bool = False

        # Cross-asset correlation caches (refreshed each active cycle)
        self._vix_closes: list[float] = []
        self._btc_closes: list[float] = []

        # Per-symbol sentiment score cache: populated in run_crypto_analysis,
        # consumed in the record_signal call for Telegram alerts.
        self._sentiment_cache: dict[str, float] = {}

        # Startup reconciliation gate — run once on first cycle to bring
        # in-memory and DB state in sync with the actual broker state
        # (fixes stale qty drift like ZEC/NEAR "Sell qty X exceeds held Y").
        self._did_startup_reconcile: bool = False

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    def request_shutdown(self) -> None:
        """Signal the crypto loop to stop after the current cycle."""
        self._shutdown.set()

    # ------------------------------------------------------------------ #
    # Position reconciliation — mirrors stock-side fix (commit ae66348)
    # for crypto. Source of truth is broker state, NOT DB or engine cache.
    # ------------------------------------------------------------------ #

    async def _fetch_broker_position_map(self) -> dict[str, float]:
        """Return authoritative live {symbol: quantity} from the broker.

        - PaperBroker: reads from the persisted ``crypto_paper_broker_state.json``
          by simply calling ``get_positions()`` (which reflects the in-memory
          dict that was loaded from disk on connect() and kept in sync via
          _save_state() on every fill).
        - CcxtBroker: calls the broker's own ``reconcile_positions()`` which
          queries the exchange via ``fetch_balance()``.

        On any error, returns an empty dict — callers must treat this as
        "unknown" rather than "no positions" to avoid false-positive closures.
        """
        b = self._b
        broker = b.crypto_broker
        if broker is None:
            return {}

        # CcxtBroker has its own reconcile_positions() that skips ticker fetches
        if isinstance(broker, CcxtBroker):
            try:
                return await broker.reconcile_positions()
            except Exception:
                logger.warning(
                    "Crypto reconcile: CcxtBroker.reconcile_positions() failed",
                    exc_info=True,
                )
                return {}

        # PaperBroker: state is in-memory + persisted to JSON. get_positions()
        # returns the authoritative current view.  Be defensive: if the state
        # file is missing/unreadable on startup, PaperBroker just has an empty
        # dict — so we wrap get_positions() in a guard.
        try:
            positions = await broker.get_positions()
            return {p.symbol: float(p.quantity) for p in positions if p.quantity > 0}
        except Exception:
            logger.warning(
                "Crypto reconcile: PaperBroker.get_positions() failed",
                exc_info=True,
            )
            return {}

    async def _reconcile_broker_positions(self) -> None:
        """Align DB crypto positions with the broker's authoritative state.

        Runs once at engine startup (before the first scan cycle).  For each
        open crypto Position in the DB:
          - If broker reports the same symbol but different qty, update DB qty
            to the broker qty (the broker is always the source of truth).
          - If broker does NOT report the symbol at all, close the stale DB
            record with exit_type="reconciled: not in broker".

        For each broker position NOT in the DB, insert a placeholder open
        Position + Trade record so future SELL events can match and close it.

        This mirrors the stock-side fix in commit ae66348 (AlpacaBroker) —
        the stock path reconciles DB against broker.get_positions(); this
        method does the same for crypto.
        """
        b = self._b
        if b.db is None:
            logger.debug("Crypto reconcile: db is None, skipping")
            return

        broker_map = await self._fetch_broker_position_map()

        if not broker_map:
            # Defensive fallback: broker returned empty/error.  Do NOT close
            # DB positions in this case — the broker may just be unreachable
            # or using stale cache.  Same policy as persistence.reconcile_positions.
            logger.warning(
                "Crypto reconcile: broker returned no positions, skipping "
                "reconciliation to avoid false closures",
            )
            return

        # Fetch current open crypto DB positions
        from sqlalchemy import select, update
        try:
            async with b.db.session() as session:
                result = await session.execute(
                    select(Position)
                    .where(Position.status == "open")
                    .where(Position.symbol.like("%/%"))
                )
                db_positions: dict[str, Position] = {
                    p.symbol: p for p in result.scalars().all()
                }
        except Exception:
            logger.warning(
                "Crypto reconcile: failed to query DB positions",
                exc_info=True,
            )
            return

        db_symbols = set(db_positions.keys())
        broker_symbols = set(broker_map.keys())

        matched = db_symbols & broker_symbols
        broker_only = broker_symbols - db_symbols
        db_only = db_symbols - broker_symbols

        # Step 1: correct qty drift on matched positions (broker is truth)
        qty_fixed = 0
        for sym in matched:
            broker_qty = float(broker_map[sym])
            db_pos = db_positions[sym]
            db_qty = float(db_pos.quantity or 0.0)
            # Use relative tolerance — crypto qtys can be very small
            if broker_qty > 0 and abs(broker_qty - db_qty) / broker_qty > 0.001:
                logger.warning(
                    "Crypto reconcile: %s qty drift — DB=%.8f broker=%.8f. "
                    "Updating DB to broker truth.",
                    sym, db_qty, broker_qty,
                )
                try:
                    async with b.db.session() as session:
                        await session.execute(
                            update(Position)
                            .where(
                                Position.symbol == sym,
                                Position.status == "open",
                            )
                            .values(
                                quantity=broker_qty,
                                last_updated=datetime.now(timezone.utc),
                            )
                        )
                        await session.commit()
                    qty_fixed += 1
                except Exception:
                    logger.warning(
                        "Crypto reconcile: failed to update qty for %s",
                        sym, exc_info=True,
                    )

        # Step 2: close stale DB-only positions (broker has real positions
        # but this DB symbol is not among them — mirrors stock-side fix).
        closed = 0
        for sym in db_only:
            try:
                async with b.db.session() as session:
                    await session.execute(
                        update(Position)
                        .where(
                            Position.symbol == sym,
                            Position.status == "open",
                        )
                        .values(
                            status="closed",
                            last_updated=datetime.now(timezone.utc),
                        )
                    )
                    await session.execute(
                        update(Trade)
                        .where(
                            Trade.symbol == sym,
                            Trade.status == "open",
                        )
                        .values(
                            status="closed",
                            exit_type="reconciled: not in broker",
                            exit_time=datetime.now(timezone.utc),
                        )
                    )
                    await session.commit()
                logger.info(
                    "Crypto reconcile: closed stale DB position for %s "
                    "(broker has %d other positions)",
                    sym, len(broker_symbols),
                )
                closed += 1
            except Exception:
                logger.warning(
                    "Crypto reconcile: failed to close stale position for %s",
                    sym, exc_info=True,
                )

        # Step 3: create records for broker-only positions (broker holds
        # qty for a symbol the DB doesn't know about).  We don't have an
        # authoritative avg_cost from the exchange for spot, so we use 0.0
        # and let the cost basis file (ccxt) or the paper broker state
        # fill it in; either way, cycles from now on will match on sym.
        created = 0
        broker_positions_full = None  # lazy — only fetch if we need avg_cost
        for sym in broker_only:
            broker_qty = float(broker_map[sym])
            avg_cost = 0.0
            instrument_type = "CRYPTO"
            try:
                # Try to recover avg_cost from broker's PositionInfo (paper
                # broker tracks it in _Position; ccxt broker stores 0.0).
                if broker_positions_full is None:
                    try:
                        broker_positions_full = await b.crypto_broker.get_positions()
                    except Exception:
                        broker_positions_full = []
                for p in (broker_positions_full or []):
                    if p.symbol == sym:
                        avg_cost = float(p.avg_cost or 0.0)
                        break

                async with b.db.session() as session:
                    new_pos = Position(
                        symbol=sym,
                        instrument_type=instrument_type,
                        quantity=broker_qty,
                        entry_price=avg_cost,
                        current_price=avg_cost,
                        status="open",
                    )
                    session.add(new_pos)
                    new_trade = Trade(
                        symbol=sym,
                        instrument_type=instrument_type,
                        action="BUY",
                        quantity=broker_qty,
                        entry_price=avg_cost,
                        entry_time=datetime.now(timezone.utc),
                        status="open",
                        strategy_name="reconciled",
                    )
                    session.add(new_trade)
                    await session.commit()
                logger.info(
                    "Crypto reconcile: created DB Position+Trade for broker-only "
                    "symbol %s (qty=%.8f, avg_cost=%.6f)",
                    sym, broker_qty, avg_cost,
                )
                created += 1
            except Exception:
                logger.warning(
                    "Crypto reconcile: failed to create record for broker-only %s",
                    sym, exc_info=True,
                )

        logger.info(
            "Crypto reconciliation complete: %d matched, %d qty-corrected, "
            "%d stale-closed, %d broker-only-created",
            len(matched), qty_fixed, closed, created,
        )

    async def _cap_sell_qty_to_broker(
        self, candidate: TradeSignal
    ) -> TradeSignal | None:
        """Guard SELL signals against stale engine-cached quantities.

        Before submitting a SELL order, fetch the broker's current qty
        for the signal's symbol.  If broker reports nothing held, drop
        the signal (log WARNING).  If broker qty is less than the signal
        qty (the classic ZEC/NEAR drift), cap the signal's position_size
        to the broker qty so the validator in OrderManager doesn't reject
        the trade.

        Returns the (possibly-mutated) signal on success, or None if the
        symbol isn't held at all and the sell should be skipped entirely.
        """
        if candidate.action != Action.SELL:
            return candidate

        broker_map = await self._fetch_broker_position_map()
        if not broker_map:
            # Broker unreachable — let OrderManager validate with whatever
            # it sees.  Don't block the cycle on a transient API issue.
            return candidate

        held_qty = broker_map.get(candidate.symbol, 0.0)
        if held_qty <= 0:
            logger.warning(
                "Crypto SELL skipped for %s: broker reports no holdings "
                "(engine/DB was stale). Dropping signal.",
                candidate.symbol,
            )
            return None

        # Cap at broker truth if engine proposed more than we actually hold.
        # Small rounding tolerance: if within 0.1% just align to broker qty.
        requested = float(candidate.position_size or 0.0)
        if requested <= 0:
            logger.debug(
                "Crypto SELL for %s has non-positive size, dropping",
                candidate.symbol,
            )
            return None
        if requested > held_qty * 1.001:
            logger.warning(
                "Crypto SELL for %s: requested qty %.8f > broker qty %.8f. "
                "Capping to broker truth.",
                candidate.symbol, requested, held_qty,
            )
            candidate.position_size = held_qty
        elif requested > held_qty:
            # Within tolerance — just align exactly to broker qty
            candidate.position_size = held_qty

        return candidate

    async def run(self) -> None:
        """Main crypto trading loop.  Runs until shutdown is requested."""
        b = self._b
        interval = b.config.crypto.scan_interval_seconds

        logger.info(
            "Crypto engine started (exchange: %s, interval: %ds, sandbox: %s)",
            b.config.crypto.exchange_id,
            interval,
            b.config.crypto.sandbox,
        )

        last_health_check = datetime.min.replace(tzinfo=timezone.utc)

        # ── One-time startup reconciliation: align DB/engine with broker ──
        # This mirrors the stock-side fix (commit ae66348) for crypto:
        # catches cases like ZEC/NEAR where the broker state and DB disagree,
        # which otherwise manifest as "Sell qty X exceeds held Y" every cycle.
        if not self._did_startup_reconcile:
            try:
                await self._reconcile_broker_positions()
            except Exception:
                logger.exception(
                    "Crypto startup reconciliation failed (non-fatal, continuing)"
                )
            finally:
                self._did_startup_reconcile = True

        try:
            while not self._shutdown.is_set():
                try:
                    now = datetime.now(timezone.utc)

                    # ── Health checks every 15 minutes ──
                    if (now - last_health_check) > timedelta(minutes=15):
                        try:
                            await b.health.run_checks()
                        except Exception:
                            logger.debug("Crypto health check failed")
                        last_health_check = now

                    # ── ML retraining once per day (quiet hours 0-4 UTC) ──
                    if self._last_retrain_date != now.date() and now.hour < 4:
                        await b.event_bus.publish(
                            MLTrainingEvent(
                                status="started",
                                message="Crypto ML retraining started",
                            )
                        )
                        try:
                            await retrain_models(b.crypto_ml_models, b.db, b.crypto_model_dir, asset_class="crypto")
                            self._ml_last_retrain_iso = datetime.now(timezone.utc).isoformat() + "Z"
                            await b.event_bus.publish(
                                MLTrainingEvent(
                                    status="completed",
                                    message="Crypto ML retraining completed",
                                )
                            )
                        except Exception:
                            logger.exception("Crypto ML retraining failed")
                            await b.event_bus.publish(
                                MLTrainingEvent(
                                    status="failed",
                                    message="Crypto ML retraining failed",
                                )
                            )
                        self._last_retrain_date = now.date()

                    # ── Drawdown protection ──
                    risk_config = b.crypto_strategy._risk_config
                    try:
                        account = await b.crypto_broker.get_account()
                        positions_for_equity = await b.crypto_broker.get_positions()
                        total_equity = account.cash_balance + sum(
                            p.market_value for p in positions_for_equity
                        )

                        # Track peak equity for max drawdown (persist to disk)
                        if total_equity > self._peak_equity:
                            self._peak_equity = total_equity
                            _save_peak_equity(self._peak_equity)

                        # Weekly reset
                        today = now.date()
                        if self._weekly_start_date is None or (
                            today - self._weekly_start_date
                        ).days >= 7:
                            self._weekly_start_equity = total_equity
                            self._weekly_start_date = today

                        # Check max drawdown from peak
                        if self._peak_equity > 0:
                            drawdown_pct = (
                                (self._peak_equity - total_equity)
                                / self._peak_equity
                                * 100
                            )
                            if drawdown_pct >= risk_config.max_drawdown_pct:
                                msg = (
                                    f"MAX DRAWDOWN BREACHED: {drawdown_pct:.1f}% "
                                    f"(limit {risk_config.max_drawdown_pct:.1f}%) "
                                    f"— equity ${total_equity:,.2f}, "
                                    f"peak ${self._peak_equity:,.2f}. "
                                    f"Halting crypto trading."
                                )
                                logger.error(msg)
                                # Publish alert so Telegram/dashboard are notified
                                try:
                                    await b.event_bus.publish(
                                        HealthAlertEvent(
                                            check_name="crypto_max_drawdown",
                                            status="unhealthy",
                                            message=msg,
                                        )
                                    )
                                except Exception:
                                    logger.debug("Failed to publish drawdown alert")
                                self._halted = True
                                break

                        # Check weekly loss
                        if self._weekly_start_equity > 0:
                            weekly_loss_pct = (
                                (self._weekly_start_equity - total_equity)
                                / self._weekly_start_equity
                                * 100
                            )
                            if weekly_loss_pct >= risk_config.weekly_loss_pause_pct:
                                logger.warning(
                                    "Weekly loss limit reached: %.1f%% (limit %.1f%%) "
                                    "— pausing crypto for 1 hour",
                                    weekly_loss_pct,
                                    risk_config.weekly_loss_pause_pct,
                                )
                                # Sleep in short intervals so bracket orders and
                                # drawdown monitoring still run during the pause.
                                pause_remaining = 3600
                                while pause_remaining > 0 and not self._shutdown.is_set():
                                    await asyncio.sleep(min(60, pause_remaining))
                                    pause_remaining -= 60
                                    # Check bracket orders during pause
                                    if isinstance(b.crypto_broker, PaperBroker):
                                        try:
                                            filled = b.crypto_broker.check_pending_orders_with_symbols()
                                            for sym, f in filled:
                                                logger.info("Crypto SL/TP filled during pause: %s", sym)
                                                await b.event_bus.publish(
                                                    OrderFilledEvent(
                                                        symbol=sym, action="SELL",
                                                        order_id=f.order_id,
                                                        filled_quantity=f.filled_quantity,
                                                        filled_price=f.filled_price,
                                                    )
                                                )
                                        except Exception:
                                            pass
                                    if isinstance(b.crypto_broker, CcxtBroker):
                                        try:
                                            await b.crypto_broker.check_bracket_orders()
                                        except Exception:
                                            pass
                                    # Re-check drawdown during pause
                                    try:
                                        acct = await b.crypto_broker.get_account()
                                        pos_eq = await b.crypto_broker.get_positions()
                                        eq = acct.cash_balance + sum(p.market_value for p in pos_eq)
                                        if self._peak_equity > 0:
                                            dd = (self._peak_equity - eq) / self._peak_equity * 100
                                            if dd >= risk_config.max_drawdown_pct:
                                                msg = (
                                                    f"MAX DRAWDOWN BREACHED during weekly pause: "
                                                    f"{dd:.1f}% — halting crypto trading."
                                                )
                                                logger.error(msg)
                                                try:
                                                    await b.event_bus.publish(
                                                        HealthAlertEvent(
                                                            check_name="crypto_max_drawdown",
                                                            status="unhealthy",
                                                            message=msg,
                                                        )
                                                    )
                                                except Exception:
                                                    pass
                                                self._halted = True
                                                break
                                    except Exception:
                                        pass
                                if self._halted:
                                    break
                                continue
                    except Exception:
                        logger.debug("Crypto drawdown check failed, continuing")

                    # ── Crypto regime detection ──
                    regime = await self._detect_crypto_regime()

                    # ── Fetch VIX & BTC history for cross-asset correlation features ──
                    try:
                        _vix_candles = await b.yahoo.fetch_history("^VIX", period="1mo")
                        self._vix_closes = [c.close for c in _vix_candles[-20:]] if _vix_candles else []
                    except Exception:
                        logger.debug("Failed to fetch VIX history for crypto correlation")

                    try:
                        _btc_candles = await b.crypto_data.fetch_history(
                            "BTC/USDT", timeframe="1d", limit=30,
                        )
                        self._btc_closes = [c.close for c in _btc_candles[-20:]] if _btc_candles else []
                    except Exception:
                        logger.debug("Failed to fetch BTC history for crypto correlation")

                    # ── Current positions & portfolio state ──
                    positions = await b.crypto_broker.get_positions()
                    portfolio = await self._build_portfolio_state(positions)

                    # ── Scan all Tier-1 crypto symbols ──
                    tier1_symbols = b.crypto_watchlist.get_tier(WatchlistTier.TIER_1)
                    scan_sem = asyncio.Semaphore(3)  # gentler than stock (5) on exchange APIs

                    # Pre-load trade stats for all crypto symbols in one DB round-trip
                    _trade_stats_cache = await self._load_trade_stats_cache(tier1_symbols)

                    async def _scan_symbol(sym: str) -> TradeSignal | None:
                        async with scan_sem:
                            return await self.run_crypto_analysis(
                                sym, regime, portfolio, positions,
                                trade_stats_cache=_trade_stats_cache,
                            )

                    results = await asyncio.gather(
                        *[_scan_symbol(s) for s in tier1_symbols],
                        return_exceptions=True,
                    )
                    signals: list[TradeSignal] = [
                        r for r in results
                        if r is not None and not isinstance(r, Exception)
                    ]

                    # Log any exceptions that surfaced from gather
                    for sym, r in zip(tier1_symbols, results):
                        if isinstance(r, Exception):
                            logger.error("Crypto scan exception for %s: %s", sym, r)

                    # ── Execute best signal (try next on failure) ──
                    executed = False
                    if signals:
                        # Sort by conviction descending for fallback
                        ranked = sorted(signals, key=lambda s: s.conviction, reverse=True)
                        for candidate in ranked:
                            # Guard SELL signals against stale engine/DB quantities:
                            # cap candidate.position_size at the broker's live qty,
                            # or drop the signal entirely if the symbol is not held.
                            # This is the runtime half of the stock-side fix
                            # (commit ae66348) adapted for crypto.
                            try:
                                guarded = await self._cap_sell_qty_to_broker(candidate)
                            except Exception:
                                logger.warning(
                                    "Crypto SELL pre-check failed for %s, "
                                    "passing through to validator",
                                    candidate.symbol, exc_info=True,
                                )
                                guarded = candidate
                            if guarded is None:
                                continue  # SELL dropped — try next candidate
                            candidate = guarded

                            if b.telegram:
                                b.telegram.record_signal(
                                    candidate.symbol,
                                    {
                                        "stop_loss": candidate.stop_loss,
                                        "take_profit": candidate.take_profit,
                                        "score": candidate.score,
                                        "analysis_score": candidate.score,
                                        "strength": candidate.reason,
                                        "regime": regime.label
                                        if hasattr(regime, "label")
                                        else "",
                                        "sentiment": self._sentiment_cache.get(candidate.symbol, 0.0),
                                        "conviction": candidate.conviction,
                                        "style_decision": "crypto_spot",
                                        "strategy": "buy_crypto"
                                        if candidate.action.value == "buy"
                                        else "sell_position",
                                    },
                                )
                            result = await b.crypto_order_manager.execute_signal(candidate)
                            if result:
                                executed = True
                                b.crypto_strategy.record_trade(candidate.symbol, now)
                                logger.info(
                                    "Crypto executed: %s %s %g @ %.2f",
                                    candidate.action.value,
                                    candidate.symbol,
                                    result.filled_quantity,
                                    result.filled_price,
                                )
                                break  # One trade per cycle

                    # ── Check pending SL/TP (paper broker simulation) ──
                    if isinstance(b.crypto_broker, PaperBroker):
                        filled = b.crypto_broker.check_pending_orders_with_symbols()
                        for symbol, f in filled:
                            logger.info(
                                "Crypto SL/TP filled: %s %s @ %.2f",
                                symbol, f.order_id, f.filled_price,
                            )
                            # Reset cooldown from position close (not open) to
                            # prevent immediate re-entry after SL/TP fills.
                            b.crypto_strategy.record_trade(
                                symbol, datetime.now(timezone.utc),
                            )
                            await b.event_bus.publish(
                                OrderFilledEvent(
                                    symbol=symbol,
                                    action="SELL",
                                    order_id=f.order_id,
                                    filled_quantity=f.filled_quantity,
                                    filled_price=f.filled_price,
                                )
                            )
                            await b.event_bus.publish(
                                PositionUpdateEvent(
                                    symbol=symbol,
                                    action="closed",
                                    quantity=f.filled_quantity,
                                    avg_cost=f.filled_price,
                                )
                            )

                    # ── Check bracket OCO for live ccxt broker ──
                    if isinstance(b.crypto_broker, CcxtBroker):
                        try:
                            await b.crypto_broker.check_bracket_orders()
                        except Exception:
                            logger.debug("Crypto bracket order check failed")

                    # ── Daily performance snapshot at midnight UTC ──
                    if self._last_daily_perf_date != now.date():
                        await self._record_daily_performance(
                            now.strftime("%Y-%m-%d"),
                        )
                        self._last_daily_perf_date = now.date()

                    # ── Update shared system state for dashboard ──
                    active_positions = [p for p in positions if p.quantity > 0]
                    _crypto_dir_trained = (
                        getattr(b.crypto_ml_models, "_direction_model", None) is not None
                        and getattr(b.crypto_ml_models._direction_model, "is_trained", False)
                    ) if b.crypto_ml_models else False
                    _crypto_vol_trained = (
                        getattr(b.crypto_ml_models, "_volatility_model", None) is not None
                        and getattr(b.crypto_ml_models._volatility_model, "is_trained", False)
                    ) if b.crypto_ml_models else False
                    _crypto_ml_status = "ready" if _crypto_dir_trained else "cold_start"
                    b.system_state["crypto"] = {
                        **b.system_state.get("crypto", {}),
                        "enabled": True,
                        "exchange": b.config.crypto.exchange_id,
                        "sandbox": b.config.crypto.sandbox,
                        "regime_label": regime.label if regime else "--",
                        "regime_score": regime.score if regime else 0.0,
                        "fear_greed": regime.vix_level if regime and regime.vix_level else 0,
                        "symbols_scanned": len(tier1_symbols),
                        "signals_generated": len(signals),
                        "last_scan": now.isoformat(),
                        "last_scan_time": now.isoformat() + "Z",
                        "positions": len(active_positions),
                        "ml_status": _crypto_ml_status,
                        "ml": {
                            "status": _crypto_ml_status,
                            "direction_trained": _crypto_dir_trained,
                            "volatility_trained": _crypto_vol_trained,
                            "last_retrain": self._ml_last_retrain_iso,
                        },
                    }

                    # ── Push crypto state to Telegram for /status (merge, don't overwrite stock) ──
                    if b.telegram and hasattr(b.telegram, "set_system_state"):
                        existing = getattr(b.telegram, "_system_state", {})
                        # Only set if stock engine hasn't populated it yet (empty or dashes)
                        if not existing or existing.get("market_phase") == "--":
                            b.telegram.set_system_state({
                                "market_phase": "crypto_24_7",
                                "regime": regime.label if regime and hasattr(regime, "label") else "--",
                                "vix": regime.vix_level if regime and regime.vix_level else 0,
                                "ml_trained": getattr(b.crypto_ml_models, '_direction_model', None) is not None and b.crypto_ml_models._direction_model.is_trained if b.crypto_ml_models else False,
                                "last_scan": now.strftime("%H:%M"),
                            })

                    # ── Publish cycle-complete event ──
                    scan_duration = (datetime.now(timezone.utc) - now).total_seconds()
                    await b.event_bus.publish(
                        CycleCompleteEvent(
                            tier="crypto",
                            symbols_scanned=len(tier1_symbols),
                            signals_generated=len(signals),
                            trades_executed=1 if executed else 0,
                            duration_seconds=scan_duration,
                            asset_class="crypto",
                        )
                    )

                    # ── Sleep until next cycle (or shutdown) ──
                    try:
                        await asyncio.wait_for(
                            self._shutdown.wait(), timeout=interval,
                        )
                        break  # shutdown was set
                    except asyncio.TimeoutError:
                        continue

                except asyncio.CancelledError:
                    raise  # Must propagate cancellation
                except Exception:
                    logger.exception("Crypto trading cycle failed, will retry next cycle")
                    try:
                        await asyncio.wait_for(self._shutdown.wait(), timeout=60)
                        break
                    except asyncio.TimeoutError:
                        continue

        except asyncio.CancelledError:
            logger.info("Crypto engine cancelled (shutdown requested)")
        except KeyboardInterrupt:
            logger.info("Crypto engine: keyboard interrupt")

    # ------------------------------------------------------------------ #
    # Per-symbol analysis pipeline
    # ------------------------------------------------------------------ #

    async def _load_trade_stats_cache(self, symbols: list[str]) -> dict[str, dict]:
        """Bulk-load per-symbol trade outcome stats for the ML feature vector.

        Returns a dict keyed by symbol. Missing symbols are omitted (caller
        treats absence as None / neutral defaults).  One DB round-trip for the
        full scan batch — avoids a separate query per-symbol per-cycle.
        """
        cache: dict[str, dict] = {}
        b = self._b
        if b.db is None or not symbols:
            return cache
        try:
            from mrmrktkt.storage.models import Trade
            from sqlalchemy import select, func, case
            async with b.db.session() as session:
                rows = await session.execute(
                    select(
                        Trade.symbol,
                        func.count().label("n"),
                        func.sum(case((Trade.pnl_dollars > 0, 1), else_=0)).label("wins"),
                        func.avg(Trade.pnl_percent).label("avg_pnl"),
                        func.sum(case((Trade.exit_type == "sl_hit", 1), else_=0)).label("sl_hits"),
                    )
                    .where(Trade.exit_time.isnot(None))
                    .where(Trade.symbol.in_(symbols))
                    .group_by(Trade.symbol)
                )
                for row in rows:
                    if row.n and row.n > 0:
                        cache[row.symbol] = {
                            "win_rate": (row.wins or 0) / row.n,
                            "avg_pnl": float(row.avg_pnl or 0.0),
                            "sl_hit_rate": (row.sl_hits or 0) / row.n,
                            "trade_count": row.n,
                        }
        except Exception:
            logger.debug("Failed to load crypto trade stats cache, using neutral defaults")
        return cache

    async def run_crypto_analysis(
        self,
        symbol: str,
        regime: MarketRegime,
        portfolio: PortfolioState,
        positions: list,
        trade_stats_cache: dict | None = None,
    ) -> TradeSignal | None:
        """Run the full crypto analysis pipeline for one symbol.

        Steps:
        1. Fetch OHLCV history via ccxt data source
        2. Feed current quote to paper broker
        3. Technical analysis (generic, works on any OHLCV)
        4. Sentiment analysis (Google News for crypto search name)
        5. Stub fundamentals (always zero)
        6. ML prediction
        7. Combined scoring with CRYPTO weights
        8. Strategy evaluation (halal gate bypassed)
        9. Persist analysis snapshot to DB
        10. Persist signal if generated

        Returns a TradeSignal or None.
        """
        b = self._b

        # Skip symbols known to be invalid on the exchange
        if hasattr(b.crypto_data, 'bad_symbols') and symbol in b.crypto_data.bad_symbols:
            return None

        try:
            # 1. Fetch historical candles via ccxt data source
            candles = await b.crypto_data.fetch_history(
                symbol, timeframe="1d", limit=365,
            )
            if not candles or len(candles) < 50:
                logger.debug(
                    "%s: insufficient candle data (%d), skipping",
                    symbol, len(candles) if candles else 0,
                )
                return None

            # Filter invalid candles
            candles = [c for c in candles if c.close > 0 and c.volume >= 0]
            if len(candles) < 50:
                logger.debug(
                    "%s: insufficient valid candles after filter (%d), skipping",
                    symbol, len(candles),
                )
                return None

            current_price = candles[-1].close

            # 2. Feed current quote to paper broker for SL/TP simulation
            if isinstance(b.crypto_broker, PaperBroker):
                b.crypto_broker.update_quote(
                    Quote(
                        symbol=symbol,
                        bid=current_price * 0.999,
                        ask=current_price * 1.001,
                        last=current_price,
                        volume=candles[-1].volume,
                    )
                )

            # 3. Technical analysis (fully generic, works on any OHLCV)
            technical = b.tech_analyzer.analyze(candles)

            # 3b. UT Bot indicator (crypto-specific trailing stop crossover)
            ut_bot = compute_ut_bot(candles, key_value=1.0, atr_period=10)

            # 4. Sentiment analysis (Google News for crypto terms)
            base_ticker = symbol.split("/")[0]
            search_name = _CRYPTO_SEARCH_NAMES.get(base_ticker, base_ticker)
            sentiment: SentimentScore | None = None
            try:
                news_events = await asyncio.wait_for(
                    b.news.search(search_name), timeout=15,
                )
                if news_events:
                    sentiment = await asyncio.wait_for(
                        b.sent_analyzer.analyze(news_events), timeout=60,
                    )
                    if not isinstance(sentiment, SentimentScore):
                        sentiment = None
            except asyncio.TimeoutError:
                logger.debug(
                    "%s: sentiment fetch/analysis timed out", symbol,
                )
            except Exception:
                logger.debug(
                    "%s: sentiment analysis failed, continuing without", symbol,
                )

            # 5. No fundamentals for crypto -- pass stub data
            fund_result = FundamentalScore(score=0.0)
            # build_feature_vector needs raw FundamentalData + EarningsInfo
            fund_data_stub = FundamentalData(symbol=symbol)
            earnings_stub = None

            # 6. ML prediction
            trade_stats = (trade_stats_cache or {}).get(symbol)

            # Compute sentiment velocity (current − previous news sentiment)
            _sent_velocity = 0.0
            _current_news = sentiment.news_score if sentiment else 0.0
            if b.db is not None:
                try:
                    from sqlalchemy import select as _sv_sel
                    async with b.db.session() as _sv_sess:
                        _prev = await _sv_sess.execute(
                            _sv_sel(AnalysisSnapshot.news_sentiment)
                            .where(AnalysisSnapshot.symbol == symbol)
                            .where(AnalysisSnapshot.sector == "crypto")
                            .order_by(AnalysisSnapshot.timestamp.desc())
                            .limit(1)
                        )
                        _prev_val = _prev.scalar()
                        if _prev_val is not None:
                            _sent_velocity = _current_news - float(_prev_val)
                except Exception:
                    logger.debug("%s: failed to query previous crypto sentiment", symbol)

            # Cross-asset correlations (VIX and BTC)
            _symbol_closes = [c.close for c in candles[-20:]]
            _corr_vix = compute_correlation(_symbol_closes, self._vix_closes)
            _corr_btc = compute_correlation(_symbol_closes, self._btc_closes)

            features = build_feature_vector(
                technical=technical,
                fundamentals=fund_data_stub,
                earnings=earnings_stub,
                sentiment=sentiment,
                regime=regime,
                current_price=current_price,
                trade_stats=trade_stats,
                sentiment_velocity=_sent_velocity,
                corr_vix=_corr_vix,
                corr_btc=_corr_btc,
            )
            # Query distinct calendar days of snapshots for this symbol so ML
            # cold-start logic reflects actual elapsed days, not snapshot count
            # (multiple snapshots per day are collected each scan cycle).
            days_of_data = 0
            if b.db is not None:
                try:
                    from sqlalchemy import select, func
                    async with b.db.session() as session:
                        count_result = await session.execute(
                            select(
                                func.count(
                                    func.distinct(
                                        func.date(AnalysisSnapshot.timestamp)
                                    )
                                )
                            )
                            .where(AnalysisSnapshot.symbol == symbol)
                            .where(AnalysisSnapshot.sector == "crypto")
                        )
                        days_of_data = count_result.scalar() or 0
                except Exception:
                    logger.debug(
                        "%s: failed to query distinct snapshot days for ML cold start",
                        symbol,
                    )
            if b.crypto_ml_models is not None:
                ml_score = b.crypto_ml_models.predict(
                    symbol, days_of_data=days_of_data, features=features,
                )
            else:
                from mrmrktkt.analysis.ml_models import MLScore, MLStatus
                ml_score = MLScore(score=0.0, confidence=0.0, status=MLStatus.NO_DATA)

            # 7. Combined scoring with CRYPTO weights
            stock_type = classify_crypto(symbol)
            analysis = b.scorer.score(
                symbol=symbol,
                technical=technical,
                fundamental=fund_result,
                sentiment=sentiment,
                ml=ml_score,
                regime=regime,
                stock_type=stock_type,
            )

            # 7b. Blend UT Bot signal into final score (crypto only)
            if ut_bot.score != 0:
                ut_weight = 0.20
                blended = analysis.final_score * (1 - ut_weight) + ut_bot.score * ut_weight
                analysis.final_score = round(max(-1.0, min(1.0, blended)), 4)

            logger.info(
                "%s: scores tech=%.3f sent=%.3f ml=%.3f ut_bot=%+.3f -> final=%.3f",
                symbol,
                technical.score if technical else 0,
                sentiment.score if sentiment else 0,
                ml_score.score if ml_score else 0,
                ut_bot.score,
                analysis.final_score,
            )

            # 8. Strategy evaluation (halal gate bypassed with compliant stub)
            if current_price <= 0:
                logger.debug(
                    "%s: invalid price (%.2f), skipping", symbol, current_price,
                )
                return None

            halal_stub = ScreeningResult(
                symbol=symbol,
                is_compliant=True,
            )

            has_position = any(p.symbol == symbol for p in positions)

            ml_vol = ml_score.volatility_score if ml_score else None
            signal = b.crypto_strategy.evaluate(
                result=analysis,
                screening=halal_stub,
                technical=technical,
                portfolio=portfolio,
                current_price=current_price,
                has_position=has_position,
                sector="crypto",
                instrument=Instrument.SPOT,
                ml_volatility=ml_vol,
            )

            # 9. Persist analysis snapshot to DB
            if b.db is not None:
                try:
                    snapshot = AnalysisSnapshot(
                        symbol=symbol,
                        rsi=technical.rsi,
                        macd=technical.macd_value,
                        mfi=technical.mfi,
                        obv=technical.obv,
                        cmf=technical.cmf,
                        vwap=technical.vwap,
                        atr=technical.atr,
                        bollinger_position=technical.bb_percent,
                        sma_20=technical.sma_20,
                        sma_50=technical.sma_50,
                        sma_200=technical.sma_200,
                        volume_sma_20=technical.volume_sma_20,
                        regime_score=regime.score if regime else 0.0,
                        regime_label=regime.label if regime else "",
                        news_sentiment=sentiment.news_score if sentiment else None,
                        social_sentiment=sentiment.social_score if sentiment else None,
                        asset_class="crypto",
                        sector="crypto",
                        sub_industry=base_ticker,
                        ml_prediction=ml_score.score,
                        final_score=analysis.final_score,
                        sentiment_velocity=_sent_velocity,
                        corr_vix_20d=_corr_vix,
                        corr_btc_20d=_corr_btc,
                        close_price=current_price,
                        raw_data_json={
                            "ut_bot_signal": ut_bot.signal,
                            "ut_bot_position": ut_bot.position,
                            "ut_bot_trailing_stop": ut_bot.trailing_stop,
                            "ut_bot_score": ut_bot.score,
                        },
                    )
                    async with b.db.session() as session:
                        session.add(snapshot)
                        await session.commit()
                except Exception:
                    logger.debug(
                        "Failed to persist crypto analysis snapshot for %s", symbol,
                    )

            # 10. Persist signal to DB (whether acted on or not)
            if b.db is not None:
                try:
                    signal_action = signal.action.value if signal else "hold"
                    sig_record = Signal(
                        symbol=symbol,
                        action=signal_action,
                        instrument_type=signal.instrument.value.upper() if signal else None,
                        score=analysis.final_score,
                        technical_score=technical.score,
                        fundamental_score=0.0,
                        sentiment_score=sentiment.score if sentiment else None,
                        ml_score=ml_score.score,
                        strategy_name="crypto_spot",
                        acted_on=False,
                        skip_reason=None if signal else "below_threshold",
                    )
                    async with b.db.session() as session:
                        session.add(sig_record)
                        await session.commit()
                except Exception:
                    logger.debug(
                        "Failed to persist crypto signal for %s", symbol,
                    )

            # Publish analysis cycle event for live dashboard feed
            if b.event_bus:
                await b.event_bus.publish(
                    AnalysisCycleEvent(
                        symbol=symbol,
                        style="crypto_spot",
                        technical_score=technical.score if technical else 0,
                        fundamental_score=0.0,
                        sentiment_score=sentiment.score if sentiment else 0,
                        ml_score=ml_score.score if ml_score else 0,
                        combined_score=analysis.final_score,
                        signal=signal.action.value if signal else "HOLD",
                        reason=signal.reason[:80] if signal and signal.reason else "",
                        anchor_trend="",
                        gate_passed=True,
                        asset_class="crypto",
                    )
                )

            # Update position current_price and unrealized P&L in DB
            if b.db is not None and current_price > 0:
                try:
                    from mrmrktkt.storage.models import Position
                    from sqlalchemy import select as _pos_select
                    async with b.db.session() as session:
                        pos_result = await session.execute(
                            _pos_select(Position).where(
                                Position.symbol == symbol,
                                Position.status == "open",
                            )
                        )
                        pos = pos_result.scalar_one_or_none()
                        if pos and pos.entry_price:
                            pos.current_price = current_price
                            pos.unrealized_pnl = (
                                (current_price - pos.entry_price) * pos.quantity
                            )
                            await session.commit()
                except Exception:
                    pass  # Non-critical

            # Feed quote to paper broker before order placement
            if signal and isinstance(b.crypto_broker, PaperBroker):
                b.crypto_broker.update_quote(
                    Quote(
                        symbol=symbol,
                        bid=current_price * 0.999,
                        ask=current_price * 1.001,
                        last=current_price,
                        volume=candles[-1].volume,
                    )
                )

            # Cache sentiment score for use in the Telegram record_signal call
            self._sentiment_cache[symbol] = sentiment.score if sentiment else 0.0

            return signal

        except Exception:
            logger.exception("Crypto analysis failed for %s", symbol)
            return None

    # ------------------------------------------------------------------ #
    # Regime detection
    # ------------------------------------------------------------------ #

    async def _detect_crypto_regime(self) -> MarketRegime:
        """Detect crypto market regime using BTC + Fear/Greed + BTC dominance."""
        b = self._b
        try:
            btc_candles = await b.crypto_data.fetch_history(
                "BTC/USDT", timeframe="1d", limit=250,
            )

            fear_greed: float | None = None
            btc_dominance: float | None = None
            if b.crypto_macro:
                try:
                    fear_greed = await b.crypto_macro.fetch_fear_greed()
                except Exception:
                    logger.debug("Crypto Fear & Greed fetch failed")
                try:
                    global_data = await b.crypto_macro.fetch_global()
                    if global_data:
                        btc_dominance = global_data.btc_dominance
                except Exception:
                    logger.debug("Crypto global data fetch failed")

            regime = b.crypto_regime_detector.detect(
                btc_candles=btc_candles,
                fear_greed=fear_greed,
                btc_dominance=btc_dominance,
            )
            self._last_regime = regime
            logger.info(
                "Crypto regime: %s (F&G=%.0f, BTC.D=%.1f%%)",
                regime.label,
                fear_greed or 0,
                btc_dominance or 0,
            )
            return regime

        except Exception:
            logger.exception("Crypto regime detection failed")
            return self._last_regime or MarketRegime()

    # ------------------------------------------------------------------ #
    # Portfolio state
    # ------------------------------------------------------------------ #

    async def _build_portfolio_state(self, positions: list) -> PortfolioState:
        """Build portfolio state from the crypto broker account."""
        account = await self._b.crypto_broker.get_account()
        deployed = sum(p.market_value for p in positions)
        # Total capital = cash + deployed (not just USDT balance)
        total_capital = account.cash_balance + deployed
        if total_capital <= 0:
            total_capital = 1.0

        return PortfolioState(
            open_positions=len(positions),
            total_capital=total_capital,
            deployed_capital=deployed,
            options_capital=0.0,
            sector_exposures={
                "crypto": deployed / total_capital * 100,
            },
            daily_pnl_pct=(
                account.unrealized_pnl / total_capital * 100
            ) if total_capital > 1 else 0.0,
        )

    # ------------------------------------------------------------------ #
    # Daily performance recording
    # ------------------------------------------------------------------ #

    async def _record_daily_performance(self, date_str: str) -> None:
        """Record end-of-day performance snapshot to DailyPerformance table.

        Uses a ``crypto_`` prefix on the date key so that crypto and stock
        daily performance records coexist in the same table without collision.
        """
        from mrmrktkt.storage.models import DailyPerformance, Trade
        from sqlalchemy import select

        b = self._b
        crypto_date_key = f"crypto_{date_str}"

        try:
            account = await b.crypto_broker.get_account()

            async with b.db.session() as session:
                # Check if already recorded today
                existing = await session.execute(
                    select(DailyPerformance).where(
                        DailyPerformance.date == crypto_date_key,
                    )
                )
                if existing.scalar_one_or_none() is not None:
                    return  # Already recorded

                # Query today's closed crypto trades
                day_start = datetime.strptime(date_str, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc,
                )
                day_end = day_start + timedelta(days=1)
                today_trades_result = await session.execute(
                    select(Trade).where(
                        Trade.status == "closed",
                        Trade.exit_time >= day_start,
                        Trade.exit_time < day_end,
                        Trade.symbol.like("%/%"),  # crypto symbols contain "/"
                    )
                )
                trades = today_trades_result.scalars().all()

                trade_count = len(trades)
                pnl_list = [t.pnl_dollars or 0.0 for t in trades]
                wins = [p for p in pnl_list if p > 0]
                losses = [p for p in pnl_list if p <= 0]
                fees = sum(t.fees or 0.0 for t in trades)

                perf = DailyPerformance(
                    date=crypto_date_key,
                    starting_balance=account.net_liquidation - sum(pnl_list),
                    ending_balance=account.net_liquidation,
                    total_pnl=sum(pnl_list),
                    trade_count=trade_count,
                    win_count=len(wins),
                    loss_count=len(losses),
                    win_rate=(len(wins) / trade_count * 100)
                    if trade_count > 0
                    else 0.0,
                    best_trade=max(pnl_list) if pnl_list else 0.0,
                    worst_trade=min(pnl_list) if pnl_list else 0.0,
                    fees_total=fees,
                )
                session.add(perf)
                await session.commit()
                logger.info(
                    "Crypto daily performance recorded for %s: P&L=$%.2f, %d trades",
                    date_str,
                    sum(pnl_list),
                    trade_count,
                )
        except Exception:
            logger.debug("Failed to record crypto daily performance for %s", date_str)
