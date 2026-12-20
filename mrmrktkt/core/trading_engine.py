"""Trading engine: runs the main analysis -> strategy -> execution loop.

Extracts the trading loop and run_analysis_cycle from the original main()
into a TradingEngine class. All module-level globals (_last_retrain_date,
_sector_cache) become instance variables.
"""
import asyncio
import logging
from datetime import UTC, datetime, timedelta, timezone

from mrmrktkt.core.circuit_breaker import RateLimiter
from mrmrktkt.core.event_bus import EventBus, AnalysisCycleEvent, CycleCompleteEvent, MLTrainingEvent
from mrmrktkt.core.health import HealthAlertEvent
from mrmrktkt.core.scheduler import MarketPhase, get_market_phase, is_trading_day
from mrmrktkt.data.base import Quote
from mrmrktkt.analysis.technical import TechnicalAnalyzer, TechnicalParams
from mrmrktkt.analysis.multi_timeframe import analyze_tiers
from mrmrktkt.analysis.features import build_feature_vector, compute_correlation
from mrmrktkt.analysis.regime import RegimeDetector, RegimeInputs
from mrmrktkt.analysis.scorer import classify_stock
from mrmrktkt.analysis.sentiment import SentimentScore
from mrmrktkt.strategy.signals import Action, Instrument, TradeSignal
from mrmrktkt.strategy.risk import PortfolioState, check_portfolio_risk
from mrmrktkt.strategy.style_selector import select_style, StyleDecision
from mrmrktkt.strategy.watchlist import WatchlistTier
from mrmrktkt.execution.paper import PaperBroker
from mrmrktkt.execution.manager import OrderFilledEvent, PositionUpdateEvent
from mrmrktkt.storage.models import AnalysisSnapshot, Signal
from mrmrktkt.analysis.ml_training import retrain_models

logger = logging.getLogger("mrmrktkt")

# Scan intervals per market phase (seconds)
_INTERVALS = {
    MarketPhase.MARKET_OPEN: 60,      # Every minute during market
    MarketPhase.PRE_MARKET: 300,      # Every 5 min pre-market
    MarketPhase.AFTER_HOURS: 300,     # Every 5 min after hours
    MarketPhase.OVERNIGHT: 1800,      # Every 30 min overnight (was 600)
}

# Weekend/holiday: much longer interval
_WEEKEND_INTERVAL = 3600  # 1 hour


def _has_position_or_pending_buy(symbol, positions, pending_buy_orders=()) -> bool:
    """Reserve a symbol while its BUY is waiting to fill."""
    return any(p.symbol == symbol for p in positions) or any(
        pending_symbol == symbol for pending_symbol, _ in pending_buy_orders
    )


class TradingEngine:
    """Runs the continuous trading loop.

    Args:
        bootstrap: Initialized SystemBootstrap with all components.
    """

    def __init__(self, bootstrap) -> None:
        self._b = bootstrap  # Access all components via bootstrap
        self._sector_cache: dict[str, str] = {}
        self._last_prices: dict[str, float] = {}
        self._last_retrain_date = None
        self._last_off_list_warning_date = None
        self._ml_last_retrain_iso: str | None = None  # ISO timestamp for WS push
        self._shutdown = asyncio.Event()
        self._gap_check_file = bootstrap.data_dir / ".gap_check_date"
        self._gap_check_done_today = self._load_gap_check_date()
        self._last_regime = None  # cached regime for overnight reuse

        # Rate limiter for Yahoo API calls (5 requests/second matches yfinance limit)
        self._yahoo_limiter = RateLimiter(max_calls=5, period=1.0)

        # Pending state updates accumulated during each cycle, flushed atomically
        # at the end of the cycle to avoid partial reads by the dashboard.
        self._pending_state: dict = {}
        self._pending_nested: dict[str, dict] = {}

        # Per-symbol sentiment score cache: populated in run_analysis_cycle,
        # consumed in the record_signal call for Telegram alerts.
        self._sentiment_cache: dict[str, float] = {}

        # Cross-asset correlation caches (refreshed each active cycle)
        self._vix_closes: list[float] = []
        self._btc_closes: list[float] = []

        # Drawdown / weekly-loss tracking (mirrors CryptoTradingEngine pattern)
        self._peak_equity: float = 0.0
        self._weekly_start_equity: float = 0.0
        self._weekly_start_date = None

        # Trailing stop ratchet state (tracks highest price and ATR per symbol)
        self._highest_prices: dict[str, float] = {}
        self._trailing_atrs: dict[str, float] = {}

        # Track Alpaca bracket fills we've already processed (by order ID)
        self._processed_bracket_fills: set[str] = set()

        # Stall watchdog: timestamp of the last successful cycle completion.
        # Used to detect silent loop stalls (PC sleep, DNS outages) that
        # leave the process alive but stop the scan loop for hours. The
        # watchdog only flags gaps during MARKET_OPEN — overnight gaps
        # are normal.
        self._last_cycle_complete_ts: datetime | None = None

    def _queue_state(self, **kwargs) -> None:
        """Queue flat key-value updates for the next atomic flush."""
        self._pending_state.update(kwargs)

    def _queue_nested_state(self, key: str, values: dict) -> None:
        """Queue a nested dict update for the next atomic flush."""
        if key not in self._pending_nested:
            self._pending_nested[key] = {}
        self._pending_nested[key].update(values)

    def _flush_state(self) -> None:
        """Flush accumulated updates into system_state in-place.

        Builds a new dict from the current state plus all pending updates,
        then mutates the existing dict so that any external references
        (e.g. the dashboard) continue to see the same object.
        """
        b = self._b
        new_state = {**b.system_state}
        new_state.update(self._pending_state)
        # Merge nested dicts
        for key, nested_updates in self._pending_nested.items():
            existing = new_state.get(key, {})
            if isinstance(existing, dict):
                new_state[key] = {**existing, **nested_updates}
            else:
                new_state[key] = nested_updates
        b.system_state.clear()
        b.system_state.update(new_state)  # in-place update preserves dashboard reference
        self._pending_state = {}
        self._pending_nested = {}

    def request_shutdown(self) -> None:
        """Signal the trading loop to stop."""
        self._shutdown.set()

    async def _rate_limited_yahoo(self) -> None:
        """Wait until Yahoo API rate limit allows another call."""
        while not await self._yahoo_limiter.acquire():
            await asyncio.sleep(0.1)

    def _load_gap_check_date(self):
        """Load persisted gap check date to survive restarts."""
        try:
            if self._gap_check_file.exists():
                date_str = self._gap_check_file.read_text().strip()
                from datetime import date as date_type
                return date_type.fromisoformat(date_str)
        except Exception:
            pass
        return None

    def _save_gap_check_date(self, d):
        """Persist gap check date so restarts don't re-fire alerts."""
        try:
            self._gap_check_file.write_text(str(d))
        except Exception:
            pass

    async def _seed_trailing_state(self, positions: list) -> None:
        """Seed highest_price and trailing_atr for positions not yet tracked.

        Derives trailing_atr from the distance between entry price and the
        current stop-loss order.

        Re-attempts trailing_atr extraction every cycle for symbols that
        have a high-water-mark entry but no ATR yet — this happens when a
        brand-new position's bracket OCO child legs haven't been activated
        at Alpaca by the time the first seed runs (typical race during
        market-open fills). Without this retry, such positions stay stuck
        in ``_highest_prices`` forever without an ATR and the ratchet
        skips them on every cycle.

        Two-tier ATR backfill (covers EVERY position with hp=True/atr=False,
        not only the original startup-stuck symbols):
        1. Primary: derive ATR from broker SL distance (works once OCO
           child legs surface at Alpaca).
        2. Fallback: query the latest ``AnalysisSnapshot.atr`` for that
           symbol from the database. Covers positions whose SL leg never
           shows up (stale broker cache, post-restart, manual cancels)
           but for which the analysis pipeline has produced an ATR.
        """
        known = set(self._highest_prices.keys())
        position_symbols = {p.symbol for p in positions}

        # Clean up symbols no longer held
        for sym in known - position_symbols:
            self._highest_prices.pop(sym, None)
            self._trailing_atrs.pop(sym, None)

        # Symbols needing work: brand-new positions, plus positions we
        # know about but haven't been able to derive an ATR for yet.
        new_symbols = position_symbols - known
        missing_atr = position_symbols - set(self._trailing_atrs.keys())
        needs_seed = new_symbols | missing_atr
        if not needs_seed:
            return

        # Get open orders to find current SL levels
        try:
            broker = self._b.broker
            if hasattr(broker, 'get_pending_orders'):
                orders = await asyncio.to_thread(broker.get_pending_orders)
            else:
                orders = []
        except Exception:
            orders = []

        # Map symbol -> stop_price from existing stop orders
        from mrmrktkt.strategy.signals import Action
        sl_by_symbol: dict[str, float] = {}
        for order in orders:
            if (
                hasattr(order, 'stop_price') and order.stop_price
                and order.stop_price > 0
                and hasattr(order, 'action')
                and order.action == Action.SELL
            ):
                sl_by_symbol[order.symbol] = order.stop_price

        for pos in positions:
            if pos.symbol not in needs_seed:
                continue

            # Seed highest_price ONCE for brand-new symbols. Don't reset
            # an existing high-water mark on the ATR-retry path.
            if pos.symbol not in self._highest_prices:
                current_price = (
                    pos.market_value / pos.quantity if pos.quantity > 0 else pos.avg_cost
                )
                self._highest_prices[pos.symbol] = max(current_price, pos.avg_cost)

            # Derive trailing_atr from SL distance — only if not already set.
            if pos.symbol in self._trailing_atrs:
                continue
            sl_price = sl_by_symbol.get(pos.symbol)
            if sl_price and sl_price > 0 and pos.avg_cost > sl_price:
                sl_distance = pos.avg_cost - sl_price
                # Derive raw ATR from SL distance and the multiplier used at entry
                entry_multiplier = self._b.config.timeframe.risk.atr_sl_multiplier
                self._trailing_atrs[pos.symbol] = sl_distance / entry_multiplier
                logger.info(
                    "Trailing ratchet: seeded %s — entry=$%.2f, SL=$%.2f, ATR=%.4f, highest=$%.2f",
                    pos.symbol, pos.avg_cost, sl_price, self._trailing_atrs[pos.symbol],
                    self._highest_prices[pos.symbol],
                )
                continue

            # Fallback: SL-derivation failed. Backfill ATR from the most
            # recent stock AnalysisSnapshot for this symbol. This catches
            # NEW positions whose OCO leg never surfaces (manual cancel,
            # broker cache lag, restart) but which have been scored at
            # least once by the analysis pipeline.
            atr_from_db = await self._lookup_recent_atr(pos.symbol)
            if atr_from_db and atr_from_db > 0:
                self._trailing_atrs[pos.symbol] = atr_from_db
                logger.info(
                    "Trailing ratchet: seeded %s from AnalysisSnapshot — "
                    "entry=$%.2f, ATR=%.4f (SL leg unavailable), highest=$%.2f",
                    pos.symbol, pos.avg_cost, atr_from_db,
                    self._highest_prices[pos.symbol],
                )

    async def _lookup_recent_atr(self, symbol: str) -> float | None:
        """Return the most recent stock ``AnalysisSnapshot.atr`` for *symbol*.

        Used as the second-tier ATR backfill for ``_seed_trailing_state``
        when broker SL distance is unavailable. Returns ``None`` on any
        failure (DB missing, no snapshot, NULL atr, exception) — the
        caller treats absence as "still no ATR, retry next cycle".
        """
        b = self._b
        if b.db is None:
            return None
        try:
            from sqlalchemy import select as _sa_select, or_ as _sa_or
            async with b.db.session() as session:
                row = (await session.execute(
                    _sa_select(AnalysisSnapshot.atr)
                    .where(AnalysisSnapshot.symbol == symbol)
                    .where(AnalysisSnapshot.atr.isnot(None))
                    .where(_sa_or(
                        AnalysisSnapshot.asset_class.is_(None),
                        AnalysisSnapshot.asset_class != "crypto",
                    ))
                    .order_by(AnalysisSnapshot.timestamp.desc())
                    .limit(1)
                )).scalar_one_or_none()
                if row is None:
                    return None
                return float(row)
        except Exception:
            logger.debug("ATR backfill lookup failed for %s", symbol, exc_info=True)
            return None

    async def run(self) -> None:
        """Main trading loop. Runs until shutdown is requested."""
        b = self._b

        # Start write buffer background flushing
        b.write_buffer.start()

        logger.info("All systems initialized. Entering trading loop.")

        last_health_check = datetime.min.replace(tzinfo=timezone.utc)
        last_tier2_scan = datetime.min.replace(tzinfo=timezone.utc)

        try:
            while not self._shutdown.is_set():
              try:
                now = datetime.now(timezone.utc)
                phase = get_market_phase(now)

                # Refresh before any scan or weekend early-exit. Awaiting the
                # worker keeps stock analysis idle while membership changes.
                if b.halal_list_refreshed_date != now.date():
                    await asyncio.to_thread(b.refresh_halal_list)

                # ── Cycle stall watchdog ──
                # During MARKET_OPEN we expect a cycle every ~60s. Any gap
                # > 15 minutes means the loop went silent (PC sleep, DNS
                # outage, hung syscall). We don't kick or restart — just
                # WARN + publish a HealthAlertEvent so Telegram/dashboard
                # surface the problem.
                if (
                    self._last_cycle_complete_ts is not None
                    and phase == MarketPhase.MARKET_OPEN
                ):
                    gap = now - self._last_cycle_complete_ts
                    if gap > timedelta(minutes=15):
                        gap_min = int(gap.total_seconds() // 60)
                        msg = (
                            f"Cycle stall detected: {gap_min} min since last "
                            f"completed cycle during MARKET_OPEN (likely PC "
                            f"sleep / DNS outage). Positions went unmanaged."
                        )
                        logger.warning("Trading engine: %s", msg)
                        try:
                            await b.event_bus.publish(HealthAlertEvent(
                                check_name="cycle_stall",
                                status="unhealthy",
                                message=msg,
                            ))
                        except Exception:
                            logger.debug("Failed to publish cycle_stall alert", exc_info=True)

                # ── Health checks (frequency varies by phase) ──
                # Market open: every 5 min, After hours: every 15 min,
                # Overnight/weekend: handled by _run_off_day_tasks or skipped
                _health_interval = timedelta(minutes=5)
                if phase == MarketPhase.AFTER_HOURS:
                    _health_interval = timedelta(minutes=15)
                elif phase == MarketPhase.OVERNIGHT:
                    _health_interval = timedelta(minutes=30)

                if (now - last_health_check) > _health_interval:
                    health_results = await b.health.run_checks()
                    last_health_check = now
                    # Queue nested health dict for system.html
                    _health_map = {c.name: c.is_healthy for c in health_results}
                    self._queue_nested_state("health", {
                        "disk": _health_map.get("disk_space", False),
                        "memory": _health_map.get("memory", False),
                        "internet": _health_map.get("internet", False),
                        "database": _health_map.get("database", False),
                        "broker": _health_map.get("broker", False),
                    })

                # ── Weekend/Holiday Handling ──
                if not is_trading_day(now) and phase == MarketPhase.OVERNIGHT:
                    await self._warn_off_list_positions(now)
                    await self._run_off_day_tasks(now)
                    try:
                        await asyncio.wait_for(
                            self._shutdown.wait(), timeout=_WEEKEND_INTERVAL
                        )
                        break
                    except asyncio.TimeoutError:
                        continue

                # ── Nightly ML Retraining (overnight phase, once per day) ──
                if phase == MarketPhase.OVERNIGHT and self._last_retrain_date != now.date():
                    await b.event_bus.publish(
                        MLTrainingEvent(
                            status="started",
                            message="Nightly ML retraining started",
                        )
                    )
                    try:
                        await retrain_models(b.ml_models, b.db, b.model_dir, asset_class="stock")
                        await b.event_bus.publish(
                            MLTrainingEvent(
                                status="completed",
                                message="Nightly ML retraining completed",
                            )
                        )
                        self._ml_last_retrain_iso = datetime.now(timezone.utc).isoformat() + "Z"
                        self._queue_state(ml_status="trained")
                        self._queue_nested_state("ml", {
                            "status": "trained",
                            "last_retrain": self._ml_last_retrain_iso,
                        })
                    except Exception:
                        logger.exception("ML retraining failed")
                        await b.event_bus.publish(
                            MLTrainingEvent(
                                status="failed",
                                message="Nightly ML retraining failed",
                            )
                        )
                    self._last_retrain_date = now.date()

                # ── Regime Detection (only during active trading phases) ──
                if phase in (
                    MarketPhase.MARKET_OPEN,
                    MarketPhase.PRE_MARKET,
                    MarketPhase.AFTER_HOURS,
                ):
                    try:
                        await self._rate_limited_yahoo()
                        spy_candles = await b.yahoo.fetch_history("SPY", period="1y")
                        await self._rate_limited_yahoo()
                        vix_level = await b.yahoo.fetch_vix()
                        regime = b.regime_detector.detect(
                            RegimeInputs(
                                spy_candles=spy_candles,
                                vix_level=vix_level,
                            )
                        )
                        self._last_regime = regime
                        logger.info(
                            "Market regime: %s (score=%.2f, VIX=%.1f)",
                            regime.label,
                            regime.score,
                            vix_level,
                        )
                        # Queue system state for dashboard (flat + nested)
                        self._queue_state(
                            regime={"label": regime.label, "score": regime.score},
                            vix=vix_level,
                        )
                        self._queue_nested_state("market", {
                            "regime_label": regime.label,
                            "regime_score": regime.score,
                            "vix": vix_level,
                            "phase": phase.value,
                        })
                    except Exception:
                        logger.exception("Regime detection failed, using default")
                        from mrmrktkt.analysis.regime import MarketRegime as MR

                        regime = self._last_regime if self._last_regime else MR()

                    # ── Fetch VIX & BTC history for cross-asset correlation features ──
                    try:
                        await self._rate_limited_yahoo()
                        _vix_candles = await b.yahoo.fetch_history("^VIX", period="1mo")
                        self._vix_closes = [c.close for c in _vix_candles[-20:]] if _vix_candles else []
                    except Exception:
                        logger.debug("Failed to fetch VIX history for correlation")

                    try:
                        await self._rate_limited_yahoo()
                        _btc_candles = await b.yahoo.fetch_history("BTC-USD", period="1mo")
                        self._btc_closes = [c.close for c in _btc_candles[-20:]] if _btc_candles else []
                    except Exception:
                        logger.debug("Failed to fetch BTC history for correlation")
                else:
                    # Overnight: reuse last known regime, skip API call
                    from mrmrktkt.analysis.regime import MarketRegime as MR

                    regime = self._last_regime if self._last_regime else MR()

                self._queue_state(
                    market_phase=phase.value,
                    paused=bool(b.telegram and b.telegram.paused),
                )
                self._queue_nested_state("market", {"phase": phase.value})

                # A failed position snapshot aborts the cycle before analysis
                # or any bookkeeping can interpret the account as empty.
                positions = await b.broker.get_positions()
                pending_buy_orders = []
                pending_buys_failed = False
                try:
                    pending_buy_orders = await self._get_open_buy_orders(b.broker, positions)
                except Exception:
                    pending_buys_failed = True
                    logger.exception("Open BUY orders unavailable; blocking BUYs for this cycle")
                # Read positions after pending orders so fills between the
                # snapshots remain counted (temporarily twice is conservative).
                positions = await b.broker.get_positions()

                await self._warn_off_list_positions(now, positions)

                # ── Pre-market gap detection (once per day at pre-market start) ──
                if (
                    phase == MarketPhase.PRE_MARKET
                    and self._gap_check_done_today != now.date()
                ):
                    await self._check_overnight_gaps(positions)
                    self._gap_check_done_today = now.date()
                    self._save_gap_check_date(now.date())

                # Seed trailing ATR for new positions from their initial SL distance
                if hasattr(b.broker, 'ratchet_trailing_stops'):
                    await self._seed_trailing_state(positions)

                # ── Refresh quotes for open positions (paper broker) ──
                # Positions may have stale quotes if the symbol dropped out
                # of the active watchlist or quotes weren't saved properly.
                if isinstance(b.broker, PaperBroker) and positions:
                    position_symbols = {p.symbol for p in positions}
                    for sym in position_symbols:
                        try:
                            await self._rate_limited_yahoo()
                            history = await b.yahoo.fetch_history(sym, period="5d")
                            if history:
                                latest = history[-1]
                                b.broker.update_quote(
                                    Quote(
                                        symbol=sym,
                                        bid=latest.close * 0.999,
                                        ask=latest.close * 1.001,
                                        last=latest.close,
                                        volume=latest.volume,
                                    )
                                )
                        except Exception:
                            logger.debug("Failed to refresh quote for position %s", sym)

                portfolio = await self._build_portfolio_state(
                    b.broker, positions, pending_buy_orders
                )

                # ── Tier 1 Scan (only during active trading phases) ──
                _trade_stats_cache: dict = {}  # populated below, shared with tier-2
                tier2_symbols = []
                if phase in (
                    MarketPhase.MARKET_OPEN,
                    MarketPhase.PRE_MARKET,
                    MarketPhase.AFTER_HOURS,
                ):
                    tier1_symbols = b.watchlist.get_tier(WatchlistTier.TIER_1)
                    # Ensure held positions are always scanned (even if not in watchlist)
                    for position in positions:
                        if position.symbol not in tier1_symbols:
                            tier1_symbols.append(position.symbol)
                    # Use DB positions (broker may be empty, e.g. fresh IBKR connection)
                    try:
                        from mrmrktkt.storage.models import Position as _HeldPos
                        from sqlalchemy import select as _held_sel
                        async with b.db.session() as _held_sess:
                            _db_held = (await _held_sess.execute(
                                _held_sel(_HeldPos.symbol).where(
                                    _HeldPos.status == "open",
                                    ~_HeldPos.symbol.like("%/%"),
                                )
                            )).scalars().all()
                        for hs in _db_held:
                            if hs not in tier1_symbols:
                                tier1_symbols.append(hs)
                    except Exception:
                        pass
                    scan_sem = asyncio.Semaphore(5)

                    # Pre-load trade stats for all symbols in one DB round-trip
                    _trade_stats_cache = await self._load_trade_stats_cache(tier1_symbols)

                    async def _scan_symbol(sym, pending_snapshot=pending_buy_orders):
                        async with scan_sem:
                            return await self.run_analysis_cycle(
                                symbol=sym,
                                regime=regime,
                                portfolio=portfolio,
                                positions=positions,
                                trade_stats_cache=_trade_stats_cache,
                                pending_buy_orders=pending_snapshot,
                            )

                    t1_results = await asyncio.gather(
                        *[_scan_symbol(s) for s in tier1_symbols],
                        return_exceptions=True,
                    )
                    signals = [
                        r
                        for r in t1_results
                        if r is not None and not isinstance(r, Exception)
                    ]
                else:
                    # Overnight: no scanning, just maintenance
                    signals = []
                    tier1_symbols = []

                # ── Tier 2 Scan (every 15 minutes during market hours) ──
                if phase == MarketPhase.MARKET_OPEN:
                    if (now - last_tier2_scan) > timedelta(minutes=15):
                        scanned_symbols = set(tier1_symbols)
                        tier2_symbols = [
                            s for s in b.watchlist.get_tier(WatchlistTier.TIER_2)
                            if s not in scanned_symbols
                        ]
                        # Extend cache with any tier-2 symbols not already in tier-1
                        _t2_new = [s for s in tier2_symbols if s not in _trade_stats_cache]
                        if _t2_new:
                            _t2_extra = await self._load_trade_stats_cache(_t2_new)
                            _trade_stats_cache = {**_trade_stats_cache, **_t2_extra}

                        async def _scan_symbol_t2(sym, pending_snapshot=pending_buy_orders):
                            async with scan_sem:
                                return await self.run_analysis_cycle(
                                    symbol=sym,
                                    regime=regime,
                                    portfolio=portfolio,
                                    positions=positions,
                                    trade_stats_cache=_trade_stats_cache,
                                    pending_buy_orders=pending_snapshot,
                                )

                        t2_results = await asyncio.gather(
                            *[_scan_symbol_t2(s) for s in tier2_symbols],
                            return_exceptions=True,
                        )
                        for sym, sig in zip(tier2_symbols, t2_results):
                            if sig is not None and not isinstance(sig, Exception):
                                signals.append(sig)
                                b.watchlist.promote(sym, "signal_generated")
                        last_tier2_scan = now

                # ── Execute signals (top N by conviction) ──
                is_paused = b.telegram and b.telegram.paused
                _trades_executed = 0
                if signals and not is_paused:
                    max_sigs = b.config.scanner.max_signals_per_cycle
                    top_signals = b.strategy.resolve_conflicts(signals, max_signals=max_sigs)
                    # Orders may fill while the scan is running. Refresh before
                    # using its signals, and retain any earlier failure latch.
                    try:
                        pending_buy_orders = await self._get_open_buy_orders(b.broker, positions)
                    except Exception:
                        pending_buys_failed = True
                        logger.exception("Open BUY orders unavailable; blocking BUYs for this cycle")
                    positions = await b.broker.get_positions()
                    portfolio = await self._build_portfolio_state(
                        b.broker, positions, pending_buy_orders
                    )
                    for sig in top_signals:
                        if sig.action == Action.BUY:
                            if (
                                phase != MarketPhase.MARKET_OPEN
                                or get_market_phase(datetime.now(UTC)) != MarketPhase.MARKET_OPEN
                            ):
                                logger.info("Skipping BUY for %s outside regular market hours", sig.symbol)
                                continue
                            if pending_buys_failed:
                                logger.warning("Skipping BUY for %s: open orders unavailable", sig.symbol)
                                continue
                            if _has_position_or_pending_buy(sig.symbol, positions, pending_buy_orders):
                                logger.info("Skipping BUY for %s: position or pending BUY exists", sig.symbol)
                                continue
                            # Scans share a snapshot; recheck risk after each
                            # earlier trade has refreshed positions and orders.
                            checks = check_portfolio_risk(
                                config=b.config.risk,
                                state=portfolio,
                                new_trade_sector=self._sector_cache.get(sig.symbol, "Unknown"),
                                new_trade_capital=sig.entry_price * sig.position_size,
                                new_is_options=sig.instrument not in (Instrument.STOCK, Instrument.SPOT),
                            )
                            failed = [check.reason for check in checks if not check.passed]
                            if failed:
                                logger.info("Skipping BUY for %s: %s", sig.symbol, "; ".join(failed))
                                continue
                        # Record signal details for Telegram alert
                        if b.telegram:
                            b.telegram.record_signal(
                                sig.symbol,
                                {
                                    "stop_loss": sig.stop_loss,
                                    "take_profit": sig.take_profit,
                                    "score": sig.score,
                                    "analysis_score": sig.score,
                                    "strength": sig.reason,
                                    "regime": regime.label
                                    if hasattr(regime, "label")
                                    else "",
                                    "sentiment": self._sentiment_cache.get(sig.symbol, 0.0),
                                    "conviction": sig.conviction,
                                    "style_decision": sig.style or "fixed",
                                    "strategy": "buy_stock"
                                    if sig.action.value == "buy"
                                    else "sell_position",
                                },
                            )
                        result = await b.order_manager.execute_signal(sig)
                        if result:
                            _trades_executed += 1
                            b.strategy.record_trade(sig.symbol, now)
                            b.watchlist.record_activity(sig.symbol)
                            logger.info(
                                "Executed: %s %s %g @ %.2f",
                                sig.action.value,
                                sig.symbol,
                                result.filled_quantity,
                                result.filled_price,
                            )
                            # Refresh portfolio state after each trade
                            try:
                                pending_buy_orders = await self._get_open_buy_orders(b.broker, positions)
                            except Exception:
                                pending_buys_failed = True
                                logger.exception("Open BUY orders unavailable; blocking remaining BUYs this cycle")
                            positions = await b.broker.get_positions()
                            portfolio = await self._build_portfolio_state(
                                b.broker, positions, pending_buy_orders
                            )

                # ── Check pending orders (paper broker SL/TP simulation) ──
                if isinstance(b.broker, PaperBroker):
                    filled = b.broker.check_pending_orders_with_symbols()
                    for symbol, f in filled:
                        logger.info(
                            "SL/TP filled: %s %s @ %.2f",
                            symbol,
                            f.order_id,
                            f.filled_price,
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

                # ── Check Alpaca bracket fills (SL/TP triggered server-side) ──
                if hasattr(b.broker, 'check_bracket_fills'):
                    try:
                        bracket_fills = await b.broker.check_bracket_fills()
                        for symbol, f in bracket_fills:
                            if f.order_id in self._processed_bracket_fills:
                                continue
                            self._processed_bracket_fills.add(f.order_id)
                            exit_type = f.message  # "sl_hit" or "tp_hit"
                            logger.info(
                                "Alpaca bracket %s: %s qty=%.2f @ $%.2f",
                                exit_type, symbol,
                                f.filled_quantity, f.filled_price,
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
                            # Clean up trailing state for closed position
                            self._highest_prices.pop(symbol, None)
                            self._trailing_atrs.pop(symbol, None)
                    except Exception:
                        logger.debug("Alpaca bracket fill check failed", exc_info=True)

                # ── Ratchet trailing stops to lock in profits ──
                if (
                    phase == MarketPhase.MARKET_OPEN
                    and self._b.config.risk.trailing_ratchet_enabled
                    and hasattr(b.broker, 'ratchet_trailing_stops')
                    and self._highest_prices
                ):
                    try:
                        ratchet_actions = await b.broker.ratchet_trailing_stops(
                            highest_prices=self._highest_prices,
                            trailing_atr=self._trailing_atrs,
                            atr_multiplier=self._b.config.risk.trailing_ratchet_atr_multiplier,
                            reward_ratio=self._b.config.risk.trailing_ratchet_reward_ratio,
                            min_profit_pct=self._b.config.risk.trailing_ratchet_min_profit_pct,
                        )
                        if ratchet_actions:
                            ratcheted = [a for a in ratchet_actions if a.get("action") == "ratcheted"]
                            if ratcheted:
                                logger.info(
                                    "Trailing ratchet: updated SL/TP for %d positions: %s",
                                    len(ratcheted),
                                    [a["symbol"] for a in ratcheted],
                                )
                                # Update DB Position records with new SL/TP
                                if b.db is not None:
                                    for action in ratcheted:
                                        try:
                                            from mrmrktkt.storage.models import Position as DBPosition
                                            from sqlalchemy import update
                                            async with b.db.session() as session:
                                                await session.execute(
                                                    update(DBPosition)
                                                    .where(
                                                        DBPosition.symbol == action["symbol"],
                                                        DBPosition.status == "open",
                                                    )
                                                    .values(
                                                        stop_loss=action["new_sl"],
                                                        take_profit=action["new_tp"],
                                                    )
                                                )
                                                await session.commit()
                                        except Exception:
                                            logger.debug("Could not update DB SL/TP for %s", action["symbol"])
                    except Exception:
                        logger.warning("Trailing ratchet cycle failed", exc_info=True)

                # ── Retry any failed persistence records ──
                if b.trade_persistence.has_failed_records:
                    retried_trades = await b.trade_persistence.retry_failed_trades()
                    retried_positions = (
                        await b.trade_persistence.retry_failed_positions()
                    )
                    if retried_trades or retried_positions:
                        logger.info(
                            "Retried failed persistence: %d trades, %d positions",
                            retried_trades,
                            retried_positions,
                        )

                # ── Watchlist maintenance ──
                demoted = b.watchlist.check_inactive(inactive_days=5)
                if demoted:
                    logger.info("Demoted inactive symbols: %s", demoted)

                # ── Refresh prices for held positions not in scan list ──
                if b.db is not None:
                    try:
                        from mrmrktkt.storage.models import Position as _RefPos
                        from sqlalchemy import select as _ref_sel
                        async with b.db.session() as _ref_session:
                            _open_pos = (await _ref_session.execute(
                                _ref_sel(_RefPos).where(
                                    _RefPos.status == "open",
                                    ~_RefPos.symbol.like("%/%"),
                                )
                            )).scalars().all()
                            try:
                                scanned = set(tier1_symbols) | set(tier2_symbols)
                            except NameError:
                                scanned = set(tier1_symbols)
                            for _hp in _open_pos:
                                if _hp.symbol not in scanned and _hp.entry_price:
                                    try:
                                        _q = await b.data_source.fetch(
                                            _hp.symbol, interval="1d", period="5d"
                                        )
                                        if _q:
                                            _cp = _q[-1].close
                                            _hp.current_price = _cp
                                            _hp.unrealized_pnl = (
                                                (_cp - _hp.entry_price) * _hp.quantity
                                            )
                                    except Exception:
                                        pass
                            await _ref_session.commit()
                    except Exception:
                        logger.warning("Position price refresh failed", exc_info=True)

                # ── Record daily performance (once per market close) ──
                if phase == MarketPhase.AFTER_HOURS:
                    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    await self._record_daily_performance(today_str)

                # ── Queue system state updates for dashboard ──
                _dir_trained = getattr(
                    getattr(b.ml_models, "_direction_model", None), "is_trained", False
                )
                _vol_trained = getattr(
                    getattr(b.ml_models, "_volatility_model", None),
                    "is_trained",
                    False,
                )
                _ml_status = "trained" if _dir_trained else "cold_start"

                self._queue_state(
                    last_scan_time=datetime.now(timezone.utc).isoformat() + "Z",
                    symbols_scanned=len(tier1_symbols),
                    ml_status=_ml_status,
                )
                self._queue_nested_state("ml", {
                    "status": _ml_status,
                    "direction_trained": _dir_trained,
                    "volatility_trained": _vol_trained,
                    "last_retrain": self._ml_last_retrain_iso,
                })

                # Count analysis snapshots for ML training sample display
                # (exclude crypto snapshots so the stock ML sample count is accurate)
                try:
                    from sqlalchemy import select as _sa_select, func as _sa_func, or_ as _sa_or

                    async with b.db.session() as _ml_session:
                        _snap_result = await _ml_session.execute(
                            _sa_select(_sa_func.count(AnalysisSnapshot.id))
                            .where(_sa_or(
                                AnalysisSnapshot.sector.is_(None),
                                AnalysisSnapshot.sector != "crypto",
                            ))
                        )
                        _snap_count = _snap_result.scalar() or 0
                    self._queue_state(ml_samples=_snap_count)
                    self._queue_nested_state("ml", {"samples": _snap_count})
                except Exception:
                    pass

                # Queue nested info dict for system.html
                _uptime_secs = int(
                    (
                        datetime.now(timezone.utc)
                        - datetime.fromisoformat(b._uptime_start)
                    ).total_seconds()
                )
                _uptime_h = _uptime_secs // 3600
                _uptime_m = (_uptime_secs % 3600) // 60
                self._queue_nested_state("info", {
                    "uptime": f"{_uptime_h}h {_uptime_m}m",
                    "watchlist": {
                        "tier1": len(b.watchlist.get_tier(WatchlistTier.TIER_1)),
                        "tier2": len(b.watchlist.get_tier(WatchlistTier.TIER_2)),
                    },
                })

                # ── Atomically flush all queued state updates ──
                self._flush_state()

                # ── Stamp successful cycle completion for the stall watchdog ──
                self._last_cycle_complete_ts = datetime.now(timezone.utc)

                # ── Push system state to Telegram for /status command ──
                if b.telegram and hasattr(b.telegram, "set_system_state"):
                    b.telegram.set_system_state(
                        {
                            "market_phase": phase.value,
                            "regime": regime.label
                            if hasattr(regime, "label")
                            else "--",
                            "vix": b.system_state.get("vix", 0),
                            "ml_trained": b.system_state.get("ml_status")
                            == "trained",
                            "last_scan": datetime.now(timezone.utc).strftime(
                                "%H:%M"
                            ),
                        }
                    )

                # Publish cycle complete event (reuse best/result from execution above)
                scan_duration = (datetime.now(timezone.utc) - now).total_seconds()
                await b.event_bus.publish(
                    CycleCompleteEvent(
                        tier="tier1",
                        symbols_scanned=len(tier1_symbols),
                        signals_generated=len(signals),
                        trades_executed=_trades_executed,
                        duration_seconds=scan_duration,
                    )
                )

                # ── Sleep until next cycle ──
                interval = _INTERVALS.get(phase, 300)
                try:
                    await asyncio.wait_for(self._shutdown.wait(), timeout=interval)
                    break  # shutdown was set
                except asyncio.TimeoutError:
                    continue
              except asyncio.CancelledError:
                raise  # Must propagate cancellation
              except Exception:
                logger.exception("Trading cycle failed, will retry next cycle")
                try:
                    await asyncio.wait_for(self._shutdown.wait(), timeout=60)
                    break
                except asyncio.TimeoutError:
                    continue

        except asyncio.CancelledError:
            logger.info("Trading loop cancelled (shutdown requested)")
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt received")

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
            logger.debug("Failed to load trade stats cache, using neutral defaults")
        return cache

    async def run_analysis_cycle(
        self,
        symbol: str,
        regime,
        portfolio: PortfolioState,
        positions: list,
        trade_stats_cache: dict | None = None,
        pending_buy_orders: list[tuple[str, float]] | None = None,
    ) -> "TradeSignal | None":
        """Run the full analysis pipeline for one symbol. Returns TradeSignal or None."""
        b = self._b

        # Defaults for event publishing (updated as analysis progresses)
        style_name = ""
        anchor_trend_name = ""
        gate_passed = True

        # Local references to potentially overridden objects
        tf_config = b.tf_config
        anchor_analyzer = b.anchor_analyzer
        exec_analyzer = b.exec_analyzer
        tech_analyzer = b.tech_analyzer

        try:
            # 1. Fetch historical candles (use context tier settings if MTF enabled)
            ctx_period = tf_config.context.period if tf_config else "1y"
            ctx_interval = tf_config.context.interval if tf_config else "1d"
            await self._rate_limited_yahoo()
            candles = await b.yahoo.fetch_history(
                symbol, period=ctx_period, interval=ctx_interval
            )
            if not candles:
                logger.debug("%s: no historical data, skipping", symbol)
                return None

            # Filter out invalid candles
            candles = [c for c in candles if c.close > 0 and c.volume >= 0]
            if candles:
                self._last_prices[symbol] = candles[-1].close
            if len(candles) < 50:
                logger.debug(
                    "%s: insufficient valid candles (%d), skipping",
                    symbol,
                    len(candles),
                )
                return None

            # 2. Fetch fundamentals and earnings
            await self._rate_limited_yahoo()
            fundamentals, earnings = await asyncio.gather(
                b.yahoo.get_fundamentals(symbol),
                b.yahoo.get_earnings(symbol),
            )
            self._sector_cache[symbol] = fundamentals.sector

            # 2b. Pre-scan hard filters (price, volume, market cap)
            if b.config.scanner.enabled:
                from mrmrktkt.screening.pre_scan import passes_pre_scan

                scan_cfg = b.config.scanner
                scan_result = passes_pre_scan(
                    symbol,
                    candles,
                    fundamentals,
                    min_price=scan_cfg.min_price,
                    min_market_cap=scan_cfg.min_market_cap,
                    min_volume=scan_cfg.min_volume,
                    min_avg_volume=scan_cfg.min_avg_volume,
                    min_relative_volume=scan_cfg.min_relative_volume,
                )
                if not scan_result.passed:
                    logger.debug(
                        "%s: pre-scan rejected — %s", symbol, scan_result.reason
                    )
                    return None

            # 3. Halal screening
            screening = b.screener.screen(fundamentals)

            # Persist halal screening result (both compliant and non-compliant)
            if b.db:
                try:
                    from mrmrktkt.storage.models import HalalScreening

                    screening_record = HalalScreening(
                        symbol=symbol,
                        is_compliant=screening.is_compliant,
                        debt_ratio=screening.debt_ratio,
                        interest_income_ratio=screening.interest_income_ratio,
                        receivables_ratio=screening.receivables_ratio,
                        cash_securities_ratio=screening.cash_securities_ratio,
                        purification_ratio=screening.purification_ratio,
                    )
                    async with b.db.session() as session:
                        session.add(screening_record)
                        await session.commit()
                except Exception:
                    logger.debug("Failed to persist halal screening for %s", symbol)

            if not screening.is_compliant and not any(p.symbol == symbol for p in positions):
                logger.debug("%s: halal non-compliant, skipping", symbol)
                return None

            # 4. Fetch news/social
            try:
                news_events, social_events = await asyncio.gather(
                    b.news.search(symbol),
                    b.social.search(symbol),
                )
                all_events = news_events + social_events
            except Exception:
                logger.debug("%s: news/social fetch failed, continuing", symbol)
                all_events = []

            # Default price from context candles (may be overridden by execution tier)
            current_price = candles[-1].close if candles else 0.0

            # Update position current_price and unrealized P&L in DB early
            # (before any gate/veto can skip the rest of the pipeline)
            if b.db is not None and current_price > 0:
                try:
                    from mrmrktkt.storage.models import Position as _Pos
                    from sqlalchemy import select as _ps
                    async with b.db.session() as session:
                        _pr = await session.execute(
                            _ps(_Pos).where(
                                _Pos.symbol == symbol, _Pos.status == "open",
                            )
                        )
                        _p = _pr.scalar_one_or_none()
                        if _p and _p.entry_price:
                            _p.current_price = current_price
                            _p.unrealized_pnl = (
                                (current_price - _p.entry_price) * _p.quantity
                            )
                            await session.commit()
                except Exception:
                    pass

            # 4b. Auto-select trading style per stock (when style == auto)
            style_decision: StyleDecision | None = None
            if tf_config and tf_config.style == "auto":
                # Quick daily technical analysis to get ATR for style selection
                quick_tech = tech_analyzer.analyze(candles)

                style_decision = select_style(
                    regime=regime,
                    atr=quick_tech.atr,
                    current_price=current_price,
                    days_to_earnings=earnings.days_to_earnings if earnings else None,
                    adx=None,  # ADX available after full analysis
                )

                # Override tf_config with auto-selected style
                tf_config = style_decision.config

                # Create style-specific analyzers
                def _make_params(tier_cfg):
                    return TechnicalParams(
                        rsi_window=tier_cfg.rsi_window,
                        macd_fast=tier_cfg.macd_fast,
                        macd_slow=tier_cfg.macd_slow,
                        macd_signal=tier_cfg.macd_signal,
                        bb_window=tier_cfg.bb_window,
                        sma_short=tier_cfg.sma_short,
                        sma_mid=tier_cfg.sma_mid,
                        sma_long=tier_cfg.sma_long,
                        atr_window=tier_cfg.atr_window,
                        mfi_window=tier_cfg.mfi_window,
                    )

                anchor_analyzer = TechnicalAnalyzer(_make_params(tf_config.anchor))
                exec_analyzer = TechnicalAnalyzer(_make_params(tf_config.execution))

                style_name = style_decision.style.value
                logger.debug(
                    "%s: auto-style -> %s (%s)",
                    symbol,
                    style_decision.style.value,
                    style_decision.reason,
                )

            # 5. Technical analysis (multi-timeframe or single-timeframe fallback)
            if tf_config and anchor_analyzer and exec_analyzer:
                # Fetch candles for anchor and execution tiers
                context_candles = candles  # already fetched above (context/daily tier)
                await self._rate_limited_yahoo()
                anchor_candles = await b.yahoo.fetch_history(
                    symbol,
                    period=tf_config.anchor.period,
                    interval=tf_config.anchor.interval,
                )
                await self._rate_limited_yahoo()
                exec_candles = await b.yahoo.fetch_history(
                    symbol,
                    period=tf_config.execution.period,
                    interval=tf_config.execution.interval,
                )

                # Filter invalid candles for each tier
                anchor_candles = [c for c in anchor_candles if c.close > 0]
                exec_candles = [
                    c for c in exec_candles if c.close > 0 and c.volume >= 0
                ]

                # Run multi-timeframe analysis
                mtf_result = analyze_tiers(
                    anchor_candles=anchor_candles,
                    context_candles=context_candles,
                    execution_candles=exec_candles,
                    anchor_analyzer=anchor_analyzer,
                    context_analyzer=tech_analyzer,
                    execution_analyzer=exec_analyzer,
                    anchor_interval=tf_config.anchor.interval,
                    context_interval=tf_config.context.interval,
                    execution_interval=tf_config.execution.interval,
                )

                # Track multi-timeframe results for event publishing
                anchor_trend_name = mtf_result.anchor_trend
                gate_passed = mtf_result.gate_passed

                # Gate rule: anchor trend vetoes counter-trend signals
                if not mtf_result.gate_passed:
                    logger.info(
                        "%s: anchor gate vetoed (trend=%s, context_score=%.2f)",
                        symbol,
                        mtf_result.anchor_trend,
                        mtf_result.context.technical.score,
                    )
                    # Publish skipped event before returning
                    if b.event_bus:
                        await b.event_bus.publish(
                            AnalysisCycleEvent(
                                symbol=symbol,
                                style=style_name,
                                signal="SKIPPED",
                                reason=f"anchor gate vetoed (trend={mtf_result.anchor_trend})",
                                anchor_trend=anchor_trend_name,
                                gate_passed=False,
                            )
                        )
                    return None

                # Use context tier for main technical analysis
                technical = mtf_result.context.technical

                # Use execution tier ATR for SL/TP if available
                if mtf_result.effective_atr and mtf_result.effective_atr > 0:
                    from dataclasses import replace

                    technical = replace(technical, atr=mtf_result.effective_atr)

                # Use most recent price from execution tier
                if exec_candles:
                    current_price = exec_candles[-1].close

                logger.debug(
                    "%s: MTF anchor=%s confluence=%.2f gate=%s",
                    symbol,
                    mtf_result.anchor_trend,
                    mtf_result.confluence_score,
                    mtf_result.gate_passed,
                )
            else:
                # Single-timeframe fallback (backward compat)
                technical = tech_analyzer.analyze(candles)

            # 5b. Momentum / technical filters (T1-T6)
            if b.config.scanner.momentum_enabled:
                from mrmrktkt.screening.pre_scan import passes_momentum_filter

                mcfg = b.config.scanner
                mom_result = passes_momentum_filter(
                    symbol,
                    candles,
                    technical,
                    require_above_sma20=mcfg.require_above_sma20,
                    require_above_sma50=mcfg.require_above_sma50,
                    min_rsi=mcfg.min_rsi,
                    require_week_positive=mcfg.require_week_positive,
                    require_month_positive=mcfg.require_month_positive,
                    min_weekly_volatility=mcfg.min_weekly_volatility,
                )
                if not mom_result.passed:
                    logger.debug(
                        "%s: momentum filter rejected — %s",
                        symbol, mom_result.reason,
                    )
                    return None

            # 5c. Gap up detection (S1)
            _gap_pct = None
            if b.config.scanner.gap_scanner_enabled:
                from mrmrktkt.screening.pre_scan import detect_gap_up

                _gap_pct = detect_gap_up(
                    symbol, candles, min_gap_pct=b.config.scanner.min_gap_pct
                )
                if _gap_pct is not None:
                    logger.info(
                        "%s: GAP UP %.2f%% detected", symbol, _gap_pct
                    )

            # 5d. Compute period returns for score amplifiers
            _week_return = None
            _month_return = None
            if len(candles) >= 6:
                _week_return = (candles[-1].close - candles[-6].close) / candles[-6].close * 100
            if len(candles) >= 22:
                _month_return = (candles[-1].close - candles[-22].close) / candles[-22].close * 100

            # 6. Fundamental analysis (sector-aware scoring)
            fundamental = b.fund_analyzer.analyze(
                fundamentals,
                earnings,
                sector=getattr(fundamentals, "sector", None) or None,
            )

            # 7. Sentiment analysis (capped at 30s)
            try:
                if all_events:
                    sentiment = await asyncio.wait_for(
                        b.sent_analyzer.analyze(all_events),
                        timeout=60.0,
                    )
                else:
                    sentiment = None
                if not isinstance(sentiment, SentimentScore):
                    sentiment = None
            except asyncio.TimeoutError:
                logger.debug(
                    "%s: sentiment analysis timed out, continuing without", symbol
                )
                sentiment = None
            except Exception:
                sentiment = None

            # 8. Build feature vector then run ML prediction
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
                            .order_by(AnalysisSnapshot.timestamp.desc())
                            .limit(1)
                        )
                        _prev_val = _prev.scalar()
                        if _prev_val is not None:
                            _sent_velocity = _current_news - float(_prev_val)
                        else:
                            _sent_velocity = 0.0
                except Exception:
                    logger.debug("%s: failed to query previous sentiment", symbol)

            # Cross-asset correlations (VIX and BTC)
            _symbol_closes = [c.close for c in candles[-20:]]
            _corr_vix = compute_correlation(_symbol_closes, self._vix_closes)
            _corr_btc = compute_correlation(_symbol_closes, self._btc_closes)

            # 7b. Options / IV analysis (greeks + IV) — run BEFORE feature vector
            _iv_rank = None
            _iv_percentile = None
            _greeks_analysis = None
            if (
                b.config.options.enabled
                and getattr(b, "options_data", None)
                and getattr(b, "greeks_analyzer", None)
            ):
                try:
                    chain = await b.options_data.get_option_chain(symbol)
                    if chain is not None:
                        iv_history = await b.db.get_iv_history(symbol) if b.db else []
                        _greeks_analysis = b.greeks_analyzer.analyze(
                            chain, iv_history, current_price
                        )
                        _iv_rank = _greeks_analysis.iv_rank
                        _iv_percentile = _greeks_analysis.iv_percentile

                        # Store daily ATM IV snapshot for history accumulation
                        atm_iv = _greeks_analysis.current_iv
                        if atm_iv is not None and b.db is not None:
                            await b.db.store_iv_snapshot(
                                symbol,
                                datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                                atm_iv,
                            )
                except Exception as _iv_exc:
                    logger.warning("%s: options/IV analysis failed: %s", symbol, _iv_exc, exc_info=True)

            features = build_feature_vector(
                technical=technical,
                fundamentals=fundamentals,
                earnings=earnings,
                sentiment=sentiment,
                regime=regime,
                current_price=current_price,
                trade_stats=trade_stats,
                sentiment_velocity=_sent_velocity,
                corr_vix=_corr_vix,
                corr_btc=_corr_btc,
                iv_rank=_iv_rank,
                iv_percentile=_iv_percentile,
            )
            # Query distinct calendar days of snapshots for this symbol so ML
            # cold-start logic reflects actual elapsed days, not bar count.
            _days_of_data = 0
            if b.db is not None:
                try:
                    from sqlalchemy import select as _sa_select2, func as _sa_func2, or_ as _sa_or2
                    async with b.db.session() as _ml_day_session:
                        _day_result = await _ml_day_session.execute(
                            _sa_select2(
                                _sa_func2.count(
                                    _sa_func2.distinct(
                                        _sa_func2.date(AnalysisSnapshot.timestamp)
                                    )
                                )
                            )
                            .where(AnalysisSnapshot.symbol == symbol)
                            .where(_sa_or2(
                                AnalysisSnapshot.sector.is_(None),
                                AnalysisSnapshot.sector != "crypto",
                            ))
                        )
                        _days_of_data = _day_result.scalar() or 0
                except Exception:
                    logger.debug(
                        "%s: failed to query distinct snapshot days for ML cold start",
                        symbol,
                    )
            ml_score = b.ml_models.predict(
                symbol, days_of_data=_days_of_data, features=features
            )

            # 9. Combined scoring (with adaptive stock type weights)
            stock_type = classify_stock(
                symbol=symbol,
                sector=fundamentals.sector,
                sub_industry=fundamentals.sub_industry,
                market_cap=fundamentals.market_cap,
            )
            result = b.scorer.score(
                symbol=symbol,
                technical=technical,
                fundamental=fundamental,
                sentiment=sentiment,
                ml=ml_score,
                regime=regime,
                stock_type=stock_type,
                week_return=_week_return,
                month_return=_month_return,
                gap_pct=_gap_pct,
            )

            logger.info(
                "%s: scores tech=%.3f fund=%.3f sent=%.3f ml=%.3f -> final=%.3f",
                symbol,
                technical.score if technical else 0,
                fundamental.score if fundamental else 0,
                sentiment.score if sentiment else 0,
                ml_score.score if ml_score else 0,
                result.final_score,
            )

            # 10. Strategy evaluation
            if current_price <= 0:
                logger.debug(
                    "%s: invalid price (%.2f), skipping", symbol, current_price
                )
                return None
            self._last_prices[symbol] = current_price
            has_position = _has_position_or_pending_buy(
                symbol, positions, pending_buy_orders or ()
            )

            ml_vol = ml_score.volatility_score if ml_score else None
            ml_confidence = ml_score.confidence if ml_score else 0.5
            days_to_earnings_val = earnings.days_to_earnings if earnings else None
            signal = b.strategy.evaluate(
                result=result,
                screening=screening,
                technical=technical,
                portfolio=portfolio,
                current_price=current_price,
                has_position=has_position,
                sector=fundamentals.sector,
                ml_volatility=ml_vol,
                iv_rank=_iv_rank,
                confidence=ml_confidence,
                days_to_earnings=days_to_earnings_val,
            )

            # Record signal to database (whether acted on or not)
            if b.db is not None:
                try:
                    signal_action = signal.action.value if signal else "hold"
                    signal_record = Signal(
                        symbol=symbol,
                        action=signal_action,
                        instrument_type=signal.instrument.value.upper() if signal else None,
                        score=result.final_score,
                        technical_score=technical.score,
                        fundamental_score=fundamental.score,
                        sentiment_score=sentiment.score if sentiment else None,
                        ml_score=ml_score.score,
                        strategy_name=style_name or "default",
                        acted_on=signal is not None,
                        skip_reason=None if signal else "below_threshold",
                    )
                    async with b.db.session() as session:
                        session.add(signal_record)
                        await session.commit()
                except Exception:
                    logger.debug("Signal recording failed for %s", symbol)

            if signal:
                # Attach style decision to signal for downstream consumers
                if style_decision:
                    signal.style = style_decision.reason
                style_tag = (
                    style_decision.style.value if style_decision else "fixed"
                )

                # Resolve OCC contract symbol for options signals
                from mrmrktkt.strategy.signals import Instrument as _Inst
                _STOCK_INSTRUMENTS = {_Inst.STOCK, _Inst.SPOT}
                if (
                    signal.instrument not in _STOCK_INSTRUMENTS
                    and getattr(b, "options_broker", None)
                    and getattr(b, "greeks_analyzer", None)
                ):
                    try:
                        dte_rec = b.greeks_analyzer.recommend_dte(
                            signal.strategy_name or "buy_directional"
                        )
                        contract_type = (
                            "call" if signal.instrument in (
                                _Inst.CALL, _Inst.COVERED_CALL, _Inst.SPREAD
                            ) else "put"
                        )
                        occ_symbol = await b.options_broker.find_contract(
                            underlying=symbol,
                            contract_type=contract_type,
                            target_dte=dte_rec.max_dte,
                            strike=current_price,
                        )
                        if occ_symbol:
                            signal.symbol = occ_symbol
                            logger.info(
                                "%s: resolved options contract → %s",
                                symbol, occ_symbol,
                            )
                        else:
                            logger.warning(
                                "%s: no suitable options contract found, dropping signal",
                                symbol,
                            )
                            signal = None
                    except Exception:
                        logger.debug(
                            "%s: contract resolution failed, dropping options signal",
                            symbol, exc_info=True,
                        )
                        signal = None

            if signal:
                logger.info(
                    "Signal: %s %s [%s] (score=%.2f, strength=%s)",
                    signal.action.value,
                    signal.symbol,
                    style_tag if style_decision else "fixed",
                    result.final_score,
                    signal.reason[:60],
                )

                # Feed quote to paper broker before order placement
                if isinstance(b.broker, PaperBroker):
                    b.broker.update_quote(
                        Quote(
                            symbol=symbol,
                            bid=current_price * 0.999,
                            ask=current_price * 1.001,
                            last=current_price,
                            volume=candles[-1].volume,
                        )
                    )

            # Store analysis snapshot for ML training data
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
                        regime_score=regime.score
                        if hasattr(regime, "score")
                        else 0.0,
                        regime_label=regime.label
                        if hasattr(regime, "label")
                        else "",
                        pe_ratio=fundamentals.pe_ratio,
                        revenue_growth=fundamentals.revenue_growth,
                        eps_surprise=earnings.last_eps_surprise if earnings else None,
                        debt_equity=fundamentals.debt_to_equity,
                        news_sentiment=sentiment.news_score if sentiment else None,
                        social_sentiment=sentiment.social_score
                        if sentiment
                        else None,
                        sector=fundamentals.sector,
                        sub_industry=fundamentals.sub_industry,
                        ml_prediction=ml_score.score,
                        final_score=result.final_score,
                        sentiment_velocity=_sent_velocity,
                        corr_vix_20d=_corr_vix,
                        corr_btc_20d=_corr_btc,
                        close_price=current_price,
                        iv_rank=_iv_rank,
                        iv_percentile=_iv_percentile,
                        days_to_earnings=days_to_earnings_val,
                    )
                    async with b.db.session() as session:
                        session.add(snapshot)
                        await session.commit()
                except Exception:
                    logger.debug(
                        "Snapshot storage failed for %s, continuing", symbol
                    )

            # Publish analysis cycle event for live dashboard feed
            if b.event_bus:
                await b.event_bus.publish(
                    AnalysisCycleEvent(
                        symbol=symbol,
                        style=style_name,
                        technical_score=technical.score if technical else 0,
                        fundamental_score=fundamental.score if fundamental else 0,
                        sentiment_score=sentiment.score if sentiment else 0,
                        ml_score=ml_score.score if ml_score else 0,
                        combined_score=result.final_score if result else 0,
                        signal=signal.action.value if signal else "HOLD",
                        reason=signal.reason[:80]
                        if signal and signal.reason
                        else "",
                        anchor_trend=anchor_trend_name,
                        gate_passed=gate_passed,
                    )
                )

            # Cache sentiment score for use in the Telegram record_signal call
            self._sentiment_cache[symbol] = sentiment.score if sentiment else 0.0

            return signal

        except Exception:
            logger.exception("Analysis cycle failed for %s", symbol)
            return None

    async def _warn_off_list_positions(self, now: datetime, positions: list | None = None) -> None:
        """Warn once per UTC day without turning list removal into a sell signal."""
        b = self._b
        if self._last_off_list_warning_date == now.date() or b.screener.allowlist is None:
            return
        if positions is None:
            # Weekend/holiday maintenance needs no additional broker request.
            if b.db is None:
                return
            try:
                from sqlalchemy import select

                from mrmrktkt.storage.models import Position

                async with b.db.session() as session:
                    symbols = (await session.execute(
                        select(Position.symbol).where(
                            Position.status == "open", ~Position.symbol.like("%/%"),
                        )
                    )).scalars().all()
            except Exception:
                logger.warning("Could not check held stocks against SPUS holdings", exc_info=True)
                return
        else:
            symbols = [position.symbol for position in positions]
        off_list = sorted({
            symbol for symbol in symbols
            if symbol.strip().upper().replace(".", "-") not in b.screener.allowlist
        })
        if off_list:
            logger.warning(
                "Held symbols not in certified Shariah list (SPUS holdings): %s; "
                "new BUYs blocked, existing positions retain normal exit management",
                ", ".join(off_list),
            )
        self._last_off_list_warning_date = now.date()

    async def _run_off_day_tasks(self, now: datetime) -> None:
        """Housekeeping tasks for weekends and holidays.

        Runs once per hour. Refreshes position quotes and checks SL/TP
        brackets so that stops are not missed over the weekend.
        Focus on maintenance, preparation, and ML.
        """
        b = self._b

        # ── Refresh quotes and check SL/TP for open positions ──
        # Without this, the weekend early-exit skips the pending-order check
        # at the end of the normal cycle body, so brackets can blow past their
        # levels undetected.
        if isinstance(b.broker, PaperBroker):
            try:
                positions = await b.broker.get_positions()
                if positions:
                    for p in positions:
                        try:
                            await self._rate_limited_yahoo()
                            history = await b.yahoo.fetch_history(
                                p.symbol, period="5d"
                            )
                            if history:
                                latest = history[-1]
                                b.broker.update_quote(
                                    Quote(
                                        symbol=p.symbol,
                                        bid=latest.close * 0.999,
                                        ask=latest.close * 1.001,
                                        last=latest.close,
                                        volume=latest.volume,
                                    )
                                )
                        except Exception:
                            logger.debug(
                                "Off-day: failed to refresh quote for %s",
                                p.symbol,
                            )

                    filled = b.broker.check_pending_orders_with_symbols()
                    for symbol, f in filled:
                        logger.info(
                            "Off-day SL/TP filled: %s %s @ %.2f",
                            symbol,
                            f.order_id,
                            f.filled_price,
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
            except Exception:
                logger.debug("Off-day position/SL-TP check failed")

        # ── Check Alpaca bracket fills during off-hours too ──
        if hasattr(b.broker, 'check_bracket_fills'):
            try:
                bracket_fills = await b.broker.check_bracket_fills()
                for symbol, f in bracket_fills:
                    if f.order_id in self._processed_bracket_fills:
                        continue
                    self._processed_bracket_fills.add(f.order_id)
                    exit_type = f.message
                    logger.info(
                        "Off-day Alpaca bracket %s: %s qty=%.2f @ $%.2f",
                        exit_type, symbol,
                        f.filled_quantity, f.filled_price,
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
                    self._highest_prices.pop(symbol, None)
                    self._trailing_atrs.pop(symbol, None)
            except Exception:
                logger.debug("Off-day Alpaca bracket fill check failed", exc_info=True)

        # Health check (hourly on off-days)
        try:
            health_results = await b.health.run_checks()
            _health_map = {c.name: c.is_healthy for c in health_results}
            self._queue_nested_state("health", {
                "disk": _health_map.get("disk_space", False),
                "memory": _health_map.get("memory", False),
                "internet": _health_map.get("internet", False),
                "database": _health_map.get("database", False),
                "broker": _health_map.get("broker", False),
            })
        except Exception:
            logger.debug("Off-day health check failed")

        # ML retraining (once per day, even on weekends — uses stored snapshots)
        if self._last_retrain_date != now.date():
            logger.info("Weekend ML retraining from stored snapshots")
            try:
                await retrain_models(b.ml_models, b.db, b.model_dir, asset_class="stock")
                self._queue_state(ml_status="trained")
                self._queue_nested_state("ml", {
                    "status": "trained",
                    "last_retrain": datetime.now(
                        timezone.utc
                    ).strftime("%Y-%m-%d %H:%M"),
                })
            except Exception:
                logger.warning("Weekend ML retraining failed")
            self._last_retrain_date = now.date()

        # Archive old candle data (compress 1-min to 5-min for old data)
        try:
            from mrmrktkt.storage.archive import run_archival

            archived = await run_archival(b.db)
            if archived and archived > 0:
                logger.info("Archived %d old candle records", archived)
        except Exception:
            logger.debug("Candle archiving skipped")

        # Update system state atomically
        _off_day_phase = "weekend" if now.weekday() >= 5 else "holiday"
        self._queue_state(market_phase=_off_day_phase)
        self._queue_nested_state("market", {"phase": _off_day_phase})
        self._flush_state()

        logger.info(
            "Off-day tasks complete. Next check in %d minutes.",
            _WEEKEND_INTERVAL // 60,
        )

    async def _check_overnight_gaps(self, positions=None) -> None:
        """Check held positions for overnight price gaps.

        Runs at the start of pre-market. Alerts if any position gapped
        through its stop loss overnight.
        """
        b = self._b
        if positions is None:
            try:
                positions = await b.broker.get_positions()
            except Exception:
                logger.debug("Gap check: failed to get positions")
                return
        if not positions:
            return

        for pos in positions:
            try:
                # Fetch recent daily history for gap comparison
                await self._rate_limited_yahoo()
                candles = await b.yahoo.fetch_history(
                    pos.symbol, period="5d", interval="1d"
                )
                if not candles or len(candles) < 2:
                    continue

                current = candles[-1].close
                prev_close = candles[-2].close
                gap_pct = (
                    (current - prev_close) / prev_close * 100
                    if prev_close > 0
                    else 0
                )

                if abs(gap_pct) > 2.0:  # Gap > 2% is significant
                    direction = "UP" if gap_pct > 0 else "DOWN"
                    logger.warning(
                        "Overnight gap: %s gapped %s %.1f%% "
                        "(prev close $%.2f -> current $%.2f)",
                        pos.symbol,
                        direction,
                        abs(gap_pct),
                        prev_close,
                        current,
                    )

                    # Alert via Telegram if significant adverse gap
                    if b.telegram and gap_pct < -3.0:
                        try:
                            from mrmrktkt.dashboard.telegram import AlertType

                            await b.telegram.send_alert(
                                AlertType.SYSTEM_STATUS,
                                message=(
                                    f"Overnight Gap Alert\n"
                                    f"{pos.symbol} gapped DOWN "
                                    f"{abs(gap_pct):.1f}%\n"
                                    f"Previous: ${prev_close:.2f} -> "
                                    f"Current: ${current:.2f}\n"
                                    f"Position: {int(pos.quantity)} shares "
                                    f"@ ${pos.avg_cost:.2f}"
                                ),
                            )
                        except Exception:
                            logger.debug(
                                "Gap alert Telegram send failed for %s",
                                pos.symbol,
                            )
            except Exception:
                continue

    async def _get_open_buy_orders(self, broker, positions) -> list[tuple[str, float]]:
        """Fetch pending exposure using prices already available locally."""
        if not hasattr(broker, "get_open_buy_orders"):
            return []
        prices = dict(self._last_prices)
        prices.update({
            p.symbol: p.market_value / p.quantity
            for p in positions if p.quantity > 0 and p.market_value > 0
        })
        return await broker.get_open_buy_orders(prices)

    async def _build_portfolio_state(
        self, broker, positions, pending_buy_orders=None
    ) -> PortfolioState:
        """Build PortfolioState from broker account and positions."""
        from datetime import date as _date
        account = await broker.get_account()
        pending_buy_orders = pending_buy_orders or []
        deployed = sum(p.market_value for p in positions) + sum(
            notional for _, notional in pending_buy_orders
        )
        held_symbols = {p.symbol for p in positions}
        pending_symbols = {symbol for symbol, _ in pending_buy_orders}
        options_capital = sum(
            p.market_value
            for p in positions
            if hasattr(p, "instrument") and p.instrument != "stock"
        )
        sector_exposures: dict[str, float] = {}
        for p in positions:
            sector = self._sector_cache.get(p.symbol, "Unknown")
            if account.net_liquidation > 0:
                pct = p.market_value / account.net_liquidation * 100
                sector_exposures[sector] = sector_exposures.get(sector, 0.0) + pct

        total_equity = account.net_liquidation

        # Track all-time peak equity for max-drawdown check (check 6)
        if total_equity > self._peak_equity:
            self._peak_equity = total_equity

        # Weekly equity tracking for weekly-loss check (check 7)
        today = _date.today()
        if self._weekly_start_date is None or (today - self._weekly_start_date).days >= 7:
            self._weekly_start_equity = total_equity
            self._weekly_start_date = today

        weekly_pnl_pct = 0.0
        if self._weekly_start_equity > 0:
            weekly_pnl_pct = (
                (total_equity - self._weekly_start_equity)
                / self._weekly_start_equity
                * 100
            )

        return PortfolioState(
            open_positions=len(held_symbols | pending_symbols),
            total_capital=total_equity,
            deployed_capital=deployed,
            options_capital=options_capital,
            sector_exposures=sector_exposures,
            daily_pnl_pct=(
                (total_equity - account.last_equity) / account.last_equity * 100
            )
            if getattr(account, "last_equity", None) is not None and account.last_equity > 0
            else 0.0,
            peak_equity=self._peak_equity,
            weekly_pnl_pct=weekly_pnl_pct,
        )

    async def _record_daily_performance(self, date_str: str) -> None:
        """Record end-of-day performance snapshot to DailyPerformance table."""
        from mrmrktkt.storage.models import DailyPerformance, Trade
        from sqlalchemy import select, func

        b = self._b

        try:
            account = await b.broker.get_account()

            async with b.db.session() as session:
                # Check if already recorded today
                existing = await session.execute(
                    select(DailyPerformance).where(
                        DailyPerformance.date == date_str
                    )
                )
                if existing.scalar_one_or_none() is not None:
                    return  # Already recorded

                # Query today's closed trades (exclude crypto — those use "/")
                day_start = datetime.strptime(date_str, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc
                )
                day_end = day_start + timedelta(days=1)
                today_trades = await session.execute(
                    select(Trade).where(
                        Trade.status == "closed",
                        Trade.exit_time >= day_start,
                        Trade.exit_time < day_end,
                        ~Trade.symbol.like("%/%"),
                    )
                )
                trades = today_trades.scalars().all()

                trade_count = len(trades)
                pnl_list = [t.pnl_dollars or 0.0 for t in trades]
                wins = [p for p in pnl_list if p > 0]
                losses = [p for p in pnl_list if p <= 0]
                fees = sum(t.fees or 0.0 for t in trades)

                perf = DailyPerformance(
                    date=date_str,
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
                    "Daily performance recorded for %s: P&L=$%.2f, %d trades",
                    date_str,
                    sum(pnl_list),
                    trade_count,
                )
        except Exception:
            logger.debug("Failed to record daily performance for %s", date_str)
