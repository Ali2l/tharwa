from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, validates


class Base(DeclarativeBase):
    pass


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _normalize_instrument_type(value):
    if value is None:
        return None
    return str(value).upper()


class Trade(Base):
    __tablename__ = "trades"
    id = Column(Integer, primary_key=True)
    symbol = Column(String, nullable=False, index=True)
    instrument_type = Column(String, nullable=False)  # STOCK, CALL, PUT, SPREAD
    action = Column(String, nullable=False)  # BUY, SELL
    quantity = Column(Float, nullable=False)
    entry_price = Column(Float)
    exit_price = Column(Float)
    stop_loss = Column(Float)
    take_profit = Column(Float)
    entry_time = Column(DateTime, default=_utcnow)
    exit_time = Column(DateTime)
    status = Column(String, nullable=False)  # open, closed, cancelled
    strategy_name = Column(String)
    conviction_score = Column(Float)
    score = Column(Float)  # signed final analysis score (preserves direction)
    hold_duration = Column(String)
    pnl_dollars = Column(Float)
    pnl_percent = Column(Float)
    exit_type = Column(String, nullable=True)  # 'sl_hit', 'tp_hit', 'signal', None=unknown
    fees = Column(Float)
    entry_reason = Column(Text)
    exit_reason = Column(Text)
    analysis_snapshot_id = Column(Integer)

    @validates("instrument_type")
    def _uc_instrument_type(self, key, value):
        return _normalize_instrument_type(value)


class Signal(Base):
    __tablename__ = "signals"
    id = Column(Integer, primary_key=True)
    symbol = Column(String, nullable=False, index=True)
    action = Column(String, nullable=False)
    instrument_type = Column(String)
    score = Column(Float)
    technical_score = Column(Float)
    fundamental_score = Column(Float)
    sentiment_score = Column(Float)
    ml_score = Column(Float)
    strategy_name = Column(String)
    acted_on = Column(Boolean, default=False)
    skip_reason = Column(Text)
    created_at = Column(DateTime, default=_utcnow)

    @validates("instrument_type")
    def _uc_instrument_type(self, key, value):
        return _normalize_instrument_type(value)


class AnalysisSnapshot(Base):
    __tablename__ = "analysis_snapshots"
    id = Column(Integer, primary_key=True)
    symbol = Column(String, nullable=False, index=True)
    timestamp = Column(DateTime, default=_utcnow)
    rsi = Column(Float)
    macd = Column(Float)
    mfi = Column(Float)
    obv = Column(Float)
    cmf = Column(Float)
    vwap = Column(Float)
    atr = Column(Float)
    bollinger_position = Column(Float)
    sma_20 = Column(Float)
    sma_50 = Column(Float)
    sma_200 = Column(Float)
    iv_rank = Column(Float)
    iv_percentile = Column(Float)
    regime_score = Column(Float)
    regime_label = Column(String)
    days_to_earnings = Column(Integer)
    sector = Column(String)
    sub_industry = Column(String)
    pe_ratio = Column(Float)
    revenue_growth = Column(Float)
    eps_surprise = Column(Float)
    debt_equity = Column(Float)
    analyst_rating = Column(String)
    insider_activity = Column(String)
    news_sentiment = Column(Float)
    social_sentiment = Column(Float)
    ml_prediction = Column(Float)
    final_score = Column(Float)
    close_price = Column(Float)
    volume_sma_20 = Column(Float, nullable=True)  # 20-period volume SMA for OBV normalization
    sentiment_velocity = Column(Float, nullable=True)  # diff of current vs previous news sentiment
    corr_vix_20d = Column(Float, nullable=True)  # 20-day correlation with VIX
    corr_btc_20d = Column(Float, nullable=True)  # 20-day correlation with BTC
    asset_class = Column(String, default="stock")  # "stock" or "crypto"
    raw_data_json = Column(JSON)


class HalalScreening(Base):
    __tablename__ = "halal_screening"
    id = Column(Integer, primary_key=True)
    symbol = Column(String, nullable=False, index=True)
    screened_at = Column(DateTime, default=_utcnow)
    is_compliant = Column(Boolean, nullable=False)
    debt_ratio = Column(Float)
    interest_income_ratio = Column(Float)
    receivables_ratio = Column(Float)
    cash_securities_ratio = Column(Float)
    haram_revenue_pct = Column(Float)
    sector_flag = Column(String)
    purification_ratio = Column(Float)


class EventRecord(Base):
    __tablename__ = "events"
    id = Column(Integer, primary_key=True)
    source = Column(String, nullable=False)
    headline = Column(Text)
    content_snippet = Column(Text)
    symbols_mentioned = Column(JSON)
    sentiment_score = Column(Float)
    impact_level = Column(String)
    event_type = Column(String)
    acted_on = Column(Boolean, default=False)
    created_at = Column(DateTime, default=_utcnow)


class Position(Base):
    __tablename__ = "positions"
    id = Column(Integer, primary_key=True)
    trade_id = Column(Integer)
    symbol = Column(String, nullable=False, index=True)
    instrument_type = Column(String, nullable=False)
    quantity = Column(Float, nullable=False)
    entry_price = Column(Float, nullable=False)
    current_price = Column(Float)
    stop_loss = Column(Float)
    take_profit = Column(Float)
    unrealized_pnl = Column(Float)
    status = Column(String, nullable=False)
    opened_at = Column(DateTime, default=_utcnow)
    last_updated = Column(DateTime, default=_utcnow, onupdate=_utcnow)

    @validates("instrument_type")
    def _uc_instrument_type(self, key, value):
        return _normalize_instrument_type(value)


class DailyPerformance(Base):
    __tablename__ = "daily_performance"
    id = Column(Integer, primary_key=True)
    date = Column(String, nullable=False, unique=True)
    starting_balance = Column(Float)
    ending_balance = Column(Float)
    total_pnl = Column(Float)
    trade_count = Column(Integer)
    win_count = Column(Integer)
    loss_count = Column(Integer)
    win_rate = Column(Float)
    best_trade = Column(Float)
    worst_trade = Column(Float)
    fees_total = Column(Float)


class OhlcvCandle(Base):
    __tablename__ = "ohlcv_candles"
    __table_args__ = (
        UniqueConstraint('symbol', 'timeframe', 'timestamp', name='uq_candle_symbol_tf_ts'),
    )
    id = Column(Integer, primary_key=True)
    symbol = Column(String, nullable=False, index=True)
    timeframe = Column(String, nullable=False)  # 1m, 5m, 1d
    timestamp = Column(DateTime, nullable=False)
    open = Column(Float)
    high = Column(Float)
    low = Column(Float)
    close = Column(Float)
    volume = Column(Float)


class ApiCall(Base):
    __tablename__ = "api_calls"
    id = Column(Integer, primary_key=True)
    service = Column(String, nullable=False)
    endpoint = Column(String)
    status_code = Column(Integer)
    latency_ms = Column(Float)
    created_at = Column(DateTime, default=_utcnow)


class AiDecision(Base):
    __tablename__ = "ai_decisions"
    id = Column(Integer, primary_key=True)
    symbol = Column(String, nullable=False, index=True)
    signal_id = Column(Integer)
    decision = Column(String)
    reasoning_text = Column(Text)
    factors_json = Column(JSON)
    created_at = Column(DateTime, default=_utcnow)


class ConfigChange(Base):
    __tablename__ = "config_changes"
    id = Column(Integer, primary_key=True)
    setting_key = Column(String, nullable=False)
    old_value = Column(Text)
    new_value = Column(Text)
    changed_at = Column(DateTime, default=_utcnow)


class PerformanceSnapshot(Base):
    __tablename__ = "performance_snapshots"
    id = Column(Integer, primary_key=True)
    period_type = Column(String, nullable=False)  # hourly, daily, weekly, monthly
    period_start = Column(DateTime)
    period_end = Column(DateTime)
    starting_balance = Column(Float)
    ending_balance = Column(Float)
    pnl = Column(Float)
    trade_count = Column(Integer)
    win_rate = Column(Float)
    best_trade_id = Column(Integer)
    worst_trade_id = Column(Integer)
    fees = Column(Float)
    details_json = Column(JSON)


class SystemLog(Base):
    __tablename__ = "system_log"
    id = Column(Integer, primary_key=True)
    level = Column(String, nullable=False)
    component = Column(String)
    message = Column(Text, nullable=False)
    details_json = Column(JSON)
    created_at = Column(DateTime, default=_utcnow)


class IVHistory(Base):
    """Daily ATM implied volatility snapshots for IV Rank/Percentile computation."""
    __tablename__ = "iv_history"
    __table_args__ = (
        UniqueConstraint("symbol", "date", name="uq_iv_history_symbol_date"),
    )
    id = Column(Integer, primary_key=True)
    symbol = Column(String, nullable=False, index=True)
    date = Column(String, nullable=False)  # YYYY-MM-DD string for SQLite compatibility
    atm_iv = Column(Float, nullable=False)
    created_at = Column(DateTime, default=_utcnow)


class Sleeve(Base):
    __tablename__ = "sleeves"
    name = Column(String, primary_key=True)
    budget = Column(Float, nullable=False)
    cash = Column(Float, nullable=False)
    state = Column(String, nullable=False, default="active")
    state_reason = Column(Text, nullable=False, default="")
    peak_value = Column(Float, nullable=False)
    started_at = Column(DateTime, nullable=False, default=_utcnow)


class SleevePosition(Base):
    __tablename__ = "sleeve_positions"
    __table_args__ = (
        UniqueConstraint("sleeve", "symbol", name="uq_sleeve_position"),
    )
    sleeve = Column(String, primary_key=True)
    symbol = Column(String, primary_key=True)
    quantity = Column(Float, nullable=False)
    avg_cost = Column(Float, nullable=False)


class SleeveTransaction(Base):
    __tablename__ = "sleeve_transactions"
    id = Column(Integer, primary_key=True)
    sleeve = Column(String, nullable=False, index=True)
    symbol = Column(String, nullable=False)
    side = Column(String, nullable=False)
    quantity = Column(Float, nullable=False)
    price = Column(Float, nullable=False)
    fees = Column(Float, nullable=False)
    client_order_id = Column(String, index=True)
    filled_qty_total = Column(Float, nullable=False)
    at = Column(DateTime, nullable=False, default=_utcnow)
    note = Column(Text, nullable=False, default="")


class SleeveDaily(Base):
    __tablename__ = "sleeve_daily"
    __table_args__ = (
        UniqueConstraint("sleeve", "date", name="uq_sleeve_daily"),
    )
    sleeve = Column(String, primary_key=True)
    date = Column(String, primary_key=True)  # YYYY-MM-DD
    value = Column(Float, nullable=False)
    cash = Column(Float, nullable=False)
    benchmark_index = Column(Float, nullable=False)
    btc_index = Column(Float, nullable=True)


class Thesis(Base):
    __tablename__ = "theses"
    id = Column(Integer, primary_key=True)
    proposal = Column(JSON, nullable=False)
    run_id = Column(Integer, index=True)
    status = Column(String, nullable=False, index=True)
    active_scenario = Column(String)
    opened_at = Column(DateTime)
    closed_at = Column(DateTime)
    renewed_until_day = Column(Integer)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)
    score = Column(JSON)


class ThesisEvent(Base):
    __tablename__ = "thesis_events"
    id = Column(Integer, primary_key=True)
    thesis_id = Column(Integer, nullable=False, index=True)
    kind = Column(String, nullable=False)
    detail = Column(JSON, nullable=False)
    at = Column(DateTime, nullable=False)


class JudgeRun(Base):
    __tablename__ = "judge_runs"
    id = Column(Integer, primary_key=True)
    at = Column(DateTime, nullable=False, index=True)
    ok = Column(Boolean, nullable=False)
    cost_usd = Column(Float, nullable=False)
    usage = Column(JSON, nullable=False)
    error = Column(Text)
    brief = Column(Text, nullable=True)


class NotificationDelivery(Base):
    """Durable delivery keys, including progress through multipart messages."""
    __tablename__ = "notification_deliveries"
    key = Column(String, primary_key=True)
    state = Column(String, nullable=False)
    payload = Column(JSON, nullable=False)


class NotificationProblem(Base):
    """One current or most recently resolved episode for each problem key."""
    __tablename__ = "notification_problems"
    key = Column(String, primary_key=True)
    payload = Column(JSON, nullable=False)


class NotificationState(Base):
    """Clock, shutdown, reminder and summary-note state without schema migrations."""
    __tablename__ = "notification_state"
    key = Column(String, primary_key=True)
    payload = Column(JSON, nullable=False)


class MorningSnapshot(Base):
    __tablename__ = "morning_snapshots"
    date = Column(String, primary_key=True)
    payload = Column(JSON, nullable=False)


class OwnerRequest(Base):
    """An action only the owner can complete; keys identify open episodes."""
    __tablename__ = "owner_requests"
    id = Column(Integer, primary_key=True)
    key = Column(String(200), unique=True, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utcnow, index=True)
    source = Column(String, nullable=False, default="operator")
    urgency = Column(String, nullable=False, default="normal")
    title = Column(String(80), nullable=False)
    detail = Column(Text, nullable=False)
    steps = Column(JSON, nullable=False, default=list)
    status = Column(String, nullable=False, default="open", index=True)
    done_at = Column(DateTime)
    done_via = Column(String)
    announced_at = Column(DateTime)


class Decision(Base):
    __tablename__ = "decisions"
    id = Column(Integer, primary_key=True)
    at = Column(DateTime, nullable=False, default=_utcnow, index=True)
    area = Column(String, nullable=False)
    title = Column(String(100), nullable=False)
    what = Column(Text, nullable=False)
    why = Column(Text, nullable=False)
    evidence = Column(Text, nullable=False, default="")
    author = Column(String(80), nullable=False, default="operator")


class OperatorNote(Base):
    __tablename__ = "operator_notes"
    day = Column(String(10), primary_key=True)
    written_at = Column(DateTime, nullable=False, default=_utcnow)
    text = Column(Text, nullable=False)


class ReadinessItem(Base):
    """Owner-maintained facts; computed readiness gates are never persisted."""
    __tablename__ = "readiness_items"
    __table_args__ = (
        CheckConstraint("grp IN ('machine', 'strategies', 'evidence', 'owner')"),
        CheckConstraint("state IN ('done', 'not_yet', 'attention')"),
        CheckConstraint("source = 'manual'"),
    )
    key = Column(String(200), primary_key=True)
    grp = Column(String, nullable=False)
    title = Column(String(100), nullable=False)
    state = Column(String, nullable=False)
    detail = Column(Text, nullable=False, default="")
    sort = Column(Integer, nullable=False, default=0)
    source = Column(String, nullable=False, default="manual")
    updated_at = Column(DateTime, nullable=False, default=_utcnow)
