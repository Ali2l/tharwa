"""Options Greeks analysis: IV Rank, IV Percentile, Greeks, DTE selection.

Computes implied volatility metrics and recommends optimal expiration
dates based on strategy type.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from mrmrktkt.data.base import OptionsChain

logger = logging.getLogger(__name__)


@dataclass
class OptionGreeks:
    """Greeks for a single option contract."""

    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None


@dataclass
class DTERecommendation:
    """Recommended days-to-expiration range for a strategy type."""

    strategy: str
    min_dte: int
    max_dte: int
    rationale: str


@dataclass
class GreeksAnalysis:
    """Complete Greeks analysis output for a symbol."""

    iv_rank: float | None = None  # 0-100
    iv_percentile: float | None = None  # 0-100
    current_iv: float | None = None
    iv_52w_high: float | None = None
    iv_52w_low: float | None = None
    atm_greeks: OptionGreeks | None = None
    put_call_volume_ratio: float | None = None


# Strategy -> DTE mapping from spec
_DTE_MAP: dict[str, DTERecommendation] = {
    "sell_premium": DTERecommendation(
        strategy="sell_premium",
        min_dte=30,
        max_dte=45,
        rationale="Optimal theta decay curve for premium sellers",
    ),
    "buy_directional": DTERecommendation(
        strategy="buy_directional",
        min_dte=14,
        max_dte=30,
        rationale="Balance between cost and time for directional bets",
    ),
    "earnings_play": DTERecommendation(
        strategy="earnings_play",
        min_dte=0,
        max_dte=7,
        rationale="First expiration after earnings to capture the event",
    ),
    "debit_spread": DTERecommendation(
        strategy="debit_spread",
        min_dte=30,
        max_dte=60,
        rationale="More time for the move to play out",
    ),
    "protective_put": DTERecommendation(
        strategy="protective_put",
        min_dte=60,
        max_dte=90,
        rationale="Longer protection at lower cost per day",
    ),
}


class GreeksAnalyzer:
    """Analyzes options chain data for IV metrics and Greeks."""

    def analyze(
        self,
        chain: OptionsChain,
        iv_history: list[float],
        underlying_price: float,
    ) -> GreeksAnalysis:
        """Analyze an options chain and return GreeksAnalysis.

        Args:
            chain: Options chain with calls and puts.
            iv_history: List of historical IV values (up to 252 trading days).
            underlying_price: Current price of the underlying stock.
        """
        result = GreeksAnalysis()

        # Find ATM option (closest strike to underlying price)
        atm_option = self._find_atm(chain.calls, underlying_price)
        if atm_option is None:
            atm_option = self._find_atm(chain.puts, underlying_price)

        if atm_option is not None:
            current_iv = atm_option.get("implied_volatility")
            result.current_iv = current_iv
            result.atm_greeks = OptionGreeks(
                delta=atm_option.get("delta"),
                gamma=atm_option.get("gamma"),
                theta=atm_option.get("theta"),
                vega=atm_option.get("vega"),
            )

            # IV Rank and Percentile
            if current_iv is not None and iv_history:
                result.iv_rank = self.compute_iv_rank(current_iv, iv_history)
                result.iv_percentile = self.compute_iv_percentile(
                    current_iv, iv_history
                )
                result.iv_52w_high = max(iv_history)
                result.iv_52w_low = min(iv_history)

        # Put/call volume ratio
        result.put_call_volume_ratio = self._compute_pcr(chain)

        return result

    @staticmethod
    def compute_iv_rank(current_iv: float, iv_history: list[float]) -> float:
        """IV Rank = (current - 52w_low) / (52w_high - 52w_low) * 100.

        Returns 0-100. If high == low (no range), returns 50.
        """
        if not iv_history:
            return 50.0
        iv_high = max(iv_history)
        iv_low = min(iv_history)
        if iv_high == iv_low:
            return 50.0
        rank = (current_iv - iv_low) / (iv_high - iv_low) * 100.0
        return round(max(0.0, min(100.0, rank)), 2)

    @staticmethod
    def compute_iv_percentile(
        current_iv: float, iv_history: list[float]
    ) -> float:
        """IV Percentile = % of days in the past year with IV lower than current.

        Returns 0-100.
        """
        if not iv_history:
            return 50.0
        below = sum(1 for iv in iv_history if iv < current_iv)
        return round(below / len(iv_history) * 100.0, 2)

    @staticmethod
    def recommend_dte(strategy_type: str) -> DTERecommendation:
        """Return the recommended DTE range for a given strategy type.

        Valid types: sell_premium, buy_directional, earnings_play,
                     debit_spread, protective_put.
        Falls back to buy_directional if unknown.
        """
        return _DTE_MAP.get(
            strategy_type,
            _DTE_MAP["buy_directional"],
        )

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _find_atm(
        options: list[dict], underlying_price: float
    ) -> dict | None:
        """Find the at-the-money option (closest strike to price)."""
        if not options:
            return None
        return min(
            options,
            key=lambda o: abs(o.get("strike", 0) - underlying_price),
        )

    @staticmethod
    def _compute_pcr(chain: OptionsChain) -> float | None:
        """Compute put/call volume ratio from the chain."""
        call_vol = sum((c.get("volume") or 0) for c in chain.calls)
        put_vol = sum((p.get("volume") or 0) for p in chain.puts)
        if call_vol == 0:
            return None
        return round(put_vol / call_vol, 4)
