"""Company figures for the trusted part of the Hunting decision prompt."""

import math
from collections.abc import Mapping
from datetime import date

import pandas as pd

from mrmrktkt.data.sec_fundamentals import CompanyNumbers
from mrmrktkt.hunt.charts import _valid_tail
from mrmrktkt.hunt.context import valid_symbol


def company_table(
    numbers: Mapping[str, CompanyNumbers], closes: pd.DataFrame,
    split_factors: Mapping[str, float] | None = None,
) -> dict[str, dict]:
    table = {}
    for symbol in sorted(filter(valid_symbol, numbers)):
        company = numbers[symbol]
        row: dict[str, float | str] = {}
        for key, value in (("sales_ttm_musd", company.sales_ttm),
                           ("profit_ttm_musd", company.profit_ttm)):
            if value is not None and math.isfinite(value):
                row[key] = round(value / 1e6, 1)
        if not row:
            continue
        for key, value in (("sales_growth_pct", company.sales_growth),
                           ("profit_margin_pct", company.profit_margin)):
            if value is not None and math.isfinite(value * 100):
                row[key] = round(value * 100, 1)

        market_value = None
        factor = split_factors.get(symbol) if split_factors is not None else None
        if (factor is not None and math.isfinite(factor) and factor > 0
                and company.diluted_shares is not None and company.diluted_shares > 0 and symbol in closes):
            shares = company.diluted_shares * factor
            prices = _valid_tail(closes[symbol])
            if not prices.empty:
                market_value = float(prices.iloc[-1]) * shares
        if market_value is not None and math.isfinite(market_value):
            row["market_value_musd"] = round(market_value / 1e6, 1)
            for key, value in (("price_to_earnings", company.profit_ttm),
                               ("price_to_sales", company.sales_ttm)):
                if value is None or not math.isfinite(value) or value <= 0:
                    continue
                ratio = market_value / value
                if ratio <= 1000:
                    row[key] = round(ratio, 1)

        for key, day in (("period_end", company.period_end), ("filed", company.filed)):
            if isinstance(day, date):
                row[key] = date.isoformat(day)
        table[symbol] = row
    return table
