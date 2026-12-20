"""System bootstrap: initializes all components for the trading system.

Extracts ALL initialization logic from the original main() into a
SystemBootstrap class. Every component is accessible as an attribute
after initialize() completes.
"""
import asyncio
import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import uvicorn

from mrmrktkt.analysis.fundamental import FundamentalAnalyzer
from mrmrktkt.analysis.ml_models import MLModels
from mrmrktkt.analysis.ml_training import retrain_models, try_load_or_train
from mrmrktkt.analysis.regime import RegimeDetector
from mrmrktkt.analysis.scorer import CombinedScorer
from mrmrktkt.analysis.sentiment import SentimentAnalyzer
from mrmrktkt.analysis.technical import TechnicalAnalyzer, TechnicalParams
from mrmrktkt.core.config import AppConfig, TimeframeConfig, load_config
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.core.health import HealthMonitor
from mrmrktkt.dashboard.app import create_app
from mrmrktkt.dashboard.controls import TradingControl
from mrmrktkt.dashboard.messages import Message
from mrmrktkt.data.halal_list import fetch_halal_list
from mrmrktkt.data.news import GoogleNewsSource
from mrmrktkt.data.social import StockTwitsSource
from mrmrktkt.data.universes import split_halal_universe
from mrmrktkt.data.yahoo import YahooFinanceSource
from mrmrktkt.execution.base import BrokerUnavailableError
from mrmrktkt.execution.manager import OrderManager
from mrmrktkt.execution.paper import PaperBroker
from mrmrktkt.screening.halal import HalalScreener
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.write_buffer import WriteBuffer
from mrmrktkt.strategy.engine import StrategyEngine
from mrmrktkt.strategy.watchlist import WatchlistManager, WatchlistTier

logger = logging.getLogger("mrmrktkt")


def _task_done_callback(task: asyncio.Task) -> None:
    """Log exceptions from background tasks that die silently."""
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return  # Normal cancellation
    if exc is not None:
        logger.error("Background task %s died: %s", task.get_name(), exc, exc_info=exc)


class SystemBootstrap:
    """Initializes all system components and provides them as attributes.

    Usage::

        bootstrap = SystemBootstrap(data_dir)
        await bootstrap.initialize()
        # Access components: bootstrap.config, bootstrap.db, bootstrap.broker, ...
        await bootstrap.shutdown()
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir

        # Infrastructure
        self.config: AppConfig | None = None
        self.tf_config: TimeframeConfig | None = None
        self.event_bus: EventBus | None = None
        self.db: Database | None = None
        self.write_buffer: WriteBuffer | None = None

        # Data sources
        self.yahoo: YahooFinanceSource | None = None
        self.news: GoogleNewsSource | None = None
        self.social: StockTwitsSource | None = None

        # Analysis pipeline
        self.screener: HalalScreener | None = None
        self.anchor_analyzer: TechnicalAnalyzer | None = None
        self.context_analyzer: TechnicalAnalyzer | None = None
        self.exec_analyzer: TechnicalAnalyzer | None = None
        self.tech_analyzer: TechnicalAnalyzer | None = None  # alias for context_analyzer
        self.fund_analyzer: FundamentalAnalyzer | None = None
        self.sent_analyzer: SentimentAnalyzer | None = None
        self.ml_models: MLModels | None = None
        self.regime_detector: RegimeDetector | None = None
        self.scorer: CombinedScorer | None = None

        # Strategy
        self.strategy: StrategyEngine | None = None
        self.watchlist: WatchlistManager | None = None

        # Execution
        self.broker = None
        self.order_manager: OrderManager | None = None
        self.trade_persistence = None
        self.sleeve_ledger = None
        self.hold_sleeve = None
        self.hunt_sleeve = None
        self.crypto_swing_sleeve = None
        self.crypto_swing_market = None
        self.hunt_reporting = None
        self.sleeve_monitor = None

        # Dashboard / Notifications
        self.app = None  # FastAPI app
        self.server = None  # uvicorn.Server
        self.dashboard_task = None
        self.telegram = None
        self.slack = None
        self.slack_commands = None
        self.notifications = None
        self.trading_control = TradingControl()
        self.health: HealthMonitor | None = None

        # Crypto components (initialized only if crypto.enabled)
        self.crypto_data = None       # CcxtDataSource
        self.crypto_macro = None      # CryptoMacroData
        self.crypto_broker = None     # CcxtBroker or PaperBroker
        self.crypto_regime_detector = None  # CryptoRegimeDetector
        self.crypto_watchlist = None  # WatchlistManager
        self.crypto_strategy = None   # StrategyEngine
        self.crypto_order_manager = None  # OrderManager

        # Shared system state dict (updated by trading loop, read by dashboard)
        self.system_state: dict = {}

        # Model directories
        self.model_dir: Path | None = None
        self.crypto_model_dir: Path | None = None

        # Crypto ML models (separate instance from stock ML models)
        self.crypto_ml_models: MLModels | None = None

        # Legacy extended-universe attribute; stock scans now use SPUS only.
        self.extended_universe: list[str] = []
        self.halal_list_refreshed_date = None
        self._halal_ranked_symbols: list[str] | None = None

    async def initialize(self) -> None:
        """Initialize all system components in dependency order."""
        self.data_dir.mkdir(parents=True, exist_ok=True)

        # First-run setup wizard
        await self._check_first_run()

        # Config
        config_path = self.data_dir / "config.yaml"
        self.config = load_config(config_path)
        # Only an explicit opt-out may start the retired engine.
        if not self.config.v2.enabled and (
            "v2" not in self.config.model_fields_set
            or "enabled" not in self.config.v2.model_fields_set
        ):
            raise SystemExit(
                "Tharwa needs a config file that sets v2.enabled. "
                f"Copy config.example.yaml to {config_path}, or rename the data folder "
                f"({self.data_dir}) and run 'python -m mrmrktkt' again to repeat setup."
            )

        # Reject unsafe account settings before opening any broker or data source.
        await self._check_live_gate()
        if self.config.v2.enabled and self.config.v2.crypto_swing.enabled:
            from mrmrktkt.crypto_swing.sleeve import validate_mode

            validate_mode(self.config.v2.crypto_swing.mode)
        logger.info("Mode: %s", self.config.execution.mode)

        self.tf_config = self.config.timeframe
        logger.info("Trading style: %s", self.tf_config.style.value)

        self.event_bus = EventBus()

        # Database
        self.db = Database(self.data_dir / "mrmrktkt.db")
        await self.db.initialize()
        await self._clean_stale_records()

        # Write buffer
        self.write_buffer = WriteBuffer(self.db)

        # Data sources
        self._init_data_sources()

        # Yahoo is critical — must succeed or we can't trade
        await self.yahoo.connect()

        # News and social are optional — log failures but continue
        _optional_results = await asyncio.gather(
            self.news.connect(),
            self.social.connect(),
            return_exceptions=True,
        )
        _optional_names = ["news (GoogleNews)", "social (StockTwits)"]
        for _i, _result in enumerate(_optional_results):
            if isinstance(_result, Exception):
                logger.warning(
                    "Non-critical data source '%s' failed to connect: %s",
                    _optional_names[_i],
                    _result,
                )

        # Analysis pipeline
        self._init_analysis()

        # ML models
        self.model_dir = self.data_dir / "models"
        self.crypto_model_dir = self.data_dir / "models_crypto"
        await self._init_ml()

        # Screening
        self.screener = HalalScreener(allowlist=set())

        # Strategy + watchlist
        self._init_strategy()

        # Broker
        await self._init_broker()

        # Options broker + data source (separate Alpaca account)
        await self._init_options()

        # Order management + persistence
        self._init_order_management()

        if not self.config.v2.enabled:
            # V2 owns reconciliation and never installs stop/target brackets.
            await self._reconcile_positions()
            await self._ensure_bracket_protection()

        # Crypto (optional) — must init before dashboard so broker is available
        if self.config.crypto.enabled and not self.config.v2.enabled:
            await self._init_crypto()

        # Dashboard (create app and routes, but don't start serving yet)
        self._init_system_state()
        self._init_dashboard()

        # Notifications
        await self._init_telegram()
        await self._init_slack()

        if self.config.v2.enabled:
            await self._init_v2()

        self.trading_control.db = self.db
        await self.trading_control.start()

        # Health monitor
        notification_health = {}
        if self.notifications is not None:
            notification_health = {
                "results_callback": self.notifications.record_health,
                "clock": self.notifications.now,
                "min_interval": 300,
            }
        self.health = HealthMonitor(
            self.event_bus, db=self.db, broker=self.broker, **notification_health,
        )
        if self.notifications is not None:
            await self.notifications.start()

        if self.telegram is not None:
            try:
                await self.telegram.start_polling()
                logger.info("Telegram notifications + commands enabled")
            except Exception:
                logger.exception("Telegram polling failed, continuing without it")

        self._init_slack_commands()

        # NOW start the dashboard server — all components are ready
        self._start_dashboard_serving()

    async def shutdown(self) -> None:
        """Graceful shutdown of all components."""
        # Persist before polling, HTTP, engine cleanup, or dashboard waits.
        await self.mark_stopping()
        if self.notifications is not None:
            try:
                async with asyncio.timeout(5):
                    await asyncio.gather(*(component.flush_notifications() for component in (
                        self.hold_sleeve, self.hunt_sleeve, self.crypto_swing_sleeve, self.sleeve_monitor,
                    ) if component is not None and hasattr(component, "flush_notifications")))
                    await self.notifications.flush(deliveries=False)
            except Exception:
                logger.exception("Could not finish optional notifications before shutdown")
            await self.notifications.stop()
        logger.info("Shutting down...")
        if self.telegram:
            await self.telegram.stop_polling()
        if self.slack_commands is not None:
            try:
                await self.slack_commands.stop()
            except Exception:  # noqa: BLE001 - still close the mirror and broker
                logger.warning("Slack commands shutdown failed")
        if self.slack:
            try:
                await self.slack.aclose()
            except Exception:  # noqa: BLE001 - finish shutdown even if the mirror fails
                logger.warning("Slack shutdown failed")
        if self.server:
            self.server.should_exit = True
        # Await dashboard task with timeout BEFORE closing DB/broker
        # so in-flight requests can complete without hitting a closed DB
        if hasattr(self, 'dashboard_task') and self.dashboard_task:
            try:
                await asyncio.wait_for(self.dashboard_task, timeout=5.0)
            except TimeoutError:
                self.dashboard_task.cancel()
                logger.warning("Dashboard shutdown timed out, force cancelled")
            except Exception:
                logger.debug("Dashboard task already stopped", exc_info=True)
        await self.trading_control.stop()
        if self.crypto_swing_sleeve and self.crypto_swing_sleeve.broker:
            await self.crypto_swing_sleeve.broker.close()
        if self.write_buffer:
            await self.write_buffer.stop()
        if self.crypto_broker:
            await self.crypto_broker.disconnect()
        if self.crypto_data:
            await self.crypto_data.disconnect()
        if self.crypto_swing_market:
            await self.crypto_swing_market.close()
        if self.broker:
            await self.broker.disconnect()
        if self.db:
            await self.db.close()
        logger.info("Shutdown complete.")

    async def mark_stopping(self) -> None:
        """Save the orderly-stop marker immediately when a signal arrives."""
        if self.notifications is not None:
            try:
                await self.notifications.mark_stopping()
            except Exception:
                logger.exception("Could not save orderly-stop marker")

    # ── Private initialization helpers ────────────────────────────────

    async def _check_first_run(self) -> None:
        """Run first-run setup wizard if needed."""
        from keyring.errors import KeyringError

        from mrmrktkt.core.setup import SetupWizard, is_first_run

        if is_first_run(self.data_dir):
            try:
                if (
                    (self.data_dir / "config.yaml").is_file()
                    and os.environ.get("MRMRKTKT_ALPACA_API_KEY", "").strip()
                    and os.environ.get("MRMRKTKT_ALPACA_API_SECRET", "").strip()
                ):
                    logger.info("Using prepared config.yaml and Alpaca credentials from the environment")
                    return

                if sys.stdin is not None and sys.stdin.isatty():
                    wizard = SetupWizard(self.data_dir)
                    await wizard.run_interactive()
                else:
                    logger.warning(
                        "First run detected but no terminal. "
                        "Run 'python -m mrmrktkt' interactively first."
                    )
            except (RuntimeError, OSError, EOFError, KeyringError):
                raise SystemExit(
                    "Setup did not finish. Run 'python -m mrmrktkt' again in a terminal. "
                    f"Alternatively, copy config.example.yaml to {self.data_dir / 'config.yaml'} "
                    "and set the MRMRKTKT_ALPACA_API_KEY and MRMRKTKT_ALPACA_API_SECRET "
                    "environment variables."
                ) from None

    async def _clean_stale_records(self) -> None:
        """Clean up stale/invalid records from previous runs."""
        try:
            async with self.db.session() as session:
                from sqlalchemy import delete, or_

                from mrmrktkt.storage.models import Position, Trade

                await session.execute(
                    delete(Trade).where(
                        or_(Trade.entry_price.is_(None), Trade.entry_price == 0)
                    )
                )
                await session.execute(
                    delete(Position).where(
                        or_(Position.entry_price.is_(None), Position.entry_price == 0)
                    )
                )
                await session.commit()
                logger.info("Cleaned up stale trade/position records")
        except Exception:
            logger.debug("Stale record cleanup skipped (non-critical)", exc_info=True)

    def _init_data_sources(self) -> None:
        """Initialize market data and news sources."""
        self.yahoo = YahooFinanceSource()
        self.news = GoogleNewsSource()
        self.social = StockTwitsSource()

    def _init_analysis(self) -> None:
        """Initialize analysis pipeline components."""
        # Create tier-specific technical analyzers
        def _tier_params(tier_cfg) -> TechnicalParams:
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

        self.anchor_analyzer = TechnicalAnalyzer(_tier_params(self.tf_config.anchor))
        self.context_analyzer = TechnicalAnalyzer(_tier_params(self.tf_config.context))
        self.exec_analyzer = TechnicalAnalyzer(_tier_params(self.tf_config.execution))
        self.tech_analyzer = self.context_analyzer  # backward compat alias

        self.fund_analyzer = FundamentalAnalyzer()
        self.sent_analyzer = SentimentAnalyzer(
            use_finbert=False,
            use_ollama=True,
            ollama_model=self.config.ollama.primary_model,
            ollama_reasoning_model=self.config.ollama.reasoning_model,
            ollama_fallback_models=self.config.ollama.fallback_models,
        )

        self.regime_detector = RegimeDetector()
        self.scorer = CombinedScorer(self.config.analysis.weights)

    async def _init_ml(self) -> None:
        """Initialize and load/train ML models."""
        # Warm up Ollama model (pre-load into GPU memory)
        if not self.config.v2.enabled and self.sent_analyzer.ollama_analyzer is not None:
            await self.sent_analyzer.ollama_analyzer.warm_up()

        self.ml_models = MLModels()

        if not self.config.v2.enabled:
            await try_load_or_train(self.ml_models, self.db, self.model_dir, asset_class="stock")

        # Force retrain if models are still untrained
        if not self.config.v2.enabled and not self.ml_models._direction_model.is_trained:
            logger.info("ML models not trained after startup load, forcing retrain attempt...")
            retrain_ok = await retrain_models(self.ml_models, self.db, self.model_dir, asset_class="stock")
            if retrain_ok:
                logger.info("Forced startup ML retrain succeeded")
            else:
                logger.info(
                    "Forced startup ML retrain: insufficient data, continuing in cold-start mode"
                )

        # Crypto ML models (separate from stock)
        if self.config.crypto.enabled and not self.config.v2.enabled:
            self.crypto_ml_models = MLModels()
            self.crypto_model_dir = self.data_dir / "models_crypto"
            await try_load_or_train(self.crypto_ml_models, self.db, self.crypto_model_dir, asset_class="crypto")
            if not self.crypto_ml_models._direction_model.is_trained:
                logger.info("Crypto ML models not trained after startup load, forcing retrain attempt...")
                retrain_ok = await retrain_models(self.crypto_ml_models, self.db, self.crypto_model_dir, asset_class="crypto")
                if retrain_ok:
                    logger.info("Forced startup crypto ML retrain succeeded")
                else:
                    logger.info("Crypto ML models in cold start mode")

    def _init_strategy(self) -> None:
        """Initialize strategy engine and watchlist."""
        self.watchlist = WatchlistManager(max_tier1=50, max_tier2=200)
        self.strategy = StrategyEngine(
            self.config.risk,
            self.config.options,
            cooldown=timedelta(minutes=self.tf_config.risk.cooldown_minutes),
            atr_sl_multiplier=self.tf_config.risk.atr_sl_multiplier,
            reward_ratio=self.tf_config.risk.reward_ratio,
        )

        if not self.config.v2.enabled:
            self.refresh_halal_list()

    def refresh_halal_list(self) -> None:
        """Refresh certified membership and ranked scans from the same cached CSV."""
        holdings = fetch_halal_list(
            self.data_dir,
            self.config.universe.halal_list_url,
            max_age_days=self.config.universe.halal_list_max_age_days,
        )
        self.screener.set_allowlist({symbol for symbol, _ in holdings})
        tier1_symbols, tier2_symbols = split_halal_universe(holdings)
        ranked_symbols = tier1_symbols + tier2_symbols
        if ranked_symbols != self._halal_ranked_symbols:
            self.watchlist.set_ranked_universe(tier1_symbols, tier2_symbols)
            self._halal_ranked_symbols = ranked_symbols
            logger.info(
                "SPUS watchlist refreshed: %d Tier 1, %d Tier 2",
                len(tier1_symbols), len(tier2_symbols),
            )
        if self.news is not None:
            self.news.set_known_symbols(set(ranked_symbols))
        self.halal_list_refreshed_date = datetime.now(UTC).date()

    async def _check_live_gate(self) -> None:
        """Fail before broker I/O when account settings do not explicitly agree."""
        config = self.config
        if config.v2.hunt.learning_period and (
            not config.broker.alpaca_paper or config.execution.mode == "live"
        ):
            raise SystemExit(
                "Refusing to start: v2.hunt.learning_period is paper-money only; "
                "it requires broker.alpaca_paper: true and execution.mode: paper. "
                "Learning-period prompts cannot be used with real money."
            )
        if config.broker.alpaca_paper:
            if config.execution.mode != "paper":
                raise SystemExit(
                    "Refusing to start: a paper account requires execution.mode: paper; "
                    "execution.mode cannot change the broker account type."
                )
            return
        if config.execution.mode != "live" or not config.v2.live_confirmed:
            raise SystemExit(
                "Refusing to start: a live account requires execution.mode: live and "
                "v2.live_confirmed: true, set by the owner's explicit go-live decision."
            )
        if config.v2.flatten_legacy_on_launch:
            raise SystemExit(
                "Refusing to start: selling existing positions at launch is not allowed on a live account."
            )
        if config.v2.crypto_swing.enabled:
            raise SystemExit(
                "Refusing to start: Crypto does not support live trading; set "
                "v2.crypto_swing.enabled: false explicitly. Simulated or Alpaca paper "
                "strategies cannot share a live account's budget."
            )
        if config.broker.type != "alpaca":
            raise SystemExit("Refusing to start: a live account requires broker.type: alpaca.")
        if config.execution.mode == "live":
            env_confirm = os.environ.get("MRMRKTKT_LIVE_TRADING", "").lower()
            if env_confirm != "yes":
                logger.critical(
                    "LIVE TRADING requested but MRMRKTKT_LIVE_TRADING env var not set to 'yes'. "
                    "Set MRMRKTKT_LIVE_TRADING=yes to confirm live trading. Exiting."
                )
                raise SystemExit(
                    "Live trading requires MRMRKTKT_LIVE_TRADING=yes environment variable. "
                    "This is a safety measure to prevent accidental live trading."
                )
            # 10-second countdown with clear warning
            logger.warning("=" * 60)
            logger.warning("  LIVE TRADING MODE ACTIVATED")
            logger.warning("  Real money will be used for trades!")
            logger.warning("  Starting in 10 seconds... Press Ctrl+C to abort.")
            logger.warning("=" * 60)
            await asyncio.sleep(10)

    async def _init_broker(self) -> None:
        """Initialize the broker (paper or live)."""
        broker_type = getattr(self.config.broker, "type", "paper")

        if broker_type == "alpaca":
            try:
                from mrmrktkt.execution.alpaca import AlpacaBroker

                # Credentials: env vars first, keyring fallback
                api_key, api_secret = self._alpaca_credentials()

                if api_key and api_secret:
                    paper = self.config.broker.alpaca_paper
                    self.broker = AlpacaBroker(
                        api_key=api_key,
                        api_secret=api_secret,
                        paper=paper,
                        data_dir=self.data_dir,
                    )
                    logger.info("Using AlpacaBroker (paper=%s, mode=%s)", paper, self.config.execution.mode)
                else:
                    if self.config.v2.enabled or not self.config.broker.alpaca_paper:
                        raise BrokerUnavailableError("V2 requires Alpaca credentials")
                    logger.warning("Alpaca credentials not found, falling back to PaperBroker")
                    self.broker = PaperBroker(
                        initial_balance=100_000.0,
                        state_file=self.data_dir / "paper_broker_state.json",
                    )
            except ImportError:
                if self.config.v2.enabled or not self.config.broker.alpaca_paper:
                    raise
                logger.warning("alpaca-py not installed, falling back to PaperBroker")
                self.broker = PaperBroker(
                    initial_balance=100_000.0,
                    state_file=self.data_dir / "paper_broker_state.json",
                )
            except Exception:
                if self.config.v2.enabled or not self.config.broker.alpaca_paper:
                    raise
                logger.warning("AlpacaBroker failed to init, falling back to PaperBroker", exc_info=True)
                self.broker = PaperBroker(
                    initial_balance=100_000.0,
                    state_file=self.data_dir / "paper_broker_state.json",
                )

        # elif broker_type == "ibkr":
        #     try:
        #         from mrmrktkt.execution.ibkr import IBKRBroker
        #         port = (
        #             self.config.broker.live_port
        #             if self.config.execution.mode == "live"
        #             else self.config.broker.paper_port
        #         )
        #         self.broker = IBKRBroker(host="127.0.0.1", port=port, client_id=1)
        #         logger.info("Using IBKRBroker on port %d (mode=%s)", port, self.config.execution.mode)
        #     except ImportError:
        #         logger.warning("IBKRBroker not available, falling back to PaperBroker")
        #         self.broker = PaperBroker(
        #             initial_balance=100_000.0,
        #             state_file=self.data_dir / "paper_broker_state.json",
        #         )
        #     except Exception:
        #         logger.warning("IBKRBroker failed to init, falling back to PaperBroker", exc_info=True)
        #         self.broker = PaperBroker(
        #             initial_balance=100_000.0,
        #             state_file=self.data_dir / "paper_broker_state.json",
        #         )

        else:
            self.broker = PaperBroker(
                initial_balance=100_000.0,
                state_file=self.data_dir / "paper_broker_state.json",
            )

        await self.broker.connect()

    @staticmethod
    def _alpaca_credentials() -> tuple[str | None, str | None]:
        """Use service-friendly environment variables, then the OS keychain."""
        api_key = os.environ.get("MRMRKTKT_ALPACA_API_KEY")
        api_secret = os.environ.get("MRMRKTKT_ALPACA_API_SECRET")
        if not api_key or not api_secret:
            try:
                import keyring

                api_key = api_key or keyring.get_password("mrmrktkt", "alpaca_api_key")
                api_secret = api_secret or keyring.get_password("mrmrktkt", "alpaca_api_secret")
            except Exception:
                logger.debug("Alpaca keyring unavailable; using environment credentials", exc_info=True)
        return api_key, api_secret

    async def _init_v2(self) -> None:
        """Wire the sleeve executor; launch/account flattening belongs to its loop."""
        if not self.config.v2.enabled:
            return
        from mrmrktkt.dashboard.notifications import NotificationCentre
        from mrmrktkt.data.alpaca_bars import AlpacaDailyBars
        from mrmrktkt.data.sec_fundamentals import SecFundamentals
        from mrmrktkt.sleeves.hold_sleeve import HoldSleeve
        from mrmrktkt.sleeves.ledger import SleeveLedger
        from mrmrktkt.sleeves.monitor import SleeveMonitor

        api_key, api_secret = self._alpaca_credentials()
        if not api_key or not api_secret:
            raise BrokerUnavailableError("V2 requires Alpaca credentials for daily bars and prices")

        sender = self.telegram._send_raw if self.telegram and self.telegram.enabled else None
        self.notifications = NotificationCentre(
            self.db, sender=sender, config=self.config.telegram, bootstrap=self,
        )

        async def notify(message: Message) -> None:
            try:
                await self.notifications.send(message)
            except Exception:
                logger.exception("Could not queue strategy notification")

        self.sleeve_ledger = SleeveLedger(self.db)
        self.trading_control.db = self.db
        bars = AlpacaDailyBars(api_key, api_secret)
        halal_list_fn = partial(
            fetch_halal_list,
            self.data_dir,
            self.config.universe.halal_list_url,
            max_age_days=self.config.universe.halal_list_max_age_days,
        )
        sec = SecFundamentals(
            self.data_dir / "sec",
            self.config.v2.sec_user_agent,
            self.config.v2.hold.max_fundamentals_age_days,
            cik_fallbacks=self.config.v2.sec_cik_fallbacks,
        )
        self.hold_sleeve = HoldSleeve(
            cfg=self.config.v2,
            ledger=self.sleeve_ledger,
            broker=self.broker,
            bars=bars,
            quote_source=getattr(bars, "latest_quotes", None),
            sec=sec,
            halal_list_fn=halal_list_fn,
            notifications=self.notifications,
        )
        self.sleeve_monitor = SleeveMonitor(
            self.sleeve_ledger, bars, halal_list_fn, self.config.v2,
            notifications=self.notifications,
        )
        self.trading_control.attach(ledger=self.sleeve_ledger, monitor=self.sleeve_monitor)
        if self.config.v2.crypto_swing.enabled:
            from mrmrktkt.crypto_swing.market import BinancePublic
            from mrmrktkt.crypto_swing.sleeve import CryptoSwingSleeve

            self.crypto_swing_market = BinancePublic(self.data_dir / "crypto_swing")
            self.crypto_swing_sleeve = CryptoSwingSleeve(
                self.config.v2, self.sleeve_ledger, self.crypto_swing_market, self.db,
                notifications=self.notifications, stock_broker=self.broker,
            )
            self.sleeve_monitor.crypto_market = self.crypto_swing_market
            self.crypto_swing_sleeve.monitor = self.sleeve_monitor
        if self.config.v2.hunt.enabled:
            from mrmrktkt.data.alpaca_news import AlpacaNewsSource
            from mrmrktkt.data.stock_list import StockListProvider
            from mrmrktkt.data.universes import _fetch_alpaca_universe
            from mrmrktkt.hunt.context import ContextBuilder
            from mrmrktkt.hunt.hunt_sleeve import HuntSleeve
            from mrmrktkt.hunt.judge import Judge
            from mrmrktkt.hunt.scoring import HuntReporting
            from mrmrktkt.hunt.store import ThesisStore

            store = ThesisStore(self.db)
            judge = Judge(self.config.v2.hunt, store)
            stock_list = StockListProvider(
                bars, self.data_dir,
                partial(_fetch_alpaca_universe, api_key, api_secret, self.config.broker.alpaca_paper),
                self.config.v2.hunt.min_dollar_volume_usd,
            )
            crypto_value_fn = self.crypto_swing_sleeve.value if self.crypto_swing_sleeve else None
            context = ContextBuilder(bars, self.yahoo, self.news, store, self.sleeve_ledger,
                                     stock_list, self.data_dir / "hunt_context", cfg=self.config.v2.hunt,
                                     alpaca_news=AlpacaNewsSource(api_key, api_secret),
                                     crypto_value_fn=crypto_value_fn)
            self.hunt_sleeve = HuntSleeve(self.config.v2, self.sleeve_ledger, self.broker,
                                         bars, store, judge, context, context.stock_list, notify,
                                         notifications=self.notifications,
                                         quote_source=getattr(bars, "latest_quotes", None),
                                         crypto_value_fn=crypto_value_fn, sec=sec)
            self.sleeve_monitor.hunt_prices_fn = self.hunt_sleeve.record_prices
            self.hunt_reporting = HuntReporting(store, self.sleeve_ledger, bars, context.stock_list,
                                                 self.config.v2, notify,
                                                 stock_closes_fn=context.stock_closes)
        if self.app is not None:
            self.app.state.sleeve_ledger = self.sleeve_ledger
            self.app.state.sleeve_monitor = self.sleeve_monitor
            self.app.state.crypto_swing_sleeve = self.crypto_swing_sleeve
            self.app.state.hunt_reporting = self.hunt_reporting
            self.app.state.notifications = self.notifications
        if self.telegram is not None:
            self.telegram.set_sleeve_monitor(self.sleeve_monitor)
            self.telegram.set_hunt_reporting(self.hunt_reporting)

    async def _init_options(self) -> None:
        """Initialize options broker, data source, and greeks analyzer.

        Uses a separate Alpaca paper account dedicated to options trading.
        Credentials: MRMRKTKT_ALPACA_OPTIONS_KEY / _SECRET env vars, keyring fallback.
        Gracefully degrades: if options disabled or credentials missing, sets
        options_broker/options_data/greeks_analyzer to None.
        """
        self.options_broker = None
        self.options_data = None
        self.greeks_analyzer = None

        if self.config.v2.enabled:
            logger.info("Options trading disabled in v2 mode")
            return

        if not self.config.options.enabled:
            logger.info("Options trading disabled (options.enabled=false)")
            return

        try:
            import keyring
            opt_key = os.environ.get("MRMRKTKT_ALPACA_OPTIONS_KEY") or keyring.get_password("mrmrktkt", "alpaca_options_api_key")
            opt_secret = os.environ.get("MRMRKTKT_ALPACA_OPTIONS_SECRET") or keyring.get_password("mrmrktkt", "alpaca_options_api_secret")
        except Exception:
            opt_key = os.environ.get("MRMRKTKT_ALPACA_OPTIONS_KEY")
            opt_secret = os.environ.get("MRMRKTKT_ALPACA_OPTIONS_SECRET")
            logger.debug("Options keychain unavailable; using environment credentials", exc_info=True)

        if not opt_key or not opt_secret:
            logger.warning("Options credentials not found, options trading disabled")
            return

        # Options broker
        try:
            from mrmrktkt.execution.alpaca_options import AlpacaOptionsBroker
            self.options_broker = AlpacaOptionsBroker(
                api_key=opt_key, api_secret=opt_secret, paper=True,
            )
            await self.options_broker.connect()
            logger.info("AlpacaOptionsBroker connected (paper=True)")
        except Exception:
            logger.warning("AlpacaOptionsBroker failed to init", exc_info=True)
            self.options_broker = None

        # Options data source
        try:
            from mrmrktkt.data.alpaca_options import AlpacaOptionsData
            self.options_data = AlpacaOptionsData(
                api_key=opt_key, api_secret=opt_secret,
            )
            await self.options_data.connect()
            logger.info("AlpacaOptionsData connected")
        except Exception:
            logger.warning("AlpacaOptionsData failed to init", exc_info=True)
            self.options_data = None

        # Greeks analyzer (no external dependencies, always succeeds)
        from mrmrktkt.analysis.greeks import GreeksAnalyzer
        self.greeks_analyzer = GreeksAnalyzer()
        logger.info("GreeksAnalyzer initialized")

    def _init_order_management(self) -> None:
        """Initialize order manager and trade persistence."""
        self.order_manager = OrderManager(
            self.broker, self.event_bus, self.config.execution, self.config.risk,
            options_broker=getattr(self, "options_broker", None),
        )

        from mrmrktkt.execution.persistence import TradePersistence

        self.trade_persistence = TradePersistence(self.event_bus, self.db)
        self.trade_persistence.subscribe()

    async def _reconcile_positions(self) -> None:
        """Reconcile DB positions with stock broker on startup.

        Only considers stock positions (symbols without '/').
        Crypto positions are reconciled separately in _reconcile_crypto_positions.
        """
        try:
            broker_positions = await self.broker.get_positions()
            recon_result = await self.trade_persistence.reconcile_positions(
                broker_positions, asset_class="stock"
            )
            if recon_result["broker_only"]:
                logger.warning(
                    "Startup reconciliation: %d positions in broker but not in DB: %s",
                    len(recon_result["broker_only"]),
                    recon_result["broker_only"],
                )
            if recon_result["db_only"]:
                logger.warning(
                    "Startup reconciliation: %d DB positions not in broker: %s",
                    len(recon_result["db_only"]),
                    recon_result["db_only"],
                )
            logger.info(
                "Startup reconciliation complete: %d matched positions",
                len(recon_result["matched"]),
            )
        except Exception:
            logger.exception("Startup reconciliation failed (non-fatal)")

    async def _ensure_bracket_protection(self) -> None:
        """Check Alpaca positions for missing SL/TP and place OCO orders."""
        if not hasattr(self.broker, "ensure_bracket_protection"):
            return
        try:
            actions = await self.broker.ensure_bracket_protection(db=self.db)
            placed = [a for a in actions if a.get("action") == "placed_oco"]
            failed = [a for a in actions if "failed" in a.get("action", "")]
            if placed:
                logger.warning(
                    "Bracket health: placed OCO (SL+TP) for %d positions: %s",
                    len(placed),
                    [a["symbol"] for a in placed],
                )
            if failed:
                logger.error(
                    "Bracket health: FAILED for %d positions: %s",
                    len(failed),
                    [(a["symbol"], a.get("error", "")) for a in failed],
                )
            if not placed and not failed:
                logger.info("Bracket health: all positions have active SL+TP protection")
        except Exception:
            logger.exception("Bracket health check failed (non-fatal)")

    async def _reconcile_crypto_positions(self) -> None:
        """Reconcile DB crypto positions with crypto broker on startup.

        Delegates to the shared reconcile_positions() method with
        asset_class="crypto" so that only crypto symbols (containing '/')
        are considered, and both Position and Trade records are created
        for broker-only positions.
        """
        if not self.crypto_broker or not self.trade_persistence:
            return
        try:
            broker_positions = await self.crypto_broker.get_positions()
            recon_result = await self.trade_persistence.reconcile_positions(
                broker_positions, asset_class="crypto"
            )
            if recon_result["broker_only"]:
                logger.warning(
                    "Crypto reconciliation: %d positions in broker but not in DB: %s",
                    len(recon_result["broker_only"]),
                    recon_result["broker_only"],
                )
            if recon_result["db_only"]:
                logger.info(
                    "Crypto reconciliation: %d stale DB positions auto-closed: %s",
                    len(recon_result["db_only"]),
                    recon_result["db_only"],
                )
            logger.info(
                "Crypto reconciliation complete: %d matched, %d broker-only, %d stale-closed",
                len(recon_result["matched"]),
                len(recon_result["broker_only"]),
                len(recon_result["db_only"]),
            )
        except Exception:
            logger.exception("Crypto position reconciliation failed (non-fatal)")

    def _init_system_state(self) -> None:
        """Initialize the shared system state dict for the dashboard."""
        _t1_count = len(self.watchlist.get_tier(WatchlistTier.TIER_1))
        _t2_count = len(self.watchlist.get_tier(WatchlistTier.TIER_2))
        self._uptime_start = datetime.now(UTC).isoformat()

        # Determine initial ML status from model files on disk
        models_dir = self.data_dir / "models"
        direction_exists = (models_dir / "direction.joblib").exists()
        volatility_exists = (models_dir / "volatility.joblib").exists()
        initial_ml_status = "ready" if (direction_exists and volatility_exists) else "cold_start"

        # Determine last_retrain from sidecar metadata or file mtime
        last_retrain_str = "Never"
        direction_path = models_dir / "direction.joblib"
        meta_path = models_dir / "direction.meta.json"
        if meta_path.exists():
            try:
                import json as _json
                _meta = _json.loads(meta_path.read_text(encoding="utf-8"))
                last_retrain_str = _meta.get("trained_at", "Never") or "Never"
            except Exception:
                logger.debug("Model metadata unavailable", exc_info=True)
        if last_retrain_str == "Never" and direction_path.exists():
            try:
                _mtime = direction_path.stat().st_mtime
                last_retrain_str = datetime.fromtimestamp(_mtime, tz=UTC).isoformat()
            except Exception:
                logger.debug("Model modification time unavailable", exc_info=True)

        # Determine crypto initial ML status
        crypto_models_dir = self.data_dir / "models_crypto"
        crypto_direction_exists = (crypto_models_dir / "direction.joblib").exists()
        crypto_volatility_exists = (crypto_models_dir / "volatility.joblib").exists()
        initial_crypto_ml_status = "ready" if (crypto_direction_exists and crypto_volatility_exists) else "cold_start"

        self.system_state = {
            # Flat keys used by home.html
            "regime": None,
            "vix": None,
            "market_phase": "UNKNOWN",
            "trading_style": self.tf_config.style.value,
            "ml_status": initial_ml_status,
            "ml_samples": 0,
            "paused": False,
            "mode": self.config.account_type,
            "last_scan_time": None,
            "symbols_scanned": 0,
            "uptime_start": self._uptime_start,
            # Nested keys used by system.html
            "health": {
                "disk": None,
                "memory": None,
                "internet": None,
                "database": None,
                "broker": None,
            },
            "ml": {
                "status": initial_ml_status,
                "samples": 0,
                "last_retrain": last_retrain_str,
                "direction_trained": direction_exists,
                "volatility_trained": volatility_exists,
            },
            "market": {
                "regime_label": "Unknown",
                "regime_score": None,
                "vix": None,
                "phase": "UNKNOWN",
                "trading_style": self.tf_config.style.value,
            },
            "info": {
                "version": "v0.1.0",
                "mode": self.config.account_type,
                "uptime": "0h 0m",
                "watchlist": {"tier1": _t1_count, "tier2": _t2_count},
            },
            "crypto": {
                "ml_status": initial_crypto_ml_status,
                "direction_trained": crypto_direction_exists,
                "volatility_trained": crypto_volatility_exists,
            },
        }
        self.trading_control.system_state = self.system_state

    def _init_dashboard(self) -> None:
        """Initialize the FastAPI dashboard app and uvicorn server config.

        Creates the app and registers routes, but does NOT start serving.
        Call _start_dashboard_serving() after all components are ready.
        """
        try:
            self.app = create_app(
                self.event_bus,
                self.db,
                broker=self.broker,
                crypto_broker=self.crypto_broker,
                config=self.config,
                system_state=self.system_state,
                ml_models=self.ml_models,
                crypto_ml_models=self.crypto_ml_models,
                ollama_analyzer=self.sent_analyzer.ollama_analyzer,
                trading_control=self.trading_control,
                data_dir=self.data_dir,
            )
            uvi_config = uvicorn.Config(
                self.app,
                host=self.config.dashboard.host,
                port=self.config.dashboard.port,
                log_level="warning",
                log_config=None,
                proxy_headers=False,  # Access guards must see the actual socket peer.
            )
            self.server = uvicorn.Server(uvi_config)
        except Exception:
            logger.warning(
                "Dashboard failed to initialize (port %d may be in use). Continuing without dashboard.",
                self.config.dashboard.port,
                exc_info=True,
            )
            self.server = None

    def _start_dashboard_serving(self) -> None:
        """Start the dashboard server. Must be called after all components are initialized."""
        if self.server is None:
            return
        try:
            self.dashboard_task = asyncio.create_task(self.server.serve())
            self.dashboard_task.add_done_callback(_task_done_callback)
            logger.info(
                "Dashboard starting at http://%s:%d",
                self.config.dashboard.host,
                self.config.dashboard.port,
            )
        except Exception:
            logger.warning(
                "Dashboard failed to start (port %d may be in use). Continuing without dashboard.",
                self.config.dashboard.port,
                exc_info=True,
            )

    async def _init_telegram(self) -> None:
        """Initialize Telegram notifier if enabled."""
        if not self.config.telegram.enabled:
            return
        try:
            from mrmrktkt.dashboard.telegram import TelegramNotifier

            # Try env vars first (works under NSSM/services), then keyring
            token = os.environ.get("MRMRKTKT_TELEGRAM_TOKEN", "")
            chat_id = os.environ.get("MRMRKTKT_TELEGRAM_CHAT_ID", "")
            if not token or not chat_id:
                try:
                    import keyring

                    token = token or keyring.get_password("mrmrktkt", "telegram_token") or ""
                    chat_id = chat_id or keyring.get_password("mrmrktkt", "telegram_chat_id") or ""
                except Exception:
                    logger.debug("Keyring unavailable, using env vars only", exc_info=True)
            if token and chat_id:
                self.telegram = TelegramNotifier(token, chat_id, self.event_bus)
                self.telegram.set_trading_control(self.trading_control)
                self.telegram.set_system_state(self.system_state)
                if self.config.v2.enabled:
                    self.telegram.set_v2_context(self)
                if not self.config.v2.enabled:
                    self.telegram.subscribe()
                self.telegram.set_broker(self.broker)
                if self.crypto_broker:
                    self.telegram.set_crypto_broker(self.crypto_broker)
                if self.db:
                    self.telegram.set_db(self.db)
            else:
                logger.warning(
                    "Telegram enabled but no credentials found "
                    "(set MRMRKTKT_TELEGRAM_TOKEN/CHAT_ID env vars or keyring)"
                )
        except Exception:
            logger.exception("Telegram setup failed, continuing without it")

    async def _init_slack(self) -> None:
        """Optionally mirror outgoing Telegram notifications to Slack."""
        try:
            if not self.config.slack.enabled:
                return
            token = os.environ.get("MRMRKTKT_SLACK_BOT_TOKEN", "")
            channel_id = os.environ.get("MRMRKTKT_SLACK_CHANNEL_ID", "")
            if not token or not channel_id:
                logger.warning(
                    "Slack enabled but credentials missing "
                    "(set MRMRKTKT_SLACK_BOT_TOKEN and MRMRKTKT_SLACK_CHANNEL_ID)"
                )
                return

            from mrmrktkt.dashboard.slack import SlackNotifier

            self.slack = SlackNotifier(token, channel_id, channels=dict(self.config.slack.channels))
            if self.telegram is not None:
                self.telegram.set_mirror(self.slack.mirror)
            logger.info("Slack notification mirror configured")
        except Exception:
            logger.exception("Slack setup failed, continuing without it")

    def _init_slack_commands(self) -> None:
        try:
            if not (self.config.slack.enabled and self.config.slack.commands
                    and self.slack is not None and self.telegram is not None):
                return
            app_token = os.environ.get("MRMRKTKT_SLACK_APP_TOKEN", "").strip()
            owner = os.environ.get("MRMRKTKT_SLACK_OWNER_USER_ID", "").strip()
            if not app_token or not owner:
                logger.warning(
                    "Slack commands enabled but credentials missing "
                    "(set MRMRKTKT_SLACK_APP_TOKEN and MRMRKTKT_SLACK_OWNER_USER_ID)"
                )
                return

            from mrmrktkt.dashboard.slack_commands import SlackCommands

            public_channels = set(self.config.slack.channels.values())
            default_channel = os.environ.get("MRMRKTKT_SLACK_CHANNEL_ID", "").strip()
            if default_channel:
                public_channels.add(default_channel)
            self.slack_commands = SlackCommands(
                app_token, owner, self.telegram.run_command, public_channels=public_channels,
            )
            self.slack.slack_command_style = True
            self.slack_commands.start()
            logger.info("Slack commands configured")
        except Exception as exc:  # noqa: BLE001 - optional setup errors can contain credentials
            if self.slack is not None:
                self.slack.slack_command_style = False
            logger.warning("Slack commands setup failed, continuing without it (%s)", type(exc).__name__)

    async def _init_crypto(self) -> None:
        """Initialize crypto trading components (only if crypto.enabled)."""
        from mrmrktkt.analysis.crypto_regime import CryptoRegimeDetector
        from mrmrktkt.data.ccxt_source import CcxtDataSource
        from mrmrktkt.data.crypto_macro import CryptoMacroData
        from mrmrktkt.data.crypto_universe import (
            fetch_crypto_universe,
            get_crypto_universe,
        )

        logger.info("Initializing crypto engine (exchange: %s, sandbox: %s)",
                     self.config.crypto.exchange_id, self.config.crypto.sandbox)

        # Data source — always use production API for market data (free, no auth)
        # Testnet has limited/stale OHLCV data; execution uses sandbox separately
        self.crypto_data = CcxtDataSource(
            exchange_id=self.config.crypto.exchange_id,
            sandbox=False,
        )
        await self.crypto_data.connect()

        # Macro data (Fear/Greed, BTC dominance)
        self.crypto_macro = CryptoMacroData()

        # Regime detector
        self.crypto_regime_detector = CryptoRegimeDetector()

        # Broker — try env vars first (works under NSSM/services), then keyring
        api_key = os.environ.get("MRMRKTKT_CRYPTO_API_KEY", "")
        api_secret = os.environ.get("MRMRKTKT_CRYPTO_API_SECRET", "")
        if not api_key or not api_secret:
            try:
                import keyring
                api_key = api_key or keyring.get_password("mrmrktkt-crypto", "api_key") or ""
                api_secret = api_secret or keyring.get_password("mrmrktkt-crypto", "api_secret") or ""
            except Exception:
                logger.debug("Keyring unavailable for crypto keys, using env vars only", exc_info=True)

        try:
            if api_key and api_secret:
                from mrmrktkt.execution.ccxt_broker import CcxtBroker
                self.crypto_broker = CcxtBroker(
                    exchange_id=self.config.crypto.exchange_id,
                    api_key=api_key,
                    api_secret=api_secret,
                    sandbox=self.config.crypto.sandbox,
                    quote_currency=self.config.crypto.quote_currency,
                )
                logger.info("Crypto broker: CcxtBroker (%s, sandbox=%s)",
                            self.config.crypto.exchange_id, self.config.crypto.sandbox)
            else:
                logger.warning("No crypto API keys found, using PaperBroker for crypto")
                self.crypto_broker = PaperBroker(
                    initial_balance=self.config.crypto.paper_balance,
                    state_file=self.data_dir / "crypto_paper_broker_state.json",
                )
        except Exception:
            logger.warning("Failed to init ccxt broker, falling back to PaperBroker for crypto",
                           exc_info=True)
            self.crypto_broker = PaperBroker(
                initial_balance=self.config.crypto.paper_balance,
                state_file=self.data_dir / "crypto_paper_broker_state.json",
            )
        await self.crypto_broker.connect()

        # Watchlist
        self.crypto_watchlist = WatchlistManager(max_tier1=50, max_tier2=50)
        try:
            exchange_markets = None
            if (self.crypto_broker and
                    hasattr(self.crypto_broker, '_exchange') and
                    self.crypto_broker._exchange and
                    hasattr(self.crypto_broker._exchange, 'markets') and
                    self.crypto_broker._exchange.markets):
                exchange_markets = set(self.crypto_broker._exchange.markets.keys())
            # Always validate against Binance markets (data source uses ccxt/Binance
            # for OHLCV even when broker is PaperBroker).
            if exchange_markets is None:
                try:
                    import ccxt.async_support as ccxt_async
                    _tmp_exchange = ccxt_async.binance({"options": {"defaultType": "spot"}})
                    await _tmp_exchange.load_markets()
                    exchange_markets = set(_tmp_exchange.markets.keys())
                    await _tmp_exchange.close()
                    logger.info("Loaded Binance markets for universe validation (%d pairs)", len(exchange_markets))
                except Exception:
                    logger.debug("Could not load Binance markets for validation", exc_info=True)
            tier1, tier2 = await fetch_crypto_universe(
                tier1_count=30, tier2_count=70,
                exchange_markets=exchange_markets,
            )
        except Exception:
            tier1, tier2 = get_crypto_universe()
            logger.debug("Using fallback crypto universe", exc_info=True)
        for sym in tier1:
            self.crypto_watchlist.add(sym, WatchlistTier.TIER_1)
        for sym in tier2:
            self.crypto_watchlist.add(sym, WatchlistTier.TIER_2)

        # Crypto-specific risk config (more permissive than stock defaults)
        from datetime import timedelta

        from mrmrktkt.core.config import RiskConfig
        crypto_risk = RiskConfig(
            risk_per_trade_pct=self.config.crypto.risk_per_trade_pct,
            max_position_pct=25.0,
            max_positions=self.config.crypto.max_positions,
            max_capital_pct=200,  # Permissive — testnet comes pre-funded with many coins
            max_options_pct=0,
            max_sector_pct=200,  # All crypto is one "sector"; pre-funded testnet exceeds 100%
            daily_loss_pause_pct=8,  # Wider for crypto volatility
        )

        from mrmrktkt.core.config import OptionsConfig
        self.crypto_strategy = StrategyEngine(
            crypto_risk,
            OptionsConfig(enabled=False),  # Crypto has no options — never route bearish signals to puts
            cooldown=timedelta(minutes=30),
            atr_sl_multiplier=2.5,
            reward_ratio=2.0,
        )

        # Order manager with crypto risk config
        self.crypto_order_manager = OrderManager(
            self.crypto_broker,
            self.event_bus,
            self.config.execution,
            crypto_risk,
        )

        # Reconcile crypto positions (DB vs broker) before engine starts scanning
        await self._reconcile_crypto_positions()

        logger.info("Crypto engine initialized: %d tier1, %d tier2 pairs",
                     len(tier1), len(tier2))
