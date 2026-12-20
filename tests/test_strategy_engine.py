"""Tests for StrategyEngine -- the full signal orchestration pipeline."""
import pytest
from datetime import datetime, timezone, timedelta

from mrmrktkt.core.config import RiskConfig, OptionsConfig
from mrmrktkt.analysis.scorer import AnalysisResult
from mrmrktkt.analysis.regime import MarketRegime, RegimeLabel
from mrmrktkt.analysis.technical import TechnicalScore
from mrmrktkt.screening.halal import ScreeningResult
from mrmrktkt.strategy.signals import Action, Instrument, SignalStrength, TradeSignal
from mrmrktkt.strategy.risk import PortfolioState
from mrmrktkt.strategy.engine import StrategyEngine


def _make_result(
    score: float,
    symbol: str = "AAPL",
) -> AnalysisResult:
    return AnalysisResult(
        symbol=symbol,
        final_score=score,
        technical_score=score,
        fundamental_score=0.0,
        sentiment_score=0.0,
        ml_score=0.0,
        regime=MarketRegime(label=RegimeLabel.TRENDING_UP, score=0.5),
    )


def _halal_pass(symbol: str = "AAPL") -> ScreeningResult:
    return ScreeningResult(symbol=symbol, is_compliant=True)


def _halal_fail(symbol: str = "AAPL") -> ScreeningResult:
    return ScreeningResult(
        symbol=symbol, is_compliant=False,
        failure_reasons=["Haram sector: Financial Services"],
    )


def _portfolio_healthy() -> PortfolioState:
    return PortfolioState(
        open_positions=3,
        total_capital=100_000.0,
        deployed_capital=30_000.0,
        options_capital=5_000.0,
        sector_exposures={"Technology": 10.0},
        daily_pnl_pct=-0.5,
    )


def _technical_with_atr(atr: float = 2.50) -> TechnicalScore:
    return TechnicalScore(atr=atr, score=0.6)


def _make_engine(
    options_enabled: bool = False,
    compliance_level: str = "conservative",
) -> StrategyEngine:
    return StrategyEngine(
        risk_config=RiskConfig(),
        options_config=OptionsConfig(
            enabled=options_enabled,
            compliance_level=compliance_level,
        ),
    )


def test_strong_buy_generates_signal():
    """Score of +0.85 -> generates a BUY signal for stock."""
    engine = _make_engine()
    result = _make_result(0.85)
    technical = _technical_with_atr(2.50)
    signal = engine.evaluate(
        result=result,
        screening=_halal_pass(),
        technical=technical,
        portfolio=_portfolio_healthy(),
        current_price=195.0,
    )
    assert signal is not None
    assert signal.action == Action.BUY
    assert signal.symbol == "AAPL"
    assert signal.conviction > 0
    assert signal.stop_loss < signal.entry_price
    assert signal.take_profit > signal.entry_price


def test_hold_score_returns_none():
    """Score of +0.10 -> HOLD (below buy threshold of 0.12) -> no signal generated."""
    engine = _make_engine()
    result = _make_result(0.10)
    signal = engine.evaluate(
        result=result,
        screening=_halal_pass(),
        technical=_technical_with_atr(),
        portfolio=_portfolio_healthy(),
        current_price=195.0,
    )
    assert signal is None


def test_sell_generates_signal_for_held_position():
    """Score of -0.55 with held position -> generates SELL signal."""
    engine = _make_engine()
    result = _make_result(-0.55)
    signal = engine.evaluate(
        result=result,
        screening=_halal_pass(),
        technical=_technical_with_atr(),
        portfolio=_portfolio_healthy(),
        current_price=195.0,
        has_position=True,
    )
    assert signal is not None
    assert signal.action == Action.SELL


def test_sell_without_position_no_signal():
    """Score of -0.55 with no position and options disabled -> no signal."""
    engine = _make_engine(options_enabled=False)
    result = _make_result(-0.55)
    signal = engine.evaluate(
        result=result,
        screening=_halal_pass(),
        technical=_technical_with_atr(),
        portfolio=_portfolio_healthy(),
        current_price=195.0,
        has_position=False,
    )
    assert signal is None


def test_halal_fail_blocks_signal():
    """Non-compliant stock -> no signal regardless of score."""
    engine = _make_engine()
    result = _make_result(0.90)
    signal = engine.evaluate(
        result=result,
        screening=_halal_fail(),
        technical=_technical_with_atr(),
        portfolio=_portfolio_healthy(),
        current_price=195.0,
    )
    assert signal is None


def test_risk_check_blocks_signal():
    """Portfolio at max positions -> no signal."""
    engine = _make_engine()
    result = _make_result(0.85)
    portfolio = PortfolioState(
        open_positions=50,
        total_capital=100_000.0,
        deployed_capital=80_000.0,
        options_capital=0.0,
        sector_exposures={},
        daily_pnl_pct=0.0,
    )
    signal = engine.evaluate(
        result=result,
        screening=_halal_pass(),
        technical=_technical_with_atr(),
        portfolio=portfolio,
        current_price=195.0,
    )
    assert signal is None


def test_options_enabled_generates_options_signal():
    """With options enabled, bullish signal can generate options trade."""
    engine = _make_engine(options_enabled=True, compliance_level="full")
    result = _make_result(0.85)
    signal = engine.evaluate(
        result=result,
        screening=_halal_pass(),
        technical=_technical_with_atr(),
        portfolio=_portfolio_healthy(),
        current_price=195.0,
        iv_rank=20.0,
        confidence=0.8,
    )
    assert signal is not None
    assert signal.action == Action.BUY
    # With options enabled, may be stock or options
    assert signal.instrument in (
        Instrument.STOCK, Instrument.CALL, Instrument.SPREAD,
        Instrument.CASH_SECURED_PUT,
    )


def test_cooldown_blocks_repeat_signal():
    """After recent trade on a symbol, cooldown blocks new signal."""
    engine = _make_engine()
    # Record a recent trade
    engine.record_trade("AAPL", datetime.now(timezone.utc))
    result = _make_result(0.85, symbol="AAPL")
    signal = engine.evaluate(
        result=result,
        screening=_halal_pass("AAPL"),
        technical=_technical_with_atr(),
        portfolio=_portfolio_healthy(),
        current_price=195.0,
    )
    assert signal is None  # cooldown active


def test_cooldown_expires():
    """After cooldown period, new signals are allowed."""
    engine = _make_engine()
    # Record a trade 2 hours ago (default cooldown is 1 hour)
    old_time = datetime.now(timezone.utc) - timedelta(hours=2)
    engine.record_trade("AAPL", old_time)
    result = _make_result(0.85, symbol="AAPL")
    signal = engine.evaluate(
        result=result,
        screening=_halal_pass("AAPL"),
        technical=_technical_with_atr(),
        portfolio=_portfolio_healthy(),
        current_price=195.0,
    )
    assert signal is not None


def test_conflict_resolution_highest_conviction():
    """When multiple results exist, highest conviction wins."""
    engine = _make_engine()
    results = [
        _make_result(0.50, symbol="AAPL"),  # Buy, conviction ~0.50
        _make_result(0.85, symbol="AAPL"),  # Strong Buy, conviction ~0.85
    ]
    signals = []
    for r in results:
        s = engine.evaluate(
            result=r,
            screening=_halal_pass("AAPL"),
            technical=_technical_with_atr(),
            portfolio=_portfolio_healthy(),
            current_price=195.0,
        )
        if s:
            signals.append(s)

    # The engine should produce signals for both evaluations
    # Conflict resolution is applied when selecting which to execute
    top = engine.resolve_conflicts(signals)
    assert len(top) >= 1
    assert top[0].conviction >= 0.85


def test_zero_atr_skips_signal():
    """If ATR is None or zero, cannot calculate SL/TP -> skip."""
    engine = _make_engine()
    result = _make_result(0.85)
    technical = TechnicalScore(atr=None, score=0.6)
    signal = engine.evaluate(
        result=result,
        screening=_halal_pass(),
        technical=technical,
        portfolio=_portfolio_healthy(),
        current_price=195.0,
    )
    assert signal is None


class TestOptionsStrategy:
    """Test options strategy selection through the strategy engine."""

    def test_covered_call_with_position_high_iv(self):
        """Covered call selected when holding position + bullish + high IV."""
        from mrmrktkt.strategy.options import select_strategy
        from mrmrktkt.strategy.signals import SignalStrength, Instrument

        result = select_strategy(
            strength=SignalStrength.BUY,
            iv_rank=60.0,
            confidence=0.7,
            days_to_earnings=30,
            has_position=True,
        )
        assert result is not None
        assert result.strategy_name == "covered_call"
        assert result.instrument == Instrument.COVERED_CALL

    def test_protective_put_with_position_bearish(self):
        """Protective put selected when holding position + bearish signal."""
        from mrmrktkt.strategy.options import select_strategy
        from mrmrktkt.strategy.signals import SignalStrength, Instrument

        result = select_strategy(
            strength=SignalStrength.SELL,
            iv_rank=25.0,
            confidence=0.7,
            days_to_earnings=30,
            has_position=True,
        )
        assert result is not None
        assert result.strategy_name == "protective_put"

    def test_no_options_without_position_conservative(self):
        """Without a position, conservative strategies shouldn't trigger covered/protective."""
        from mrmrktkt.strategy.options import select_strategy
        from mrmrktkt.strategy.signals import SignalStrength

        # BUY + high IV without position should go to CSP (not covered_call)
        result = select_strategy(
            strength=SignalStrength.BUY,
            iv_rank=60.0,
            confidence=0.7,
            has_position=False,
        )
        assert result is not None
        assert result.strategy_name == "cash_secured_put"  # not covered_call

    def test_earnings_blackout_blocks_options(self):
        """No options within 3 days of earnings."""
        from mrmrktkt.strategy.options import select_strategy
        from mrmrktkt.strategy.signals import SignalStrength

        result = select_strategy(
            strength=SignalStrength.STRONG_BUY,
            iv_rank=60.0,
            confidence=0.8,
            days_to_earnings=2,
            has_position=True,
        )
        assert result is None

    def test_hold_high_iv_with_position_covered_call(self):
        """HOLD + high IV + position -> covered call."""
        from mrmrktkt.strategy.options import select_strategy
        from mrmrktkt.strategy.signals import SignalStrength, Instrument

        result = select_strategy(
            strength=SignalStrength.HOLD,
            iv_rank=55.0,
            confidence=0.5,
            has_position=True,
        )
        assert result is not None
        assert result.strategy_name == "covered_call"
        assert result.instrument == Instrument.COVERED_CALL

    def test_strong_sell_with_position_protective_put(self):
        """STRONG_SELL + position -> protective put."""
        from mrmrktkt.strategy.options import select_strategy
        from mrmrktkt.strategy.signals import SignalStrength

        result = select_strategy(
            strength=SignalStrength.STRONG_SELL,
            iv_rank=25.0,
            confidence=0.8,
            has_position=True,
        )
        assert result is not None
        assert result.strategy_name == "protective_put"


class TestBrokerRouting:
    """Test OrderManager broker routing for options."""

    def test_stock_routes_to_stock_broker(self):
        """Stock instrument should route to the default broker."""
        from mrmrktkt.execution.manager import OrderManager
        from mrmrktkt.strategy.signals import TradeSignal, Action, Instrument
        from unittest.mock import MagicMock
        from mrmrktkt.core.config import ExecutionConfig, RiskConfig

        stock_broker = MagicMock()
        options_broker = MagicMock()

        mgr = OrderManager(
            broker=stock_broker,
            event_bus=MagicMock(),
            execution_config=ExecutionConfig(),
            risk_config=RiskConfig(),
            options_broker=options_broker,
        )

        signal = TradeSignal(
            symbol="AAPL", action=Action.BUY, instrument=Instrument.STOCK,
            conviction=0.8, entry_price=200.0, stop_loss=190.0,
            take_profit=220.0, position_size=10, reason="test",
        )
        assert mgr._get_broker(signal) is stock_broker

    def test_call_routes_to_options_broker(self):
        """CALL instrument should route to the options broker."""
        from mrmrktkt.execution.manager import OrderManager
        from mrmrktkt.strategy.signals import TradeSignal, Action, Instrument
        from unittest.mock import MagicMock
        from mrmrktkt.core.config import ExecutionConfig, RiskConfig

        stock_broker = MagicMock()
        options_broker = MagicMock()

        mgr = OrderManager(
            broker=stock_broker,
            event_bus=MagicMock(),
            execution_config=ExecutionConfig(),
            risk_config=RiskConfig(),
            options_broker=options_broker,
        )

        signal = TradeSignal(
            symbol="AAPL260417C00200000", action=Action.BUY,
            instrument=Instrument.CALL, conviction=0.8, entry_price=5.0,
            stop_loss=0, take_profit=0, position_size=2, reason="test",
        )
        assert mgr._get_broker(signal) is options_broker

    def test_options_without_options_broker_falls_back(self):
        """If no options broker set, options signals route to default broker."""
        from mrmrktkt.execution.manager import OrderManager
        from mrmrktkt.strategy.signals import TradeSignal, Action, Instrument
        from unittest.mock import MagicMock
        from mrmrktkt.core.config import ExecutionConfig, RiskConfig

        stock_broker = MagicMock()

        mgr = OrderManager(
            broker=stock_broker,
            event_bus=MagicMock(),
            execution_config=ExecutionConfig(),
            risk_config=RiskConfig(),
            # No options_broker
        )

        signal = TradeSignal(
            symbol="AAPL260417C00200000", action=Action.BUY,
            instrument=Instrument.CALL, conviction=0.8, entry_price=5.0,
            stop_loss=0, take_profit=0, position_size=2, reason="test",
        )
        assert mgr._get_broker(signal) is stock_broker
