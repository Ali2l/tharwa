import pytest

from mrmrktkt.data.base import FundamentalData, EarningsInfo
from mrmrktkt.analysis.fundamental import (
    FundamentalAnalyzer,
    FundamentalScore,
    _SECTOR_MEDIANS,
    _DEFAULT_MEDIANS,
)


def _good_fundamentals() -> FundamentalData:
    """Strong company: growing revenue, good margins, low debt."""
    return FundamentalData(
        symbol="AAPL",
        pe_ratio=22.0,
        eps=6.50,
        revenue_growth=0.12,  # 12% YoY
        profit_margin=0.26,
        debt_to_equity=1.5,
        free_cash_flow=100_000_000_000.0,
        market_cap=3_000_000_000_000.0,
        total_debt=120_000_000_000.0,
        total_revenue=400_000_000_000.0,
        interest_income=5_000_000_000.0,
        accounts_receivable=60_000_000_000.0,
        cash_and_securities=60_000_000_000.0,
        sector="Technology",
    )


def _bad_fundamentals() -> FundamentalData:
    """Struggling company: shrinking revenue, poor margins, high debt."""
    return FundamentalData(
        symbol="FAIL",
        pe_ratio=85.0,
        eps=-0.50,
        revenue_growth=-0.15,
        profit_margin=-0.05,
        debt_to_equity=5.0,
        free_cash_flow=-500_000_000.0,
        market_cap=10_000_000_000.0,
        total_debt=8_000_000_000.0,
        total_revenue=3_000_000_000.0,
        interest_income=100_000_000.0,
        accounts_receivable=2_000_000_000.0,
        cash_and_securities=1_000_000_000.0,
        sector="Consumer Discretionary",
    )


def _good_earnings() -> EarningsInfo:
    return EarningsInfo(
        symbol="AAPL",
        last_eps_surprise=0.08,
        last_eps_actual=6.50,
        last_eps_estimate=6.42,
        days_to_earnings=45,
    )


def _bad_earnings() -> EarningsInfo:
    return EarningsInfo(
        symbol="FAIL",
        last_eps_surprise=-0.30,
        last_eps_actual=-0.50,
        last_eps_estimate=-0.20,
        days_to_earnings=10,
    )


def test_fundamental_score_dataclass():
    score = FundamentalScore(
        pe_score=0.5,
        growth_score=0.7,
        margin_score=0.6,
        debt_score=-0.2,
        fcf_score=0.8,
        earnings_surprise_score=0.4,
        score=0.5,
    )
    assert -1.0 <= score.score <= 1.0


def test_strong_fundamentals_positive_score():
    analyzer = FundamentalAnalyzer()
    result = analyzer.analyze(_good_fundamentals(), _good_earnings())
    assert isinstance(result, FundamentalScore)
    assert result.score > 0.0


def test_weak_fundamentals_negative_score():
    analyzer = FundamentalAnalyzer()
    result = analyzer.analyze(_bad_fundamentals(), _bad_earnings())
    assert isinstance(result, FundamentalScore)
    assert result.score < 0.0


def test_missing_data_returns_neutral():
    analyzer = FundamentalAnalyzer()
    sparse = FundamentalData(symbol="SPARSE")
    result = analyzer.analyze(sparse)
    # With mostly None data, should be near zero
    assert abs(result.score) <= 0.5


def test_no_earnings_info():
    analyzer = FundamentalAnalyzer()
    result = analyzer.analyze(_good_fundamentals())
    assert isinstance(result, FundamentalScore)
    assert result.earnings_surprise_score == 0.0


def test_score_clamped():
    analyzer = FundamentalAnalyzer()
    result = analyzer.analyze(_good_fundamentals(), _good_earnings())
    assert -1.0 <= result.score <= 1.0
    result2 = analyzer.analyze(_bad_fundamentals(), _bad_earnings())
    assert -1.0 <= result2.score <= 1.0


def test_component_scores_populated():
    analyzer = FundamentalAnalyzer()
    result = analyzer.analyze(_good_fundamentals(), _good_earnings())
    assert result.pe_score is not None
    assert result.growth_score is not None
    assert result.margin_score is not None
    assert result.debt_score is not None
    assert result.fcf_score is not None
    assert result.earnings_surprise_score is not None


# ------------------------------------------------------------------ #
# Sector-aware scoring tests
# ------------------------------------------------------------------ #


def test_tech_stock_high_pe_not_penalized():
    """Tech stock with P/E 35 is near the sector median (30), score ~neutral."""
    analyzer = FundamentalAnalyzer()
    data = FundamentalData(symbol="MSFT", pe_ratio=35.0, sector="Technology")
    result = analyzer.analyze(data, sector="Technology")
    # P/E 35 vs Tech median 30 → ratio 1.167, slightly above → small negative
    # Should NOT be harshly penalized like old absolute scoring (-0.4)
    assert result.pe_score > -0.2
    assert result.pe_score < 0.1  # slightly above median, not positive


def test_utility_high_pe_penalized():
    """Utility with P/E 35 is well above sector median (18), should be negative."""
    analyzer = FundamentalAnalyzer()
    data = FundamentalData(symbol="NEE", pe_ratio=35.0, sector="Utilities")
    result = analyzer.analyze(data, sector="Utilities")
    # P/E 35 vs Utility median 18 → ratio ~1.94 → near -0.8
    assert result.pe_score < -0.5


def test_reit_high_debt_not_penalized():
    """REIT with D/E 1.2 is at sector median, should score near 0."""
    analyzer = FundamentalAnalyzer()
    data = FundamentalData(symbol="O", debt_to_equity=1.2, sector="Real Estate")
    result = analyzer.analyze(data, sector="Real Estate")
    # D/E 1.2 vs RE median 1.2 → ratio 1.0 → score 0.0
    assert abs(result.debt_score) < 0.1


def test_tech_high_debt_penalized():
    """Tech with D/E 1.2 is double the sector median (0.6), should be negative."""
    analyzer = FundamentalAnalyzer()
    data = FundamentalData(symbol="INTC", debt_to_equity=1.2, sector="Technology")
    result = analyzer.analyze(data, sector="Technology")
    # D/E 1.2 vs Tech median 0.6 → ratio 2.0 → -0.9*(2.0-1.0)/1.5 = -0.6
    assert result.debt_score < -0.4


def test_no_sector_uses_defaults():
    """Without sector info, scoring falls back to default medians."""
    analyzer = FundamentalAnalyzer()
    data = FundamentalData(symbol="UNKNOWN", pe_ratio=20.0)
    result = analyzer.analyze(data)
    # P/E 20 vs default median 20 → ratio 1.0 → score 0.0
    assert abs(result.pe_score) < 0.01


def test_loss_making_always_negative():
    """Negative P/E always scores -0.8 regardless of sector."""
    analyzer = FundamentalAnalyzer()
    for sector in ["Technology", "Utilities", "Real Estate", None]:
        data = FundamentalData(symbol="LOSS", pe_ratio=-5.0, sector=sector or "")
        result = analyzer.analyze(data, sector=sector)
        assert result.pe_score == -0.8, f"Failed for sector={sector}"


def test_sector_from_data_object():
    """Sector is picked up from FundamentalData.sector when not passed explicitly."""
    analyzer = FundamentalAnalyzer()
    data = FundamentalData(symbol="MSFT", pe_ratio=30.0, sector="Technology")
    result = analyzer.analyze(data)  # no sector= argument
    # P/E 30 is exactly the Tech median → score should be 0.0
    assert abs(result.pe_score) < 0.01


def test_explicit_sector_overrides_data_sector():
    """Explicit sector= argument takes precedence over data.sector."""
    analyzer = FundamentalAnalyzer()
    data = FundamentalData(symbol="MSFT", pe_ratio=18.0, sector="Technology")
    # If treated as Tech (median 30): ratio 0.6 → positive
    result_tech = analyzer.analyze(data, sector="Technology")
    # If treated as Utility (median 18): ratio 1.0 → neutral
    result_util = analyzer.analyze(data, sector="Utilities")
    assert result_tech.pe_score > result_util.pe_score


def test_financial_services_high_debt_normal():
    """Financial Services have median D/E of 2.5, so D/E 2.5 should be neutral."""
    analyzer = FundamentalAnalyzer()
    data = FundamentalData(symbol="JPM", debt_to_equity=2.5, sector="Financial Services")
    result = analyzer.analyze(data, sector="Financial Services")
    assert abs(result.debt_score) < 0.01


def test_margin_relative_to_sector():
    """Higher margin than sector median should score positive."""
    analyzer = FundamentalAnalyzer()
    # Real Estate median margin is 0.30. Margin of 0.45 = 1.5x median → positive
    data = FundamentalData(symbol="O", profit_margin=0.45, sector="Real Estate")
    result = analyzer.analyze(data, sector="Real Estate")
    assert result.margin_score > 0.3

    # Same margin for Energy (median 0.10): 0.45/0.10 = 4.5x → capped at +0.8
    data2 = FundamentalData(symbol="XOM", profit_margin=0.45, sector="Energy")
    result2 = analyzer.analyze(data2, sector="Energy")
    assert result2.margin_score == 0.8


def test_sector_medians_have_required_keys():
    """Every sector entry must have pe, debt_equity, margin, growth keys."""
    for sector, medians in _SECTOR_MEDIANS.items():
        for key in ("pe", "debt_equity", "margin", "growth"):
            assert key in medians, f"Missing '{key}' in sector '{sector}'"
            assert medians[key] > 0, f"Non-positive '{key}' in sector '{sector}'"

    for key in ("pe", "debt_equity", "margin", "growth"):
        assert key in _DEFAULT_MEDIANS
