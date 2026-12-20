"""Small, offline SEC fixtures covering Task 2's point-in-time rules."""
import json
from datetime import date

import pytest

from mrmrktkt.data.sec_fundamentals import (
    CompanyNumbers,
    SecFundamentals,
    company_numbers_from_companyfacts,
    roe_from_companyfacts,
)


def _income(start, end, value, filed):
    return {"start": start, "end": end, "val": value, "filed": filed, "form": "10-K"}


def _equity(end, value, filed):
    return {"end": end, "val": value, "filed": filed, "form": "10-K"}


def _facts(income, equity):
    return {"facts": {"us-gaap": {
        "NetIncomeLoss": {"units": {"USD": income}},
        "StockholdersEquity": {"units": {"USD": equity}},
    }}}


def test_annual_only_roe():
    facts = _facts(
        [_income("2024-01-01", "2024-12-31", 120, "2025-02-15")],
        [_equity("2024-12-31", 600, "2025-02-20")],
    )
    result = roe_from_companyfacts(facts, date(2025, 3, 1), 460)
    assert result.roe == pytest.approx(0.2)
    assert result.reason == "ok"
    assert result.period_end == date(2024, 12, 31)
    assert result.filed == date(2025, 2, 20)


def test_midyear_ttm_derives_fourth_quarter_from_fy_minus_nine_months():
    facts = _facts([
        _income("2024-01-01", "2024-06-30", 30, "2024-08-01"),
        _income("2024-01-01", "2024-09-30", 60, "2024-11-01"),
        _income("2024-01-01", "2024-12-31", 100, "2025-02-15"),
        _income("2025-01-01", "2025-03-31", 50, "2025-05-01"),
        _income("2025-01-01", "2025-06-30", 110, "2025-08-01"),
    ], [_equity("2025-06-30", 900, "2025-08-01")])
    result = roe_from_companyfacts(facts, date(2025, 8, 2), 460)
    # Q3 = 60-30; Q4 = 100-60; Q1 = 50; Q2 = 110-50.
    assert result.roe == pytest.approx((30 + 40 + 50 + 60) / 900)
    assert result.reason == "ok"
    assert result.period_end == date(2025, 6, 30)
    assert result.filed == date(2025, 8, 1)


def test_filed_on_or_after_as_of_uses_earlier_period():
    facts = _facts([
        _income("2023-01-01", "2023-12-31", 100, "2024-02-15"),
        _income("2024-01-01", "2024-12-31", 200, "2025-03-01"),
        _income("2024-01-01", "2024-12-31", 300, "2025-03-02"),
    ], [
        _equity("2023-12-31", 500, "2024-02-15"),
        _equity("2024-12-31", 800, "2025-03-01"),
        _equity("2024-12-31", 900, "2025-03-02"),
    ])
    result = roe_from_companyfacts(facts, date(2025, 3, 1), 460)
    assert result.roe == pytest.approx(0.2)
    assert result.reason == "ok"
    assert result.period_end == date(2023, 12, 31)
    assert result.filed == date(2024, 2, 15)


def test_later_restatement_cannot_replace_first_filing():
    facts = _facts([
        _income("2024-01-01", "2024-12-31", 900, "2025-04-01"),
        _income("2024-01-01", "2024-12-31", 100, "2025-02-15"),
    ], [
        _equity("2024-12-31", 1000, "2025-04-01"),
        _equity("2024-12-31", 500, "2025-02-15"),
    ])
    result = roe_from_companyfacts(facts, date(2025, 5, 1), 460)
    assert result.roe == pytest.approx(0.2)
    assert result.filed == date(2025, 2, 15)


def test_stale_and_nonpositive_equity_are_missing_roe():
    for equity, as_of, reason in (
        (500, date(2026, 4, 6), "stale"),  # 461 days after the fiscal end.
        (0, date(2025, 3, 1), "nonpositive_equity"),
        (-500, date(2025, 3, 1), "nonpositive_equity"),
    ):
        facts = _facts(
            [_income("2024-01-01", "2024-12-31", 100, "2025-02-15")],
            [_equity("2024-12-31", equity, "2025-02-15")],
        )
        result = roe_from_companyfacts(facts, as_of, 460)
        assert result.roe is None
        assert result.reason == reason


def test_company_numbers_ttm_growth_margin_and_latest_shares():
    quarters = [
        ("2023-10-01", "2023-12-31", 90, "2024-02-15"),
        ("2024-01-01", "2024-03-31", 100, "2024-05-01"),
        ("2024-04-01", "2024-06-30", 100, "2024-08-01"),
        ("2024-07-01", "2024-09-30", 110, "2024-11-01"),
        ("2024-10-01", "2024-12-31", 110, "2025-02-15"),
        ("2025-01-01", "2025-03-31", 120, "2025-05-01"),
        ("2025-04-01", "2025-06-30", 130, "2025-08-01"),
        ("2025-07-01", "2025-09-30", 140, "2025-11-01"),
    ]
    sales = [_income(*quarter) for quarter in quarters]
    income = [_income(start, end, value / 10, filed) for start, end, value, filed in quarters]
    facts = _facts(income, [])
    facts["symbol"] = "AAA"
    facts["facts"]["us-gaap"].update({
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
            *sales[:6], dict(sales[-1], val=999),
        ]}},
        "Revenues": {"units": {"USD": sales[6:]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            _income("2025-01-01", "2025-09-30", 80, "2025-11-03"),
            _income("2025-07-01", "2025-09-30", 75, "2025-11-02"),
        ]}},
    })
    result = company_numbers_from_companyfacts(facts, date(2025, 11, 4))
    assert result == CompanyNumbers(
        symbol="AAA", sales_ttm=500, sales_growth=0.25, profit_ttm=50, profit_margin=0.1,
        diluted_shares=75, shares_filed=date(2025, 11, 2), period_end=date(2025, 9, 30),
        filed=date(2025, 11, 2), reason="ok",
    )


def test_company_numbers_stale_and_missing_fields_are_none():
    annual = _income("2024-01-01", "2024-12-31", 500, "2025-02-15")
    facts = _facts([dict(annual, val=50)], [])
    facts["facts"]["us-gaap"]["Revenues"] = {"units": {"USD": [annual]}}
    stale = company_numbers_from_companyfacts(facts, date(2025, 7, 21))
    assert stale == CompanyNumbers("", None, None, None, None, None, None, None, None, "stale")
    missing = company_numbers_from_companyfacts(_facts([], []), date(2025, 3, 1))
    assert missing == CompanyNumbers("", None, None, None, None, None, None, None, None, "no_facts")
    del facts["facts"]["us-gaap"]["NetIncomeLoss"]
    fresh = company_numbers_from_companyfacts(facts, date(2025, 3, 1))
    assert fresh.reason == "ok" and fresh.sales_ttm == 500
    assert fresh.diluted_shares is None and fresh.shares_filed is None
    assert fresh.sales_growth is None
    assert fresh.profit_ttm is None and fresh.profit_margin is None


async def test_sec_http_403_returns_fetch_error_without_raising(tmp_path, monkeypatch):
    source = SecFundamentals(tmp_path, "test-suite")
    calls = []

    def fetch(url):
        calls.append(url)
        if url.endswith("company_tickers.json"):
            return 200, json.dumps({"0": {"ticker": "BRK-B", "cik_str": 1067983}}).encode()
        return 403, b"Forbidden"

    monkeypatch.setattr(source, "_fetch", fetch)
    for _ in range(2):
        results = await source.roe(["BRK-B"], date(2025, 3, 1))
        assert results["BRK-B"].symbol == "BRK-B"
        assert results["BRK-B"].roe is None
        assert results["BRK-B"].reason == "fetch_error"
    # Both successful ticker lookup and refusal are cached, including HTTP status.
    assert len(calls) == 2
    assert (tmp_path / "companyfacts/CIK0001067983.json.gz").exists()


async def test_sec_cik_fallback_recovers_missing_primary_facts(tmp_path, monkeypatch):
    good_facts = _facts(
        [_income("2024-01-01", "2024-12-31", 120, "2025-02-15")],
        [_equity("2024-12-31", 600, "2025-02-20")],
    )

    def fetch(self, url):
        if url.endswith("company_tickers.json"):
            payload = {"0": {"ticker": "XOM", "cik_str": 2115436}}
        elif url.endswith("CIK0000034088.json"):
            payload = good_facts
        else:
            payload = {"facts": {}}
        return 200, json.dumps(payload).encode()

    monkeypatch.setattr(SecFundamentals, "_fetch", fetch)
    source = SecFundamentals(tmp_path, "test-suite", cik_fallbacks={"xom": 34088})
    result = (await source.roe(["XOM"], date(2025, 3, 1)))["XOM"]
    assert result.symbol == "XOM"
    assert result.reason == "ok"
    assert result.roe == pytest.approx(0.2)

    source_without_fallback = SecFundamentals(tmp_path, "test-suite")
    primary = (await source_without_fallback.roe(["XOM"], date(2025, 3, 1)))["XOM"]
    assert primary.reason == "no_facts"
    assert primary.roe is None
