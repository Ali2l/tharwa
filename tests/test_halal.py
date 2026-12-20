import pytest
from mrmrktkt.screening.halal import HalalScreener, ScreeningResult
from mrmrktkt.data.base import FundamentalData


@pytest.fixture
def screener():
    return HalalScreener()


def _compliant_stock() -> FundamentalData:
    """A stock that passes all AAOIFI screens."""
    return FundamentalData(
        symbol="AAPL",
        market_cap=3_000_000_000_000,
        total_debt=100_000_000_000,           # debt/mcap = 3.3% < 33%
        cash_and_securities=50_000_000_000,   # cash/mcap = 1.7% < 33%
        accounts_receivable=60_000_000_000,   # recv/mcap = 2.0% < 49%
        interest_income=5_000_000_000,        # int/rev = 1.3% < 5%
        total_revenue=380_000_000_000,
        sector="Technology",
        sub_industry="Consumer Electronics",
    )


def _high_debt_stock() -> FundamentalData:
    """Fails debt ratio screen."""
    return FundamentalData(
        symbol="DEBT_CO",
        market_cap=1_000_000_000,
        total_debt=500_000_000,               # debt/mcap = 50% > 33%
        cash_and_securities=100_000_000,
        accounts_receivable=100_000_000,
        interest_income=10_000_000,
        total_revenue=2_000_000_000,
        sector="Technology",
    )


def _haram_sector_stock() -> FundamentalData:
    """Fails sector screen."""
    return FundamentalData(
        symbol="BOOZE",
        market_cap=10_000_000_000,
        total_debt=1_000_000_000,
        cash_and_securities=500_000_000,
        accounts_receivable=500_000_000,
        interest_income=50_000_000,
        total_revenue=5_000_000_000,
        sector="Consumer Staples",
        sub_industry="Distillers & Vintners",
    )


def _high_interest_stock() -> FundamentalData:
    """Fails interest income screen."""
    return FundamentalData(
        symbol="BANK_LITE",
        market_cap=5_000_000_000,
        total_debt=500_000_000,
        cash_and_securities=200_000_000,
        accounts_receivable=300_000_000,
        interest_income=600_000_000,          # int/rev = 6% > 5%
        total_revenue=10_000_000_000,
        sector="Technology",
    )


def test_compliant_stock_passes(screener):
    result = screener.screen(_compliant_stock())
    assert result.is_compliant is True
    assert result.debt_ratio < 0.33
    assert result.interest_income_ratio < 0.05


def test_high_debt_fails(screener):
    result = screener.screen(_high_debt_stock())
    assert result.is_compliant is False
    assert result.debt_ratio > 0.33
    assert "debt" in result.failure_reasons[0].lower()


def test_haram_sector_fails(screener):
    result = screener.screen(_haram_sector_stock())
    assert result.is_compliant is False
    assert any("sector" in r.lower() for r in result.failure_reasons)


def test_high_interest_fails(screener):
    result = screener.screen(_high_interest_stock())
    assert result.is_compliant is False
    assert result.interest_income_ratio > 0.05


def test_purification_ratio_calculated(screener):
    result = screener.screen(_compliant_stock())
    assert result.purification_ratio is not None
    assert 0.0 <= result.purification_ratio <= 1.0


def test_missing_data_treated_as_non_compliant(screener):
    """If critical data is missing, stock cannot be verified as compliant."""
    fd = FundamentalData(symbol="UNKNOWN")
    result = screener.screen(fd)
    assert result.is_compliant is False


def test_screen_batch(screener):
    stocks = [_compliant_stock(), _high_debt_stock(), _haram_sector_stock()]
    results = screener.screen_batch(stocks)
    assert len(results) == 3
    compliant = [r for r in results if r.is_compliant]
    assert len(compliant) == 1
    assert compliant[0].symbol == "AAPL"


def test_haram_industries_list(screener):
    """Verify the screener knows the major haram industries."""
    assert len(screener.HARAM_INDUSTRIES) > 0
    assert any("alcohol" in i.lower() or "distill" in i.lower() for i in screener.HARAM_INDUSTRIES)


def test_options_compliance_levels(screener):
    """Verify options compliance level configuration."""
    assert screener.get_allowed_options_strategies("conservative") == ["covered_call", "protective_put"]
    moderate = screener.get_allowed_options_strategies("moderate")
    assert "cash_secured_put" in moderate
    full = screener.get_allowed_options_strategies("full")
    assert "iron_condor" in full


def test_certified_allowlist_rejects_off_list_stock():
    result = HalalScreener(allowlist={"MSFT"}).screen(_compliant_stock())
    assert result.is_compliant is False
    assert result.failure_reasons == ["Not in certified Shariah list (SPUS holdings)"]


@pytest.mark.parametrize("stock", [_high_debt_stock(), FundamentalData(symbol="BRK.B")])
def test_certified_membership_overrides_ratio_failures(stock):
    screener = HalalScreener(allowlist={"DEBT_CO", "BRK-B"})
    result = screener.screen(stock)
    assert result.is_compliant is True
    assert result.failure_reasons == []
    assert result.second_opinion_failures
    if stock.total_debt:
        assert result.debt_ratio == 0.5
        assert "Debt ratio" in result.second_opinion_failures[0]


def test_empty_allowlist_fails_closed():
    result = HalalScreener(allowlist=set()).screen(_compliant_stock())
    assert result.is_compliant is False
    assert result.failure_reasons == ["Not in certified Shariah list (SPUS holdings)"]


def test_no_allowlist_preserves_ratio_screening():
    screener = HalalScreener(allowlist=None)
    assert screener.screen(_compliant_stock()).is_compliant is True
    assert screener.screen(_high_debt_stock()).is_compliant is False
