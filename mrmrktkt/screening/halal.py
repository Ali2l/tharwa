"""AAOIFI-standard halal stock screening engine."""
import logging
from dataclasses import dataclass, field

from mrmrktkt.data.base import FundamentalData

logger = logging.getLogger(__name__)


@dataclass
class ScreeningResult:
    """Result of halal compliance screening."""
    symbol: str
    is_compliant: bool
    debt_ratio: float = 0.0
    interest_income_ratio: float = 0.0
    receivables_ratio: float = 0.0
    cash_securities_ratio: float = 0.0
    haram_revenue_pct: float = 0.0
    purification_ratio: float = 0.0
    failure_reasons: list[str] = field(default_factory=list)
    second_opinion_failures: list[str] = field(default_factory=list)


class HalalScreener:
    """AAOIFI-standard halal stock screening.

    Screens:
    1. Business activity (sector filter) - excludes haram industries
    2. Financial ratios:
       - Total debt / Market cap < 33%
       - Cash + interest-bearing securities / Market cap < 33%
       - Accounts receivable / Market cap < 49%
       - Interest income / Total revenue < 5%
    """

    # AAOIFI ratio thresholds
    DEBT_THRESHOLD = 0.33
    CASH_SECURITIES_THRESHOLD = 0.33
    RECEIVABLES_THRESHOLD = 0.49
    INTEREST_INCOME_THRESHOLD = 0.05

    # Haram industries (sub_industry values from Yahoo Finance)
    HARAM_INDUSTRIES = {
        # Alcohol
        "Brewers", "Distillers & Vintners", "Wineries",
        # Tobacco
        "Tobacco",
        # Gambling
        "Casinos & Gaming", "Gaming",
        # Conventional banking & insurance
        "Diversified Banks", "Regional Banks", "Thrifts & Mortgage Finance",
        "Consumer Finance", "Asset Management & Custody Banks",
        "Investment Banking & Brokerage", "Financial Exchanges & Data",
        "Insurance Brokers", "Life & Health Insurance",
        "Multi-line Insurance", "Property & Casualty Insurance",
        "Reinsurance",
        # Adult entertainment
        "Adult Entertainment",
        # Weapons
        "Aerospace & Defense",
        # Cannabis
        "Cannabis",
        # Pork
        "Packaged Foods & Meats",  # flagged for review, not auto-exclude
    }

    # Sectors that are always haram
    HARAM_SECTORS = {
        "Financial Services",  # conventional banking/insurance
    }

    def __init__(self, allowlist: set[str] | None = None) -> None:
        self.set_allowlist(allowlist)

    def set_allowlist(self, allowlist: set[str] | None) -> None:
        """Replace certified membership; an empty set deliberately fails closed."""
        self.allowlist = (
            {symbol.strip().upper().replace(".", "-") for symbol in allowlist}
            if allowlist is not None else None
        )

    def screen(self, data: FundamentalData) -> ScreeningResult:
        """Use certified membership when configured, retaining ratios for review."""
        result = self._screen_ratios(data)
        if self.allowlist is None:
            return result

        result.second_opinion_failures = result.failure_reasons
        result.is_compliant = data.symbol.strip().upper().replace(".", "-") in self.allowlist
        result.failure_reasons = (
            [] if result.is_compliant
            else ["Not in certified Shariah list (SPUS holdings)"]
        )
        if result.second_opinion_failures:
            logger.info(
                "%s: ratio/sector second opinion (SPUS membership is authoritative): %s",
                data.symbol, result.second_opinion_failures,
            )
        return result

    def _screen_ratios(self, data: FundamentalData) -> ScreeningResult:
        """Compute the original AAOIFI ratio and sector assessment."""
        failures = []
        mcap = data.market_cap or 0
        revenue = data.total_revenue or 0

        # Check for missing critical data
        if mcap <= 0:
            return ScreeningResult(
                symbol=data.symbol,
                is_compliant=False,
                failure_reasons=["Missing market cap data - cannot verify compliance"],
            )

        # 1. Sector screen
        if data.sector in self.HARAM_SECTORS:
            failures.append(f"Haram sector: {data.sector}")
        if data.sub_industry in self.HARAM_INDUSTRIES:
            failures.append(f"Haram sector/industry: {data.sub_industry}")

        # 2. Financial ratio screens
        debt_ratio = (data.total_debt or 0) / mcap
        cash_ratio = (data.cash_and_securities or 0) / mcap
        recv_ratio = (data.accounts_receivable or 0) / mcap
        interest_ratio = (data.interest_income or 0) / revenue if revenue > 0 else 0.0

        if debt_ratio >= self.DEBT_THRESHOLD:
            failures.append(f"Debt ratio {debt_ratio:.1%} >= {self.DEBT_THRESHOLD:.0%}")
        if cash_ratio >= self.CASH_SECURITIES_THRESHOLD:
            failures.append(f"Cash/securities ratio {cash_ratio:.1%} >= {self.CASH_SECURITIES_THRESHOLD:.0%}")
        if recv_ratio >= self.RECEIVABLES_THRESHOLD:
            failures.append(f"Receivables ratio {recv_ratio:.1%} >= {self.RECEIVABLES_THRESHOLD:.0%}")
        if interest_ratio >= self.INTEREST_INCOME_THRESHOLD:
            failures.append(f"Interest income ratio {interest_ratio:.1%} >= {self.INTEREST_INCOME_THRESHOLD:.0%}")

        # Purification ratio = interest income / total revenue (amount to donate)
        purification = interest_ratio if interest_ratio > 0 else 0.0

        return ScreeningResult(
            symbol=data.symbol,
            is_compliant=len(failures) == 0,
            debt_ratio=debt_ratio,
            interest_income_ratio=interest_ratio,
            receivables_ratio=recv_ratio,
            cash_securities_ratio=cash_ratio,
            purification_ratio=purification,
            failure_reasons=failures,
        )

    def screen_batch(self, stocks: list[FundamentalData]) -> list[ScreeningResult]:
        """Screen multiple stocks."""
        return [self.screen(s) for s in stocks]

    def get_allowed_options_strategies(self, level: str) -> list[str]:
        """Return allowed options strategies for a compliance level."""
        if level == "conservative":
            return ["covered_call", "protective_put"]
        elif level == "moderate":
            return [
                "covered_call", "protective_put",
                "cash_secured_put", "bull_call_spread", "bear_put_spread",
            ]
        elif level == "full":
            return [
                "covered_call", "protective_put",
                "cash_secured_put", "bull_call_spread", "bear_put_spread",
                "iron_condor", "straddle", "strangle",
            ]
        return []
