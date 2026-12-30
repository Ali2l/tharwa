# mrmrktkt/core/config.py
import logging
import re
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from mrmrktkt.dashboard.slack import TOPICS

logger = logging.getLogger(__name__)


class ExecutionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["paper", "live"] = "paper"
    live_training_wheels: bool = True
    training_wheel_count: int = 10


class RiskConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    risk_per_trade_pct: float = 1.0  # % of portfolio equity to risk per trade
    max_position_pct: float = 15.0   # max % of portfolio in a single position
    max_position_value: float = 15_000.0  # hard dollar cap per position (0 = disabled)
    max_positions: int = 50
    max_capital_pct: int = 100
    max_options_pct: int = 20
    max_sector_pct: int = 100
    daily_loss_pause_pct: int = 3
    max_drawdown_pct: float = 25.0       # max total drawdown from peak equity before halting
    weekly_loss_pause_pct: float = 15.0   # weekly loss threshold to pause trading

    # Trailing stop ratchet (profit locking)
    trailing_ratchet_enabled: bool = False
    trailing_ratchet_atr_multiplier: float = 1.5  # Tighter than entry (entry uses 2.0)
    trailing_ratchet_reward_ratio: float = 2.0     # TP = SL distance * this (must be >= 1.5)
    trailing_ratchet_min_profit_pct: float = 1.0   # Only ratchet after 1% profit

    @field_validator("trailing_ratchet_reward_ratio")
    @classmethod
    def _reward_ratio_floor(cls, v: float) -> float:
        if v < 1.5:
            raise ValueError("trailing_ratchet_reward_ratio must be >= 1.5 to avoid TP below current price")
        return v


class OptionsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    compliance_level: Literal["conservative", "moderate", "full"] = "conservative"
    max_contracts_per_trade: int = 5
    max_dte: int = 45
    min_iv_rank: float = 30.0


class AnalysisWeights(BaseModel):
    model_config = ConfigDict(extra="forbid")

    technical: float = 0.50
    fundamental: float = 0.20
    sentiment: float = 0.15
    ml: float = 0.15

    @model_validator(mode="after")
    def weights_must_sum_to_one(self) -> "AnalysisWeights":
        total = self.technical + self.fundamental + self.sentiment + self.ml
        if abs(total - 1.0) > 0.01:
            raise ValueError(
                f"Analysis weights must sum to 1.0, got {total:.2f}"
            )
        return self


class AnalysisConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weights: AnalysisWeights = AnalysisWeights()


class BrokerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = "alpaca"        # "alpaca", "paper" (or "ibkr" — commented out)
    paper_port: int = 4002      # IBKR only
    live_port: int = 4001       # IBKR only
    alpaca_paper: bool = True   # Alpaca only: use paper endpoint


class DashboardConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    port: int = 9000
    host: str = "127.0.0.1"
    allowed_hosts: list[str] = []
    remote_read: bool = False
    live_refresh_seconds: float = Field(default=60, ge=30, allow_inf_nan=False)


class TelegramConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    summary_time: str = "08:00"
    quiet_hours_start: str = "23:00"
    quiet_hours_end: str = "08:00"
    timezone: str = "Asia/Riyadh"

    @field_validator("summary_time", "quiet_hours_start", "quiet_hours_end")
    @classmethod
    def valid_clock_time(cls, value: str) -> str:
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("Use a 24-hour time in HH:MM format")
        return value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Use a valid IANA time zone") from exc
        return value


class SlackConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    commands: bool = False
    channels: dict[str, str] = {}

    @field_validator("channels")
    @classmethod
    def valid_channels(cls, value: dict[str, str]) -> dict[str, str]:
        for topic, channel in value.items():
            if topic not in TOPICS:
                raise ValueError(f"Unknown Slack topic: {topic}")
            if not re.fullmatch(r"[CG][A-Z0-9]{6,}", channel):
                raise ValueError(f"Invalid Slack channel ID for {topic}")
        return value


class TradingStyle(StrEnum):
    AUTO = "auto"
    DAY = "day"
    SWING = "swing"
    POSITION = "position"


class TimeframeTierConfig(BaseModel):
    """Config for one tier of the 3-tier timeframe system."""
    model_config = ConfigDict(extra="forbid")

    interval: str = "1d"
    period: str = "1y"
    rsi_window: int = 14
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    bb_window: int = 20
    sma_short: int = 20
    sma_mid: int = 50
    sma_long: int = 200
    atr_window: int = 14
    mfi_window: int = 14


class RiskPreset(BaseModel):
    """Timeframe-specific risk parameters."""
    model_config = ConfigDict(extra="forbid")

    atr_sl_multiplier: float = 2.0
    reward_ratio: float = 2.0
    cooldown_minutes: int = 60
    risk_per_trade_pct: float = 1.0  # % of portfolio equity to risk per trade


class TimeframeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style: TradingStyle = TradingStyle.SWING
    anchor: TimeframeTierConfig = TimeframeTierConfig(interval="1wk", period="5y", sma_short=10, sma_mid=20, sma_long=50, atr_window=14)
    context: TimeframeTierConfig = TimeframeTierConfig(interval="1d", period="1y")
    execution: TimeframeTierConfig = TimeframeTierConfig(interval="1h", period="730d", sma_short=10, sma_mid=25, sma_long=100, atr_window=14)
    risk: RiskPreset = RiskPreset()

    @classmethod
    def for_style(cls, style: TradingStyle) -> "TimeframeConfig":
        if style == TradingStyle.AUTO:
            # Defaults to swing params; overridden per-stock at runtime
            return cls(style=style)
        if style == TradingStyle.DAY:
            return cls(
                style=style,
                anchor=TimeframeTierConfig(interval="1h", period="60d", rsi_window=14, macd_fast=12, macd_slow=26, macd_signal=9, sma_short=10, sma_mid=25, sma_long=100),
                context=TimeframeTierConfig(interval="15m", period="60d", rsi_window=9, macd_fast=8, macd_slow=17, macd_signal=9, sma_short=10, sma_mid=25, sma_long=100),
                execution=TimeframeTierConfig(interval="5m", period="5d", rsi_window=7, macd_fast=5, macd_slow=13, macd_signal=5, sma_short=10, sma_mid=25, sma_long=50, atr_window=10),
                risk=RiskPreset(atr_sl_multiplier=1.5, reward_ratio=1.5, cooldown_minutes=15, risk_per_trade_pct=0.5),
            )
        elif style == TradingStyle.POSITION:
            return cls(
                style=style,
                anchor=TimeframeTierConfig(interval="1mo", period="max", rsi_window=14, sma_short=3, sma_mid=6, sma_long=12, atr_window=14),
                context=TimeframeTierConfig(interval="1wk", period="5y", sma_short=10, sma_mid=20, sma_long=50),
                execution=TimeframeTierConfig(interval="1d", period="1y"),
                risk=RiskPreset(atr_sl_multiplier=3.0, reward_ratio=3.0, cooldown_minutes=1440, risk_per_trade_pct=1.5),
            )
        else:  # SWING (default)
            return cls(style=style)


class OllamaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary_model: str = "gemma3:12b"
    reasoning_model: str = "deepseek-r1:14b"
    fallback_models: list[str] = ["llama3.1:8b"]
    base_url: str = "http://localhost:11434"


class CryptoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    exchange_id: str = "binance"
    sandbox: bool = True
    scan_interval_seconds: int = 120
    risk_per_trade_pct: float = 0.5
    max_positions: int = 50
    max_capital_pct: float = 100.0
    paper_balance: float = 25_000.0
    quote_currency: str = "USDT"


class UniverseConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exchanges: list[str] = ["NASDAQ"]
    use_alpaca: bool = True  # try Alpaca universe if keys available
    halal_list_url: str = "https://www.sp-funds.com/wp-content/uploads/data/TidalFG_Holdings_SPUS.csv"
    halal_list_max_age_days: int = 7


class ScannerConfig(BaseModel):
    """Pre-scan and momentum filters — reject stocks before/after analysis.

    Hard gates disabled below are now score amplifiers in CombinedScorer.
    """
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    min_price: float = 2.0              # F1: minimum last close ($)
    min_market_cap: float = 300_000_000  # F2: minimum market cap ($)
    min_volume: int = 500_000            # F3: minimum current volume
    min_avg_volume: float = 1_000_000    # F4: minimum ~90-day avg volume
    min_relative_volume: float = 0.0     # F5: current vol / avg vol (disabled, now score amplifier)
    # Momentum / technical filters (T1-T6, run after technical analysis)
    momentum_enabled: bool = True
    require_above_sma20: bool = False     # T1: price must be above SMA-20 (disabled, let scoring handle)
    require_above_sma50: bool = True     # T2: price must be above SMA-50
    min_rsi: float = 0.0               # T3: minimum RSI (disabled, RSI > 60 buys tops)
    require_week_positive: bool = False   # T4: 1-week return must be positive (disabled, rejects pullbacks)
    require_month_positive: bool = False  # T5: 1-month return must be positive (disabled, redundant with SMA-50)
    min_weekly_volatility: float = 0.0   # T6: minimum weekly volatility % (disabled, kills blue chips)
    # Gap scanner (S1)
    gap_scanner_enabled: bool = True
    min_gap_pct: float = 2.0            # S1: minimum gap up % to flag
    max_signals_per_cycle: int = 3      # Maximum trades per scan cycle


class HoldSleeveConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    size_group: int = 60
    holdings: int = 25
    keep_rank: int = 40
    keep_size_rank: int = 80
    drift_low: float = 0.5
    drift_high: float = 1.5
    momentum_lookback_days: int = 252
    momentum_skip_days: int = 21
    max_fundamentals_age_days: int = 460
    drawdown_pause_pct: float = 15.0
    underperform_pause_pts: float = 5.0
    underperform_after_days: int = 182

    @model_validator(mode="after")
    def validate_keep_size_rank(self) -> "HoldSleeveConfig":
        if self.keep_size_rank < self.size_group:
            raise ValueError(
                f"keep_size_rank ({self.keep_size_rank}) must be at least size_group ({self.size_group})"
            )
        return self


class HuntSleeveConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    min_dollar_volume_usd: float = Field(default=20_000_000, ge=0, allow_inf_nan=False)
    benchmark_symbol: str = "SPY"
    model: str = "claude-opus-5-5"
    effort: str = "high"
    run_times_et: list[str] = ["10:15", "13:00", "15:15"]
    daily_spend_cap_usd: float = 5.0
    decision_reserve_usd: float = Field(default=0.60, ge=0, allow_inf_nan=False)
    assumed_cost_bps: float = Field(default=5.0, ge=0, lt=10000, allow_inf_nan=False)
    input_usd_per_mtok: float = 4.0
    output_usd_per_mtok: float = 20.0
    cache_read_multiplier: float = Field(default=0.10, ge=0, allow_inf_nan=False)
    cache_write_multiplier: float = Field(default=1.25, ge=0, allow_inf_nan=False)
    web_search_usd_per_use: float = 0.01
    max_web_searches: int = 8
    max_web_fetches: int = Field(default=4, ge=0, le=10)
    web_fetch_max_tokens: int = Field(default=4000, ge=500, le=20000)
    conviction_pct: dict[str, float] = {"low": 1.0, "medium": 2.0, "high": 3.0}
    max_thesis_pct: float = 5.0
    max_stock_pct: float = 3.0
    max_open_theses: int = 8
    learning_period: bool = False
    learning_target_open: int = Field(default=5, ge=1)
    max_new_theses_per_run: int = Field(default=2, ge=0)
    max_trigger_entries_per_run: int = Field(default=2, ge=0)
    max_judge_closes_per_run: int = Field(default=2, ge=0)
    max_judge_closes_per_day: int = Field(default=4, ge=0)
    min_hold_days: int = 5
    max_hold_days: int = 60
    max_picks_per_scenario: int = 4
    drawdown_pause_pct: float = 10.0
    underperform_pause_pts: float = 5.0
    underperform_after_days: int = 182

    @model_validator(mode="after")
    def learning_target_within_open_limit(self) -> "HuntSleeveConfig":
        if self.learning_period and self.learning_target_open > self.max_open_theses:
            raise ValueError(
                f"learning_target_open ({self.learning_target_open}) must not exceed "
                f"max_open_theses ({self.max_open_theses}) when learning_period is true"
            )
        return self

    @field_validator("benchmark_symbol")
    @classmethod
    def valid_benchmark(cls, value: str) -> str:
        value = value.strip().upper().replace(".", "-")
        if not re.fullmatch(r"[A-Z][A-Z0-9]{0,9}(?:-[A-Z0-9]{1,4})?", value):
            raise ValueError("benchmark_symbol must be a stock ticker")
        return value


class CryptoSwingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    enabled: bool = False
    mode: str = "paper"
    key_value: float = Field(default=2.0, gt=0)
    atr_period: int = Field(default=10, ge=1)
    heikin_ashi: bool = True
    min_candles: int = Field(default=365, ge=365, le=999)
    coins: list[str] = Field(default_factory=list)
    universe_size: int = Field(default=20, ge=1, le=20)
    universe_candidate_pool: int = Field(default=150, ge=0)
    universe_guard_attempts: int = Field(default=3, ge=0)
    market_cap_pool: int = Field(default=200, ge=100)
    exclude_bases: list[str] = Field(default_factory=lambda: [
        "XAUT", "PAXG", "SOXLB", "SOXSB", "NVDAB", "SPCXB", "MUB", "ARTYB",
        "USD1", "U", "RLUSD", "RWUSD",
    ])
    exclude_base_regex: str = ""
    min_history_days: int = Field(default=180, ge=180, le=999)
    max_positions: int = Field(default=10, ge=1, le=10)
    slot_pct: float = Field(default=10.0, gt=0, le=100)
    cost_bps: float = Field(default=10.0, ge=0, lt=10000)
    run_after_utc: str = Field(default="00:05", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    retry_minutes: int = Field(default=30, ge=1)
    max_attempts_per_day: int = Field(default=6, ge=1)
    missing_data_exit_days: int = Field(default=3, ge=1)
    drawdown_pause_pct: float = Field(default=20.0, gt=0)
    underperform_pause_pts: float = Field(default=5.0, ge=0)
    underperform_after_days: int = Field(default=182, ge=1)

    @field_validator("coins")
    @classmethod
    def normalize_coins(cls, values: list[str]) -> list[str]:
        coins = list(dict.fromkeys(value.strip().upper() for value in values))
        if any(not re.fullmatch(r"[A-Z0-9]+", coin) for coin in coins):
            raise ValueError("coins must contain coin base symbols such as BTC or ETH")
        if len(coins) > 10:
            raise ValueError("coins must contain at most 10 distinct symbols")
        return coins

    @model_validator(mode="after")
    def validate_allocation(self) -> "CryptoSwingConfig":
        if self.coins:
            if "max_positions" not in self.model_fields_set:
                self.max_positions = len(self.coins)
            if "slot_pct" not in self.model_fields_set:
                self.slot_pct = 100 / len(self.coins)
        cap = (100 if len(self.coins) == 1 else 50) if self.coins else 10
        if self.slot_pct > cap:
            raise ValueError(f"slot_pct must not exceed {cap} in this coin-list mode")
        if self.slot_pct * self.max_positions > 100 + 1e-9:
            raise ValueError("slot_pct times max_positions must not exceed 100")
        return self

    @field_validator("exclude_bases")
    @classmethod
    def normalize_exclude_bases(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip().upper() for value in values))

    @field_validator("exclude_base_regex")
    @classmethod
    def validate_exclude_base_regex(cls, value: str) -> str:
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"Invalid exclude_base_regex: {exc}") from exc
        return value


class OperatorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    enabled: bool = False
    run_time: str = Field(default="07:30", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    model: str = Field(default="claude-sonnet-5-5", min_length=1)
    effort: str = "medium"
    daily_spend_cap_usd: float = Field(default=1.5, ge=0)
    input_usd_per_mtok: float = Field(default=3.0, ge=0)
    output_usd_per_mtok: float = Field(default=15.0, ge=0)
    max_note_chars: int = Field(default=700, ge=1, le=4000)


class V2Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    fractional_shares: bool = True
    quote_timeout_seconds: float = Field(default=3.0, gt=0, le=3, allow_inf_nan=False)
    hold_share_pct: float = 60.0
    hunt_share_pct: float = 25.0
    crypto_share_pct: float = 15.0
    flatten_legacy_on_launch: bool = True
    live_confirmed: bool = Field(
        default=False, description="Set by the owner's explicit go-live decision",
    )
    sec_user_agent: str = "mrmrktkt/2.0"
    sec_cik_fallbacks: dict[str, int] = {"XOM": 34088}
    hold: HoldSleeveConfig = HoldSleeveConfig()
    hunt: HuntSleeveConfig = HuntSleeveConfig()
    crypto_swing: CryptoSwingConfig = CryptoSwingConfig()
    operator: OperatorConfig = OperatorConfig()

    @model_validator(mode="after")
    def shares_must_sum_to_100(self) -> "V2Config":
        shares = (self.hold_share_pct, self.hunt_share_pct, self.crypto_share_pct)
        # Decimal preserves the inclusive 0.01 boundary for configured percentages.
        values = [Decimal(str(share)) for share in shares]
        if any(not value.is_finite() for value in values):
            raise ValueError("v2 sleeve shares must be finite and sum to 100")
        if abs(sum(values) - Decimal(100)) > Decimal("0.01"):
            raise ValueError("v2 sleeve shares must sum to 100 (tolerance 0.01)")
        return self


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    execution: ExecutionConfig = ExecutionConfig()
    risk: RiskConfig = RiskConfig()
    options: OptionsConfig = OptionsConfig()
    analysis: AnalysisConfig = AnalysisConfig()
    broker: BrokerConfig = BrokerConfig()
    universe: UniverseConfig = UniverseConfig()
    scanner: ScannerConfig = ScannerConfig()
    dashboard: DashboardConfig = DashboardConfig()
    telegram: TelegramConfig = TelegramConfig()
    slack: SlackConfig = SlackConfig()
    timeframe: TimeframeConfig = TimeframeConfig()
    ollama: OllamaConfig = OllamaConfig()
    crypto: CryptoConfig = CryptoConfig()
    v2: V2Config = V2Config()

    @property
    def account_type(self) -> Literal["paper", "live"]:
        """Account identity follows the broker endpoint, never the execution label."""
        return "paper" if self.broker.alpaca_paper else "live"


def load_config(path: Path) -> AppConfig:
    """Load config from YAML file. Missing file or keys use defaults.

    Raises a clear error if the YAML contains unrecognized keys (typos like
    ``rist:`` instead of ``risk:``) thanks to ``extra="forbid"`` on AppConfig.
    """
    if path.exists():
        raw = yaml.safe_load(path.read_text()) or {}
        logger.info("Loaded config from %s", path)
    else:
        raw = {}
        logger.warning("Config file not found at %s, using defaults", path)
    try:
        return AppConfig(**raw)
    except ValidationError as exc:
        logger.error(
            "Config validation failed for %s — check for typos or unknown keys:\n%s",
            path,
            exc,
        )
        raise
