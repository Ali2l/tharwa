"""Strategy engine: orchestrates the full signal flow.

Pipeline:
  AnalysisResult -> score threshold -> halal gate -> cooldown check
  -> ATR validation -> SL/TP calculation -> options strategy (if enabled)
  -> portfolio risk checks -> TradeSignal

Also handles conflict resolution (highest conviction wins)
and cooldown period after closing a position.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta

from mrmrktkt.core.config import RiskConfig, OptionsConfig
from mrmrktkt.analysis.scorer import AnalysisResult
from mrmrktkt.analysis.technical import TechnicalScore
from mrmrktkt.screening.halal import HalalScreener, ScreeningResult
from mrmrktkt.strategy.signals import (
    Action,
    Instrument,
    SignalStrength,
    TradeSignal,
    signal_from_score,
)
from mrmrktkt.strategy.options import select_strategy, OptionsStrategyResult
from mrmrktkt.strategy.risk import (
    PositionSizer,
    PortfolioState,
    RiskCheck,
    calculate_stop_loss,
    calculate_take_profit,
    check_portfolio_risk,
)

logger = logging.getLogger(__name__)

# Default cooldown after closing a position (configurable)
_DEFAULT_COOLDOWN = timedelta(hours=1)

# Default ATR multiplier for SL distance
_ATR_SL_MULTIPLIER = 2.0

# Default reward-to-risk ratio
_REWARD_RATIO = 2.0


class StrategyEngine:
    """Orchestrates the full signal generation flow.

    Takes an AnalysisResult and runs it through:
    1. Score threshold -> SignalStrength
    2. Halal compliance gate
    3. Cooldown check
    4. ATR validation and SL/TP calculation
    5. Options strategy selection (if enabled)
    6. Portfolio risk checks
    7. TradeSignal output (or None if filtered)
    """

    def __init__(
        self,
        risk_config: RiskConfig,
        options_config: OptionsConfig,
        cooldown: timedelta = _DEFAULT_COOLDOWN,
        atr_sl_multiplier: float = _ATR_SL_MULTIPLIER,
        reward_ratio: float = _REWARD_RATIO,
    ) -> None:
        self._risk_config = risk_config
        self._options_config = options_config
        self._cooldown = cooldown
        self._atr_multiplier = atr_sl_multiplier
        self._reward_ratio = reward_ratio
        self._sizer = PositionSizer(
            risk_pct=risk_config.risk_per_trade_pct,
            max_position_pct=risk_config.max_position_pct,
            max_position_value=risk_config.max_position_value,
        )
        self._recent_trades: dict[str, datetime] = {}

    def evaluate(
        self,
        result: AnalysisResult,
        screening: ScreeningResult,
        technical: TechnicalScore,
        portfolio: PortfolioState,
        current_price: float,
        has_position: bool = False,
        iv_rank: float | None = None,
        confidence: float = 0.5,
        days_to_earnings: int | None = None,
        sector: str = "Unknown",
        instrument: Instrument = Instrument.STOCK,
        ml_volatility: float | None = None,
    ) -> TradeSignal | None:
        """Evaluate an AnalysisResult and generate a TradeSignal or None.

        Args:
            result: Combined analysis result with final_score.
            screening: Halal screening result for this symbol.
            technical: TechnicalScore (need ATR for sizing).
            portfolio: Current portfolio state for risk checks.
            current_price: Current market price for SL/TP calculation.
            has_position: True if we already hold this symbol.
            iv_rank: IV Rank (0-100) for options strategy selection.
            confidence: Model confidence (0.0-1.0).
            days_to_earnings: Days until next earnings, or None.
            sector: Stock sector for portfolio concentration check.
            instrument: Instrument type (STOCK or SPOT for crypto).
            ml_volatility: ML-predicted volatility (expected daily %
                move, typically 0.0-0.05). When provided, SL/TP
                distances are widened or tightened proportionally.
                ``None`` means no ML volatility data (default, backward
                compatible).
        """
        symbol = result.symbol

        # Step 1: Score threshold -> SignalStrength
        strength = signal_from_score(result)

        if strength == SignalStrength.HOLD and not has_position:
            logger.debug("%s: HOLD signal, no action", symbol)
            return None

        # Step 2: Determine action
        if strength in (SignalStrength.SELL, SignalStrength.STRONG_SELL):
            if has_position:
                action = Action.SELL
            elif self._options_config.enabled:
                # Bearish without position -> options (puts/spreads) if enabled
                action = Action.BUY  # buying puts is a BUY action
            else:
                logger.debug(
                    "%s: bearish signal but no position and options disabled",
                    symbol,
                )
                return None
        else:
            action = Action.BUY

        # Step 2b: Block buying when already holding (prevents stacking)
        if action == Action.BUY and has_position:
            logger.debug("%s: already holding position, skipping BUY", symbol)
            return None

        # Step 3: Halal gate blocks new exposure, never ordinary exits.
        if action == Action.BUY and not screening.is_compliant:
            logger.info(
                "%s: halal screening failed: %s",
                symbol,
                screening.failure_reasons,
            )
            return None

        # Step 4: Cooldown check
        if symbol in self._recent_trades:
            last_trade = self._recent_trades[symbol]
            if datetime.now(timezone.utc) - last_trade < self._cooldown:
                logger.info(
                    "%s: cooldown active (last trade %s)", symbol, last_trade
                )
                return None

        # Prune cooldown entries older than 2x cooldown to keep dict bounded
        cutoff = datetime.now(timezone.utc) - self._cooldown * 2
        self._recent_trades = {
            sym: ts for sym, ts in self._recent_trades.items()
            if ts > cutoff
        }

        # Step 5: ATR check
        atr = technical.atr
        if atr is None or atr <= 0:
            logger.warning(
                "%s: ATR unavailable, cannot calculate SL/TP", symbol
            )
            return None

        # Step 6: Calculate SL/TP and position size
        #
        # Adaptive SL/TP: two independent multipliers are combined so that
        # stop-loss and take-profit distances reflect both the ML volatility
        # forecast and signal conviction.
        #
        # -- ML volatility factor --
        # When the ML model predicts high upcoming volatility we widen stops
        # to avoid premature stop-outs; when it predicts calm conditions we
        # tighten them to lock in gains sooner.  Clamped to [0.7, 1.5].
        ml_vol_factor = 1.0
        if ml_volatility is not None and ml_volatility > 0:
            # ml_volatility is the predicted daily % move (e.g. 0.02 = 2%)
            ml_vol_factor = max(0.7, min(1.5, 0.8 + ml_volatility * 10))

        # -- Conviction-based modulation --
        # Conviction = abs(final_score), computed in Step 10.  We peek at it
        # early so we can feed it into SL/TP.  (Step 10 re-uses the same
        # formula so there is no divergence.)
        conviction = min(1.0, abs(result.final_score))

        # High conviction -> tighter SL (more confident the direction is right),
        #                     wider TP (expect a bigger move).
        # Low conviction  -> wider SL (less sure, give room),
        #                     tighter TP (take what you can).
        # At conviction=0  -> SL factor 1.15, TP factor 0.85
        # At conviction=1  -> SL factor 0.85, TP factor 1.20
        conviction_sl_factor = 1.15 - (conviction * 0.3)
        conviction_tp_factor = 0.85 + (conviction * 0.35)

        is_buy = action == Action.BUY
        if is_buy:
            sl = calculate_stop_loss(
                entry_price=current_price,
                atr=atr,
                multiplier=self._atr_multiplier,
                is_buy=True,
                volatility_factor=ml_vol_factor * conviction_sl_factor,
            )
            tp = calculate_take_profit(
                entry_price=current_price,
                atr=atr,
                multiplier=self._atr_multiplier,
                reward_ratio=self._reward_ratio,
                is_buy=True,
                volatility_factor=ml_vol_factor * conviction_tp_factor,
            )
        else:
            # SELL closes an existing long position — SL/TP are not meaningful
            # on a market sell that fully exits. The execution layer also
            # strips them (see OrderManager._build_order), but we make the
            # intent explicit here so logs/reason strings are not misleading.
            sl = 0.0
            tp = 0.0

        # Step 7: Determine instrument and options strategy
        # instrument is set from the caller's parameter (STOCK for equities, SPOT for crypto)
        strategy_name = "buy_stock" if is_buy else "sell_stock"
        triggered_by = ["technical", "fundamental", "sentiment"]

        if self._options_config.enabled and action == Action.BUY:
            opts_result = self._try_options_strategy(
                strength=strength,
                iv_rank=iv_rank,
                confidence=confidence,
                days_to_earnings=days_to_earnings,
                has_position=has_position,
            )
            if opts_result is not None:
                instrument = opts_result.instrument
                strategy_name = opts_result.strategy_name
                triggered_by.append("options_strategy")
            else:
                # Options strategy unavailable - if original intent was bearish, block the trade
                if strength in (SignalStrength.SELL, SignalStrength.STRONG_SELL):
                    logger.info(
                        "%s: bearish signal but options strategy unavailable (no IV rank)",
                        symbol,
                    )
                    return None

        # For SELL actions, keep the caller's instrument and set strategy
        if action == Action.SELL:
            strategy_name = "sell_position"

        # Step 8: Position sizing
        is_options = instrument not in (Instrument.STOCK, Instrument.SPOT)
        is_crypto = "/" in symbol  # crypto pairs use "BTC/USDT" format
        position_size = self._sizer.calculate(
            atr=atr,
            current_price=current_price,
            portfolio_equity=portfolio.total_capital,
            multiplier=self._atr_multiplier,
            is_options=is_options,
            min_quantity=0.001 if is_crypto else 1.0,
            is_crypto=is_crypto,
        )

        # Step 9: Portfolio risk checks (skip for SELL)
        if action == Action.BUY:
            trade_capital = current_price * position_size
            if is_options:
                trade_capital = current_price * position_size  # approximate

            checks = check_portfolio_risk(
                config=self._risk_config,
                state=portfolio,
                new_trade_sector=sector,
                new_trade_capital=trade_capital,
                new_is_options=is_options,
            )
            failed = [c for c in checks if not c.passed]
            if failed:
                reasons = "; ".join(c.reason for c in failed)
                logger.info(
                    "%s: risk check failed: %s", symbol, reasons
                )
                return None

        # Step 10: Conviction was already computed in Step 6 for SL/TP
        # modulation.  Re-used here unchanged:
        #   conviction = min(1.0, abs(result.final_score))

        # Build reason
        sl_tp_part = (
            f"SL={sl:.2f}, TP={tp:.2f}, " if sl and tp else ""
        )
        reason = (
            f"{strength.value} signal (score={result.final_score:.2f}), "
            f"strategy={strategy_name}, "
            f"{sl_tp_part}"
            f"size={position_size}"
        )

        return TradeSignal(
            symbol=symbol,
            action=action,
            instrument=instrument,
            conviction=conviction,
            entry_price=current_price,
            stop_loss=sl,
            take_profit=tp,
            position_size=position_size,
            reason=reason,
            score=result.final_score,
            strategy_name=strategy_name,
            triggered_by=triggered_by,
        )

    def record_trade(self, symbol: str, trade_time: datetime) -> None:
        """Record that a trade was executed for cooldown tracking."""
        self._recent_trades[symbol] = trade_time

    def resolve_conflicts(
        self, signals: list[TradeSignal], max_signals: int = 1
    ) -> list[TradeSignal]:
        """Return at most one signal per symbol, highest conviction first.

        Args:
            signals: All generated trade signals from this cycle.
            max_signals: Maximum number of signals to return (default 1).

        Returns:
            List of up to max_signals TradeSignal objects, sorted by
            conviction descending. Empty list if no signals.
        """
        if not signals:
            return []
        ranked = sorted(signals, key=lambda s: (s.conviction, s.created_at), reverse=True)
        unique: dict[str, TradeSignal] = {}
        for signal in ranked:
            unique.setdefault(signal.symbol, signal)
        return list(unique.values())[:max_signals]

    def _try_options_strategy(
        self,
        strength: SignalStrength,
        iv_rank: float | None,
        confidence: float,
        days_to_earnings: int | None,
        has_position: bool = False,
    ) -> OptionsStrategyResult | None:
        """Try to select an options strategy. Returns None if not applicable."""
        if iv_rank is None:
            return None

        # Check compliance level allows the strategy
        allowed = HalalScreener().get_allowed_options_strategies(
            self._options_config.compliance_level
        )

        result = select_strategy(
            strength=strength,
            iv_rank=iv_rank,
            confidence=confidence,
            days_to_earnings=days_to_earnings,
            has_position=has_position,
        )

        if result is None:
            return None

        # Check if the selected strategy is allowed by compliance level
        if result.strategy_name not in allowed:
            logger.info(
                "Options strategy '%s' not allowed at compliance level '%s'",
                result.strategy_name,
                self._options_config.compliance_level,
            )
            return None

        return result
