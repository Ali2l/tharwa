"""Fundamental analysis: sector-aware financial health scoring.

Evaluates P/E, revenue growth, profit margins, debt-to-equity,
free cash flow, and earnings surprises. P/E, debt, and margin are
scored *relative to sector medians* so that e.g. P/E 35 for a tech
stock is neutral while P/E 35 for a utility is expensive. Each metric
produces a sub-score in [-1, +1], combined into a composite score.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from mrmrktkt.data.base import FundamentalData, EarningsInfo

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ #
# Sector median fundamentals (approximate S&P 500 medians 2024-2025)
# Used to score relative to peers instead of absolute thresholds.
# ------------------------------------------------------------------ #
_SECTOR_MEDIANS: dict[str, dict[str, float]] = {
    "Technology": {"pe": 30.0, "debt_equity": 0.6, "margin": 0.22, "growth": 0.12},
    "Healthcare": {"pe": 25.0, "debt_equity": 0.8, "margin": 0.15, "growth": 0.08},
    "Financial Services": {"pe": 14.0, "debt_equity": 2.5, "margin": 0.25, "growth": 0.06},
    "Consumer Cyclical": {"pe": 22.0, "debt_equity": 1.0, "margin": 0.10, "growth": 0.08},
    "Consumer Defensive": {"pe": 22.0, "debt_equity": 0.8, "margin": 0.12, "growth": 0.05},
    "Industrials": {"pe": 22.0, "debt_equity": 1.0, "margin": 0.12, "growth": 0.07},
    "Energy": {"pe": 12.0, "debt_equity": 0.5, "margin": 0.10, "growth": 0.04},
    "Utilities": {"pe": 18.0, "debt_equity": 1.5, "margin": 0.15, "growth": 0.03},
    "Real Estate": {"pe": 35.0, "debt_equity": 1.2, "margin": 0.30, "growth": 0.04},
    "Basic Materials": {"pe": 16.0, "debt_equity": 0.6, "margin": 0.12, "growth": 0.05},
    "Communication Services": {"pe": 20.0, "debt_equity": 0.8, "margin": 0.18, "growth": 0.08},
}
_DEFAULT_MEDIANS: dict[str, float] = {
    "pe": 20.0,
    "debt_equity": 0.8,
    "margin": 0.15,
    "growth": 0.07,
}


@dataclass
class FundamentalScore:
    """Component scores and composite fundamental score."""

    pe_score: float = 0.0
    growth_score: float = 0.0
    margin_score: float = 0.0
    debt_score: float = 0.0
    fcf_score: float = 0.0
    earnings_surprise_score: float = 0.0

    # Composite: -1.0 (strong sell) to +1.0 (strong buy)
    score: float = 0.0


class FundamentalAnalyzer:
    """Scores a stock's fundamental health relative to sector peers."""

    def analyze(
        self,
        data: FundamentalData,
        earnings: EarningsInfo | None = None,
        sector: str | None = None,
    ) -> FundamentalScore:
        # Resolve sector medians: explicit arg > data.sector > defaults
        effective_sector = sector or getattr(data, "sector", None) or ""
        medians = _SECTOR_MEDIANS.get(effective_sector, _DEFAULT_MEDIANS)

        result = FundamentalScore()
        signals: list[tuple[float, float]] = []  # (score, weight)

        # Only include sub-scores in the weighted average when actual data
        # was available.  Missing fields (None) are excluded entirely so
        # they don't dilute the composite toward zero.

        # 1. P/E ratio score (weight: 0.15) — relative to sector
        if data.pe_ratio is not None:
            result.pe_score = self._score_pe(data.pe_ratio, medians["pe"])
            signals.append((result.pe_score, 0.15))

        # 2. Revenue growth score (weight: 0.20) — absolute thresholds
        if data.revenue_growth is not None:
            result.growth_score = self._score_growth(data.revenue_growth)
            signals.append((result.growth_score, 0.20))

        # 3. Profit margin score (weight: 0.15) — relative to sector
        if data.profit_margin is not None:
            result.margin_score = self._score_margin(data.profit_margin, medians["margin"])
            signals.append((result.margin_score, 0.15))

        # 4. Debt-to-equity score (weight: 0.15) — relative to sector
        if data.debt_to_equity is not None:
            result.debt_score = self._score_debt(data.debt_to_equity, medians["debt_equity"])
            signals.append((result.debt_score, 0.15))

        # 5. Free cash flow score (weight: 0.20) — yield-based when market_cap available
        if data.free_cash_flow is not None:
            result.fcf_score = self._score_fcf(data.free_cash_flow, data.market_cap)
            signals.append((result.fcf_score, 0.20))

        # 6. Earnings surprise score (weight: 0.15)
        if earnings is not None:
            result.earnings_surprise_score = self._score_earnings(earnings)
            signals.append((result.earnings_surprise_score, 0.15))

        # Weighted average
        total_weight = sum(w for _, w in signals)
        if total_weight > 0:
            raw = sum(s * w for s, w in signals) / total_weight
        else:
            raw = 0.0

        result.score = round(max(-1.0, min(1.0, raw)), 4)
        return result

    # ------------------------------------------------------------------ #
    # Sub-scoring methods
    # ------------------------------------------------------------------ #

    @staticmethod
    def _score_pe(pe: float | None, sector_median_pe: float = 20.0) -> float:
        """Score P/E ratio relative to sector median.

        At sector median -> 0.0, 50% below -> +0.8, 100% above -> -0.8.
        Negative P/E (loss-making) is always -0.8.
        """
        if pe is None:
            return 0.0
        if pe < 0:
            return -0.8
        median = sector_median_pe if sector_median_pe > 0 else 20.0
        ratio = pe / median
        if ratio <= 0.5:
            return 0.8
        if ratio >= 2.0:
            return -0.8
        if ratio <= 1.0:
            # Below median: 0.5 -> +0.8, 1.0 -> 0.0 (linear)
            return round(0.8 * (1.0 - ratio) / 0.5, 4)
        # Above median: 1.0 -> 0.0, 2.0 -> -0.8 (linear)
        return round(-0.8 * (ratio - 1.0) / 1.0, 4)

    @staticmethod
    def _score_growth(growth: float | None) -> float:
        """Score revenue growth rate.

        Rules:
          - None -> 0.0
          - > 30% -> +1.0 (exceptional)
          - > 15% -> +0.7 (strong)
          - > 5% -> +0.4 (healthy)
          - > 0% -> +0.1 (flat)
          - > -10% -> -0.4 (declining)
          - <= -10% -> -0.8 (serious decline)
        """
        if growth is None:
            return 0.0
        if growth > 0.30:
            return 1.0
        if growth > 0.15:
            return 0.7
        if growth > 0.05:
            return 0.4
        if growth > 0.0:
            # Smooth 0-5% range: 0% → 0.1, 5% → 0.4 (linear)
            return round(0.1 + (growth / 0.05) * 0.3, 4)
        if growth > -0.10:
            return -0.4
        return -0.8

    @staticmethod
    def _score_margin(margin: float | None, sector_median_margin: float = 0.15) -> float:
        """Score profit margin relative to sector median.

        At sector median -> 0.0, double median -> +0.8, zero margin -> -0.7.
        Negative margin (loss-making) is always -0.7.
        """
        if margin is None:
            return 0.0
        if margin <= 0:
            return -0.7
        median = sector_median_margin if sector_median_margin > 0 else 0.15
        ratio = margin / median
        if ratio >= 2.0:
            return 0.8
        if ratio <= 0.25:
            return -0.5
        if ratio >= 1.0:
            # Above median: 1.0 -> 0.0, 2.0 -> +0.8 (linear)
            return round(0.8 * (ratio - 1.0) / 1.0, 4)
        # Below median: 0.25 -> -0.5, 1.0 -> 0.0 (linear)
        return round(-0.5 * (1.0 - ratio) / 0.75, 4)

    @staticmethod
    def _score_debt(dte: float | None, sector_median_dte: float = 0.8) -> float:
        """Score debt-to-equity relative to sector median.

        At sector median -> 0.0, 50% below -> +0.8, double median -> -0.8.
        """
        if dte is None:
            return 0.0
        median = sector_median_dte if sector_median_dte > 0 else 0.8
        ratio = dte / median
        if ratio <= 0.25:
            return 0.8
        if ratio >= 2.5:
            return -0.9
        if ratio <= 1.0:
            # Below median: 0.25 -> +0.8, 1.0 -> 0.0 (linear)
            return round(0.8 * (1.0 - ratio) / 0.75, 4)
        # Above median: 1.0 -> 0.0, 2.5 -> -0.9 (linear)
        return round(-0.9 * (ratio - 1.0) / 1.5, 4)

    @staticmethod
    def _score_fcf(fcf: float | None, market_cap: float | None = None) -> float:
        """Score free cash flow.

        When market_cap is available, scores continuously using FCF yield
        (FCF / market_cap): ~3% yield -> +1.0, ~-3% yield -> -1.0, scaled
        linearly via clamp. This avoids the binary +0.6/-0.6 and rewards
        proportionally to how much cash a company generates relative to size.
        The 33x multiplier reflects mega-cap reality where 2-3% FCF yield
        is strong.

        Falls back to binary +0.6/-0.6 when market_cap is unavailable.

        Rules (yield-based):
          - None -> 0.0
          - yield > 0  -> positive, capped at +1.0 (~3% yield = full score)
          - yield < 0  -> negative, floored at -1.0 (~-3% yield = full penalty)

        Rules (binary fallback):
          - > 0 -> +0.6 (cash-generating)
          - == 0 -> 0.0
          - < 0 -> -0.6 (cash-burning)
        """
        if fcf is None:
            return 0.0
        if market_cap and market_cap > 0:
            fcf_yield = fcf / market_cap
            return round(max(-1.0, min(1.0, fcf_yield * 33)), 4)  # ~3% yield = 1.0
        # Fallback: binary scoring when market_cap unavailable
        if fcf > 0:
            return 0.6
        if fcf < 0:
            return -0.6
        return 0.0

    @staticmethod
    def _score_earnings(earnings: EarningsInfo) -> float:
        """Score most recent earnings surprise.

        Rules:
          - No surprise data -> 0.0
          - Surprise > 10% of estimate -> +0.8 (big beat)
          - Surprise > 0 -> +0.4 (beat)
          - Surprise == 0 -> 0.0 (inline)
          - Surprise < 0 -> -0.5 (miss)
          - Surprise < -10% of estimate -> -0.9 (big miss)
        """
        surprise = earnings.last_eps_surprise
        estimate = earnings.last_eps_estimate

        if surprise is None:
            return 0.0

        if estimate is not None and estimate != 0:
            pct = surprise / abs(estimate)
            if pct > 0.10:
                return 0.8
            if pct > 0:
                return 0.4
            if pct < -0.10:
                return -0.9
            if pct < 0:
                return -0.5
            return 0.0

        # Fallback: use raw surprise sign
        if surprise > 0:
            return 0.4
        if surprise < 0:
            return -0.5
        return 0.0
