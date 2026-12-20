# CLAUDE.md

The product is called **Tharwa**. The Python package, environment variables and data folder keep the original name `mrmrktkt`.

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Build & Development Commands

```bash
# Install (editable mode with all dependencies)
pip install -e ".[dev]"

# Run the application
python -m mrmrktkt

# Run all tests (771 tests)
python3 -m pytest tests/ -v

# Run a single test file
python3 -m pytest tests/test_technical.py -v

# Run a single test
python3 -m pytest tests/test_technical.py::test_uptrend_positive_score -v

# Run tests with coverage
python3 -m pytest tests/ --cov=mrmrktkt --cov-report=term-missing

# Lint
ruff check mrmrktkt/


# Frontend (React 19 / Vite 8 dashboard)
cd frontend && npm run dev          # 127.0.0.1:5173; /api -> VITE_API_TARGET or http://127.0.0.1:9000
cd frontend && npm run build        # tracked production build -> frontend/dist/ and dist/assets/
cd frontend && npm run preview      # serve the production build locally
cd frontend && npm test             # Node test runner
cd frontend && npm run lint:tokens  # validate page CSS tokens
```

## Architecture

**Modular monolith** — single Python asyncio process running two parallel engines (stocks + crypto). All modules communicate via an in-process typed event bus (`core/event_bus.py`). No microservices. System bootstrap in `core/bootstrap.py` (943 lines), stock loop in `core/trading_engine.py` (1701 lines), crypto loop in `core/crypto_engine.py` (1064 lines). Entry point `main.py` (126 lines) creates `SystemBootstrap`, then runs `TradingEngine` and optionally `CryptoTradingEngine` as concurrent asyncio tasks.

### Data Flow Pipeline

```
STOCKS:
Scheduler (market phase) → Data Sources (Yahoo) → Pre-Scan Filters (price/volume/cap)
→ Halal Screening → Multi-Timeframe Analysis → Auto Style Selection
→ Technical + Fundamental + Sentiment + ML Scoring (27 features)
→ Score Amplifiers → Combined Scoring (adaptive weights) → Strategy Engine
→ Broker Routing (Alpaca stocks / Alpaca options) → Order Execution
→ Dashboard/Alerts

CRYPTO (parallel, 24/7):
Crypto Universe (CoinPaprika/CoinGecko) → Data Source (ccxt/Binance) → Crypto Regime Detection
→ Technical + Sentiment + ML Scoring → UT Bot Alerts
→ Combined Scoring → Strategy Engine → Order Execution (ccxt)
→ Dashboard/Alerts
```

### Module Map (mrmrktkt/ — 71 Python files)

**core/** — Infrastructure shared by everything
- `event_bus.py` — Async pub/sub. Events: `AnalysisCycleEvent`, `CycleCompleteEvent`, `MLTrainingEvent`. Handlers that throw don't break other handlers. History buffer (1000 events).
- `config.py` — Pydantic models. `AppConfig` root with 12 sub-configs (ExecutionConfig, RiskConfig, OptionsConfig, AnalysisConfig, BrokerConfig, UniverseConfig, ScannerConfig, DashboardConfig, TelegramConfig, TimeframeConfig, OllamaConfig, CryptoConfig). Includes `TradingStyle` enum (AUTO/DAY/SWING/POSITION), `TimeframeConfig` with per-tier indicator params and risk presets.
- `bootstrap.py` — `SystemBootstrap`: initializes ALL components in dependency order (config → DB → data sources → analysis → ML → strategy → broker → crypto → dashboard → telegram → health). Provides every component as an attribute. Handles first-run wizard, position reconciliation, and graceful shutdown.
- `trading_engine.py` — `TradingEngine`: the main stock trading loop (extracted from original main.py). Market-phase-aware scan intervals (60s open, 300s pre/after, 1800s overnight, 3600s weekends). Tier 1/2 scanning, regime detection, ML retraining, order execution.
- `crypto_engine.py` — `CryptoTradingEngine`: independent 24/7 crypto trading loop. No market-phase gating. Uses ccxt data, crypto-specific regime detection (Fear/Greed + BTC dominance), UT Bot alerts, separate ML models. Configurable scan interval (default 120s).
- `scheduler.py` — `get_market_phase(dt)` returns `MarketPhase` enum (PRE_MARKET/MARKET_OPEN/AFTER_HOURS/OVERNIGHT) based on US/Eastern time. US holidays 2025-2027.
- `circuit_breaker.py` — `CircuitBreaker` (closed/open/half-open states) and `RateLimiter` for external API resilience.
- `health.py` — 5 health checks (disk, memory, internet, DB, broker). Cross-platform (Windows ctypes + Unix resource). Publishes `HealthAlertEvent` on failures → routed to Telegram + WebSocket.
- `setup.py` — First-run wizard. Stores credentials in OS keychain via `keyring`. Creates config.yaml in paper mode.

**data/** — Market data and news sources (all implement `DataSource` or `NewsSource` protocol from `base.py`)
- `base.py` — 6 dataclasses: `MarketData`, `Quote`, `NewsEvent`, `FundamentalData`, `EarningsInfo`, `OptionsChain`. 2 protocols: `DataSource`, `NewsSource`.
- `yahoo.py` — `YahooFinanceSource`: fetch(), get_fundamentals(), get_earnings(), fetch_history(), fetch_vix(). Rate-limited (5/sec).
- `news.py` — `GoogleNewsSource`: RSS feed polling and search via feedparser. Symbol extraction from headlines.
- `social.py` — `StockTwitsSource`: aiohttp client, sentiment extraction from message entities.
- `universes.py` — Dynamic S&P 500 + NASDAQ 100 from Wikipedia scraping. 24h cache, fallback hardcoded list. Splits into tier1 (~50 mega-caps) and tier2 (rest).
- `ccxt_source.py` — `CcxtDataSource`: crypto market data via ccxt async (Binance default). Implements DataSource protocol (connect/disconnect/fetch) plus historical OHLCV and real-time quotes. Uses production API for data even in sandbox mode (testnet has stale OHLCV).
- `crypto_universe.py` — Dynamic top 100 crypto coins by market cap. Primary: CoinPaprika. Fallback: CoinGecko. Filters stablecoins (USDT, USDC, DAI, etc.) and wrapped tokens. 24h cache. Validates against exchange markets for tradeable pairs. Falls back to static curated list.
- `crypto_macro.py` — `CryptoMacroData`: Fear & Greed Index (alternative.me API) and global metrics (BTC dominance, total market cap) from CoinGecko.
- `alpaca_options.py` — `AlpacaOptionsData`: fetches options chains from Alpaca Markets API. OCC symbol parsing, ATM IV extraction, IV history tracking. Feeds GreeksAnalyzer with live options data.

**screening/** — Halal compliance and pre-scan filters
- `halal.py` — AAOIFI standard: 4 financial ratio thresholds (33%/33%/49%/5%) + sector filter. Options compliance levels (conservative/moderate/full). Purification ratio.
- `pre_scan.py` — `PreScanFilter`: hard filters applied before expensive analysis. Rejects penny stocks (< $5), micro-caps (< $300M), and illiquid symbols (< 500K avg volume). Reduces analysis load by ~60%.

**analysis/** — The analysis pipeline. Each module outputs a typed score dataclass.
- `technical.py` → `TechnicalScore` — 12 sub-computations: RSI, MACD, BB, MAs, ATR, volume, S/R, MFI, OBV, CMF, VWAP, composite. Configurable via `TechnicalParams`.
- `fundamental.py` → `FundamentalScore` — 6 metrics: P/E, growth, margins, debt, FCF, earnings surprise.
- `sentiment.py` → `SentimentScore` — Tri-fallback: Ollama → FinBERT → VADER. News 60% / social 40%.
- `ollama_sentiment.py` — Local LLM sentiment via Ollama. Multi-model routing: primary model (default qwen3-vl:30b) for routine scoring, reasoning model (deepseek-r1:14b) for ambiguous/high-impact, fallback chain (qwen3:30b → llama3.1:8b). Configurable via `OllamaConfig`. Cold-load timeout 90s, normal 45s.
- `ml_models.py` → `MLScore` — XGBoost direction (classifier) + volatility (regressor). Walk-forward validation. Cold-start: NO_DATA → COLLECTING (0-14d) → TRAINING (15-30d) → READY (30d+). Save/load via joblib. Separate instances for stock and crypto.
- `features.py` — `build_feature_vector()`: 27-element numpy array from technical/fundamental/sentiment/regime/volatility/IV metrics.
- `ml_training.py` — Training pipeline from DB `AnalysisSnapshot` table. `try_load_or_train()` on startup, `retrain_models()` nightly. Min 150 samples. Supports `asset_class` parameter ("stock" or "crypto") for separate model directories.
- `ml_health.py` — `ModelHealthChecker`: direction accuracy, conviction buckets, ML agreement analysis, feature importances, GREEN/YELLOW/RED verdict.
- `multi_timeframe.py` — 3-tier timeframe system: anchor (trend direction, veto gate), context (main analysis), execution (entry timing, ATR for SL/TP). Confluence scoring (20/50/30 weights).
- `regime.py` → `MarketRegime` — SPY vs 200 SMA, ADX, BB width, VIX. 4 labels: TRENDING_UP/DOWN, RANGE_BOUND, HIGH_VOL_CRISIS.
- `crypto_regime.py` → `CryptoRegimeDetector` — Crypto-specific regime using BTC price action, Crypto Fear & Greed Index, and BTC dominance. Returns the same `MarketRegime`/`RegimeLabel` types as the stock regime detector so the pipeline treats them identically.
- `greeks.py` → `GreeksAnalysis` — IV Rank, IV Percentile, ATM Greeks, P/C ratio, DTE recommendations. **Now wired into the live cycle via AlpacaOptionsData for IV Rank/Percentile feeds.**
- `scorer.py` → `AnalysisResult` — Weighted composite with adaptive per-stock-type weights. `classify_stock()` auto-classifies symbols as MEME/BLUE_CHIP/BIOTECH/DEFAULT based on symbol, sector, and market cap. `classify_crypto()` for crypto pairs. Default weights: Tech×0.50 + Fund×0.20 + Sent×0.15 + ML×0.15. Cold-start and sentiment-failure weight redistribution. Score amplifiers boost signals when multiple indicators align (momentum + volume + ML agreement).
- `ut_bot.py` → `UTBotResult` — UT Bot Alerts: ATR-based trailing stop crossover indicator (adapted from TradingView Pine Script). Generates buy/sell signals when price crosses an adaptive ATR trailing stop. Used by the crypto engine for entry/exit timing.

**strategy/** — Decision engine
- `engine.py` — `StrategyEngine`: 10-step pipeline: threshold → action → halal gate → cooldown → ATR check → SL/TP → options strategy → position sizing → risk checks → conviction. Conflict resolution (highest conviction wins). Shared by both stock and crypto engines (crypto disables options routing).
- `signals.py` — `Action` (BUY/SELL only, no shorting), `Instrument` (9 types), `SignalStrength` with calibrated thresholds (±0.50/±0.25, lowered from original ±0.70/±0.40). `TradeSignal` dataclass with style field.
- `options.py` — `select_strategy()`: IV-aware options strategy selection. 3-day earnings blackout.
- `risk.py` — ATR-based `PositionSizer`, SL/TP calculation, 7 portfolio risk checks (max positions, capital cap, sector concentration, daily loss pause, options allocation, max drawdown, weekly loss pause).
- `watchlist.py` — 3-tier watchlist with promotion/demotion, inactive detection, capacity management.
- `corporate_actions.py` — Ex-dividend SL adjustment, stock split position adjustment, options assignment detection.
- `style_selector.py` — `select_style()`: Automatic per-stock trading style selection (DAY/SWING/POSITION) based on VIX, ATR, earnings proximity, ADX.

**execution/** — Order execution (Alpaca stocks, Alpaca options, ccxt crypto)
- `base.py` — `Broker` Protocol (8 methods), `OrderType`, `OrderStatus`, `AccountInfo`, `Order`, `OrderResult`, `PositionInfo`.
- `paper.py` — `PaperBroker`: market/limit/stop fills with slippage, bracket orders (SL+TP) with OCO. State persistence to JSON. Used for both stock and crypto paper trading.
- `ibkr.py` — `IBKRBroker`: Legacy IBKR integration via ibapi. Kept for users with IBKR accounts but no longer the default.
- `alpaca.py` — `AlpacaBroker` (954 lines): Full Alpaca Markets integration. REST API via alpaca-py SDK. Supports: connect, get_account, get_positions, place_order (market/limit/stop + bracket/OCO), cancel_order. Default stock broker. Paper and live modes via `alpaca_paper` config flag. Credentials via env vars (`MRMRKTKT_ALPACA_API_KEY`, `MRMRKTKT_ALPACA_API_SECRET`) or keyring.
- `alpaca_options.py` — `AlpacaOptionsBroker`: Options order execution via dedicated Alpaca paper account. OCC contract symbol resolution, options-specific order types. Credentials: `MRMRKTKT_ALPACA_OPTIONS_KEY` / `_SECRET` env vars.
- `ccxt_broker.py` — `CcxtBroker`: crypto exchange broker via ccxt async API (Binance default). Implements Broker protocol. Supports sandbox/testnet mode. Bracket orders placed as separate child orders after primary fill. Configurable quote currency (default USDT). Falls back to PaperBroker if no API keys.
- `manager.py` — `OrderManager`: validation → place → fill lifecycle. Intelligent broker routing: directs stock orders to AlpacaBroker, options to AlpacaOptionsBroker, crypto to CcxtBroker. Training wheels mode for first 10 live trades. Publishes `OrderPlacedEvent`/`OrderFilledEvent`/`PositionUpdateEvent`.
- `persistence.py` — `TradePersistence`: event bus subscriber that writes `Trade` and `Position` records to DB on order fills.

**dashboard/** — Web UI and notifications
- `mirror.py` — Always-available local dashboard: live upstream forwarding with an isolated saved SQLite copy when the bot is unreachable; no trading engines or Telegram.
- `app.py` — FastAPI app factory via `create_app()`. Serves the React SPA from `frontend/dist/`. CORS middleware for Vite dev server. Mounts API routes and WebSocket endpoint. SPA fallback routing (all non-API paths serve `index.html`).
- `routes.py` — JSON API endpoints serving data to the React SPA. 16 endpoints: `/api/positions`, `/api/trades`, `/api/signals`, `/api/performance`, `/api/system`, `/api/model-health`, `/api/equity-history`, `/api/signals-chart`, `/api/ohlcv/{symbol}`, `/api/analysis/{symbol}`, `/api/halal-screening`, plus 5 crypto-specific endpoints (`/api/crypto/positions`, `/api/crypto/trades`, `/api/crypto/signals`, `/api/crypto/performance`, `/api/crypto/equity-history`).
- `ws.py` — `WebSocket` manager for real-time React frontend updates. Bridges event bus to browser clients via WebSocket at `/ws`. Subscribes to: OrderFilled, PositionUpdate, AnalysisCycle, CycleComplete, MLTraining, HealthAlert. Replaces SSE for the React frontend.
- `sse.py` — `SSEBridge` connects event bus to browser clients via Server-Sent Events (legacy, still available alongside WebSocket).
- `telegram.py` — `TelegramNotifier`: the Telegram transport and command polling. In v2 mode every text comes from `messages.py` and goes through the notification centre; the old alert templates only serve the retired engine.
- `messages.py` — one pure function per Telegram message (facts in, `Message` out).
- `notifications.py`, `notification_snapshots.py` — the notification centre: send-once delivery with retries, quiet hours, the problem list (one message, one escalation, one "Fixed"), the 08:00 summary, start/stop/health messages.
- `operator.py` — once-daily checks and a factual owner review; records checks, notes and fixed owner requests without trading or changing controls.
- `readiness.py` — read-only readiness gates from saved paper-trading evidence, merged with manual items for the live dashboard and saved-copy mirror.
- `telegram_commands.py` — the v2 commands (/money, /stocks, /crypto, /trades, /health, /pause, /resume, per-strategy pause and resume).
- `controls.py` — `TradingControl`: the single writer for every pause and resume (whole bot and per strategy). A pause applies in memory at once; nothing else writes control state.
- `v2_views.py`, `v2_data.py`, `v2_intraday*.py` — the `/api/v2/*` dashboard API (contract: `docs/dashboard-v2-api.md`).

**frontend/** — React SPA dashboard (separate from Python package)
- Approved Aurora Terminal: React 19, Vite 8, HashRouter, plain CSS tokens, Motion, Paper shaders, lightweight-charts 5, cmdk, D3, and bundled variable fonts.
- Six pages: Overview, Hold, Hunting, Crypto, Reports, System; shared components and React context with 30-second REST polling.
- Real API by default (`.env`: `VITE_USE_FIXTURES=0`); opt-in sample modes `?fixtures=1|full|empty|off`. See `frontend/NOTES.md` for running and building. `frontend/dist/` is tracked for deployment without a production build step.

**storage/** — Database
- `database.py` — Async SQLite with WAL mode, NORMAL synchronous, 5s busy timeout.
- `models.py` — 14 SQLAlchemy tables: trades, signals, analysis_snapshots, halal_screening, events, positions, daily_performance, ohlcv_candles, api_calls, ai_decisions, config_changes, performance_snapshots, system_log, iv_history.
- `archive.py` — Compresses 1-min candles to 5-min after retention period.
- `write_buffer.py` — In-memory batching of candles/events/api_calls, auto-flush every 5 seconds.

**backtest/** — Backtesting engine
- `engine.py` — Event-driven backtester with SMA(20) momentum signal (standalone, does NOT replay the live analysis pipeline). `SlippageModel`, `CommissionModel` (IBKR rates), `BacktestResult` with Sharpe/drawdown/win-rate/profit-factor metrics. **Note: Uses its own SMA-20 crossover signal, not the main analysis pipeline. Useful for performance measurement, not for validating live signal logic.**

### System Startup (main.py → SystemBootstrap → Engines)

`main.py` is the entry point (126 lines). It:
1. Resolves `DATA_DIR` from `MRMRKTKT_DATA` env var or `~/.mrmrktkt`
2. Configures rotating file logging before any app imports
3. Creates `SystemBootstrap(DATA_DIR)` and calls `await bootstrap.initialize()`
4. Creates `TradingEngine(bootstrap)` for stocks
5. Optionally creates `CryptoTradingEngine(bootstrap)` if `config.crypto.enabled`
6. Runs both engines as concurrent asyncio tasks with signal handling (SIGINT/SIGTERM, Windows-compatible)

### Stock Trading Loop (TradingEngine)

The stock engine runs a continuous loop:
1. **Market phase detection** — PRE_MARKET/MARKET_OPEN/AFTER_HOURS/OVERNIGHT
2. **Health checks** — every 5 minutes, alerts published to Telegram + dashboard
3. **Nightly ML retraining** — overnight phase, once per day
4. **Regime detection** — SPY candles + VIX → MarketRegime (shared across all symbols)
5. **Tier 1 scan** (concurrent, semaphore=5) — for each symbol:
   - Fetch OHLCV history → pre-scan filter (price/volume/cap) → halal screening → auto style selection
   - Multi-timeframe analysis (anchor gate) → technical → fundamental → sentiment → ML
   - Score amplifiers (momentum + volume + ML alignment) → combined scoring (adaptive stock type weights) → strategy evaluation
   - Record AnalysisSnapshot + Signal to DB → publish AnalysisCycleEvent
6. **Tier 2 scan** — every 15 min during market hours, promotes active symbols
7. **Execute best signals** — multi-signal execution per cycle, highest conviction first, conflict resolution
8. **Check pending orders** — paper broker SL/TP simulation
9. **Record daily performance** — after market hours
10. **Watchlist maintenance** — demote inactive symbols
11. **Dashboard + system state update** → publish CycleCompleteEvent
12. **Sleep** until next cycle (60s market open, 300s pre/after, 1800s overnight, 3600s weekends)

### Crypto Trading Loop (CryptoTradingEngine)

Runs 24/7 alongside the stock engine (no market-phase gating):
1. **Crypto regime detection** — BTC price action + Fear/Greed Index + BTC dominance
2. **Universe scan** — top coins from CoinPaprika/CoinGecko, filtered by exchange availability
3. **Per-coin analysis** — Technical (via ccxt OHLCV) + Sentiment + ML + UT Bot alerts
4. **Strategy evaluation** — same StrategyEngine with crypto-specific risk config (options disabled)
5. **Order execution** — via CcxtBroker (Binance) or PaperBroker
6. **ML retraining** — separate crypto ML models, nightly cycle
7. **Sleep** until next scan (default 120s, configurable)

### Key Patterns

- **All timestamps are UTC internally.** Market phase calculations convert to US/Eastern. Dashboard displays in local timezone.
- **Protocols for pluggability.** `DataSource`, `NewsSource`, `Broker` are all `Protocol` classes.
- **Event bus decoupling.** Modules never import each other directly for communication.
- **Config defaults.** Missing `config.yaml` → system runs with defaults.
- **Halal gate.** Every stock trade signal passes through halal screening before execution. Crypto skips halal screening.
- **No short selling.** `Action` enum is BUY/SELL only. Bearish via puts/bear spreads (if options enabled, stocks only).
- **Adaptive weights.** Stocks auto-classified as MEME/BLUE_CHIP/BIOTECH/DEFAULT with different analysis weight profiles.
- **Multi-timeframe.** Anchor trend vetoes counter-trend signals. Execution tier ATR used for SL/TP.
- **Graceful degradation.** Sentiment: Ollama → FinBERT → VADER fallback. ML: neutral during cold start. Weight redistribution on component failure.
- **MRMRKTKT_DATA env var.** All data paths (DB, logs, models, broker state) resolve from this env var. Defaults to `~/.mrmrktkt`. Critical for NSSM service deployment where SYSTEM account has a different `Path.home()`.
- **Separate ML models for stock and crypto.** Stored in `models/` and `models_crypto/` respectively under DATA_DIR.
- **Alpaca is the default stock broker.** Replaced IBKR. Supports paper and live trading. Options use a separate dedicated Alpaca paper account. Env vars: `MRMRKTKT_ALPACA_API_KEY`, `MRMRKTKT_ALPACA_API_SECRET` (stocks), `MRMRKTKT_ALPACA_OPTIONS_KEY`, `MRMRKTKT_ALPACA_OPTIONS_SECRET` (options).

## v2 (since 2026-11): read this first

The bot now runs in "v2" mode (`v2.enabled: true`): three strategies with their own ledger (`mrmrktkt/sleeves/`, `mrmrktkt/hunt/`, `mrmrktkt/crypto_swing/`), driven by `sleeves/engine_v2.py` and `crypto_swing/engine.py`. The older single-pipeline engine described below is retired but still in the tree. Dashboard API: `docs/dashboard-v2-api.md`. Frontend: `frontend/NOTES.md` and `frontend/DESIGN.md`. Tests: `python -m pytest tests/ -q` (about 2,000) and `cd frontend && npm test`.

To send Crypto orders to a separate Alpaca paper account, set `v2.crypto_swing.mode: alpaca_paper` and `v2.crypto_swing.cost_bps: 25`, then supply that account's credentials only through `MRMRKTKT_ALPACA_CRYPTO_KEY` and `MRMRKTKT_ALPACA_CRYPTO_SECRET`. Both account identities must be read successfully from their brokers and differ; missing credentials, unknown identities or matching account numbers block trading without simulated fallback. Recovery and execution share database ownership, and intent updates reject stale writes. Buys use dollar-notional market orders, rounded down to cents and capped by unreserved ledger cash including costs in both slot sizing and execution; a fresh ask must support the asset minimum with a 2% margin, subject to the $1 floor. Sells use quantities capped by both the ledger and account holdings. Immediately before the SDK submission, the worker checks the existing in-memory pause and shutdown controls without another await or thread hand-off: a blocked order is retired as not submitted, pauses only block buys, and shutdown blocks either side before sending. Submission and cancellation use a dedicated SDK client and separate HTTP session with `_retry = 0`, `_retry_wait = 0`, and `_retry_codes = ()`; every call sends at most one mutation request. Read-only clients retain SDK retries. A background account-refresh daemon blocked in DNS resolution can outlive the adapter's `close()` and ends with the process. Every crypto HTTP session has a default 5-second connect and 20-second read timeout, with a longer asynchronous wait (30 seconds for mutations; read waits include the SDK retry budget). HTTP 408, 429 and 5xx submission failures remain ambiguous. Other definitive Alpaca API client errors retire the intent as rejected, retaining only the status and a safe HTTP reason in the run's skipped/unfilled report; a duplicate-client-ID 422 instead proves acceptance and requires lookup recovery even if the snapshot is initially missing. An intent with an earlier ambiguous submission cannot be retired by a later submit rejection; only broker lookup evidence decides. Ambiguous submissions block new buys and that coin's orders, while other coins can exit, including after restart. A never-observed order is retired as not accepted only after at least 10 minutes and three successful not-found lookups at least 60 seconds apart; failed lookups do not count. Each attempted buy durably reserves its notional plus configured fee allowance before submission; not-accepted retirement unblocks trading but retains that cash reservation until booking, definitive broker resolution, or the end of the seven-day recheck window measured from retirement. A never-observed reservation expires with one log line; observed or in-flight orders never expire this way. Existing ambiguous intents acquire the same reservation during recovery. The sleeve exposes reserved cash before broker recovery, daily reports persist `reserved_cash`, and the crypto dashboard API exposes that optional numeric field for cash reserved for an unconfirmed order. Active submit workers are tracked by account and client order ID across adapter instances in the process, and their intents cannot retire while the worker is still running, including after asynchronous cancellation. Elapsed time uses a monotonic clock within the executor; persisted wall-clock evidence resumes after restart, but backward jumps or jumps greater than one day restart the observation window. Legacy intents without an attempt timestamp also start a fresh window. Every `prepare()` rechecks up to 100 recently rejected or not-accepted intents from the last seven days, rotating through larger histories; legacy retirement ages fall back to their attempt or creation timestamp. A newly visible order reopens the intent before reconciliation and follows normal terminal recovery and idempotent booking. Reopened buys use the current ledger balance to attribute received coin after intervening booked trades and add the new purchase at its own fill price to the currently held cost basis; buy receipts never inherit the original holding's stale average cost; another unsettled intent for that coin keeps them pending. An order previously observed through submission, lookup or open orders always requires terminal recovery. Sales book only the quantity actually sold; any remainder stays in the ledger, valuation and reconciliation, and a later purchase adds to it. Shared Decimal helpers snap only tiny float noise to the asset increment before minimum checks, reconciliation and sell rounding. Dust is strictly below the minimum after snapping; a balance equal to the minimum keeps its strategy slot and remains sellable. Dust uses no strategy slot, triggers no exit, permits another purchase of that coin and is omitted from holding lists and counts; later sales include accumulated dust when rounding the whole position down to the trade increment. Reconciliation checks every account balance, including unknown dust, allowing one trade increment for broker rounding. Cash differences below half a cent are ignored, including previously persisted tiny fee-shortfall problems; a fee shortfall of at least half a cent is recorded and blocks new buys while exits of other coins remain available. Ledger storage and stock accounting remain unchanged. The client always uses Alpaca paper trading, and real-money trading is unsupported. Run `python -m mrmrktkt.crypto_swing.alpaca_check` for a read-only connection check. The defaults remain `mode: paper` and `cost_bps: 10`, which simulate fills locally without a minimum order size or dust filtering.

Crypto also supports a fixed coin list: set `v2.crypto_swing.coins: [BTC, ETH]` to follow Bitcoin and Ether in that order, buying whenever each coin's UT Bot state on the last closed daily candle is up and selling when it is down. Unless explicitly set, this derives two positions at 50% of Crypto's value each, subject to cash, costs and all existing execution guards. The comparison basket is the configured coins held without the trend filter; the separate Bitcoin comparison remains. Coins are uppercase base symbols, deduplicated in order, with at most ten; fixed-list slots are capped at 50%, and `slot_pct * max_positions` cannot exceed 100%. A one-coin list requires an explicit `slot_pct` of 50 or less. No monthly ranking or list cache is used, and unavailable coins are reported individually while the others continue. Existing off-list holdings still count toward the position limit and follow the normal exit rules, but are never bought again. Leaving `coins` empty preserves the default top-coin selection, flip-day entries, ten-position limit and 10% slot sizing.

## Current State (2026-04-02)

All 6 phases built and fully wired. 771 tests passing (58 test files). System runs two parallel engines: stock trading via Alpaca (market-hours-aware) and crypto trading via ccxt/Binance (24/7). Options trading pipeline fully operational via Alpaca with IV analysis, Greeks, and strategy selection. React SPA dashboard with WebSocket live updates. Production-ready for paper trading.

### Known Limitations
- **Alpaca options** use a dedicated paper account — live options trading not yet tested
- **BacktestEngine** uses standalone SMA-20 signal, not the real analysis pipeline
- **Data sources** use free APIs with delays: yfinance (15-min delayed quotes), Google News RSS (10-30 min), StockTwits (unreliable)
- **Crypto data** uses production Binance API for OHLCV (testnet has stale/limited data)

## Key Documents

- **Setup:** `README.md`
- **Dashboard API:** `docs/dashboard-v2-api.md`
- **Frontend:** `frontend/NOTES.md`, `frontend/DESIGN.md`
