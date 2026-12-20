"""Pure daily chart readings, with unavailable history represented by ``None``.

UT Bot uses close-only candles (open/high/low/close are all the close), so its
ATR and state are an approximation of an OHLC chart. Volatility uses sample
standard deviation (ddof=1), as pandas does by default.
"""

import math
from datetime import UTC, datetime

import pandas as pd

from mrmrktkt.analysis.technical import TechnicalAnalyzer, TechnicalScore
from mrmrktkt.analysis.ut_bot import compute_ut_bot
from mrmrktkt.data.base import MarketData

_KEYS = (
    "last", "ret_1d", "ret_5d", "ret_21d", "mom_12_1", "rsi_14", "pct_b_20",
    "vs_sma20", "vs_sma50", "vs_sma200", "macd_hist_pct", "dist_52w_high",
    "vol_21d_ann", "rel_volume", "ut_bot",
)


def _rounded(value: float | None) -> float | None:
    return round(float(value), 4) if value is not None and math.isfinite(value) else None


def _valid_tail(closes: pd.Series) -> pd.Series:
    """Keep the uninterrupted valid suffix; never compress gaps into daily moves."""
    prices = pd.to_numeric(closes, errors="coerce").astype(float)
    valid = prices.map(lambda value: math.isfinite(value) and value > 0)
    invalid = [i for i, ok in enumerate(valid) if not ok]
    return prices.iloc[invalid[-1] + 1:] if invalid else prices


def _period_return(closes: pd.Series, days: int) -> float | None:
    """Unrounded return over complete observations, for equal-weight aggregates."""
    if len(closes) <= days:
        return None
    return float(closes.iloc[-1] / closes.iloc[-1 - days] - 1)


def chart_reading(closes: pd.Series, volumes: pd.Series | None = None) -> dict:
    """Read oldest-first daily closes using the existing analyzer's defaults.

    Missing or invalid prices reset the available history. RSI, Bollinger and
    MACD call the analyzer's helpers, avoiding its unrelated 50-candle floor.
    MACD uses its four-decimal histogram before dividing by the latest close.
    """
    result = dict.fromkeys(_KEYS)
    prices = _valid_tail(closes)
    if prices.empty:
        return result
    last = float(prices.iloc[-1])
    result["last"] = _rounded(last)
    for days in (1, 5, 21):
        result[f"ret_{days}d"] = _rounded(_period_return(prices, days))
    if len(prices) >= 274:
        result["mom_12_1"] = _rounded(prices.iloc[-22] / prices.iloc[-274] - 1)

    analyzer, score = TechnicalAnalyzer(), TechnicalScore()
    frame = prices.to_frame("close")
    analyzer._compute_rsi(frame, score)
    analyzer._compute_bollinger(frame, score)
    analyzer._compute_macd(frame, score)
    result["rsi_14"] = _rounded(score.rsi)
    # The analyzer's last-valid fallback can return an older %B when today's
    # band has zero width. A current chart reading must remain unavailable.
    result["pct_b_20"] = (
        _rounded(score.bb_percent) if len(prices) >= 20 and prices.iloc[-20:].nunique() > 1 else None
    )
    result["macd_hist_pct"] = _rounded(
        score.macd_histogram / last if score.macd_histogram is not None else None
    )
    for days in (20, 50, 200):
        if len(prices) >= days:
            # Preserve full SMA precision until the requested final rounding.
            result[f"vs_sma{days}"] = _rounded(last / prices.iloc[-days:].mean() - 1)
    if len(prices) >= 252:
        result["dist_52w_high"] = _rounded(last / prices.iloc[-252:].max() - 1)
    if len(prices) >= 22:
        result["vol_21d_ann"] = _rounded(
            prices.iloc[-22:].pct_change(fill_method=None).iloc[1:].std(ddof=1) * math.sqrt(252)
        )
    if volumes is not None and len(prices) >= 21:
        recent = pd.to_numeric(volumes.reindex(prices.index[-21:]), errors="coerce")
        if recent.map(lambda value: math.isfinite(value) and value >= 0).all():
            average = recent.iloc[:-1].mean()
            if average > 0:
                result["rel_volume"] = _rounded(recent.iloc[-1] / average)
    if len(prices) >= 12:
        # compute_ut_bot only consumes prices; a fixed timestamp keeps this pure.
        candles = [MarketData(
            symbol="", open=value, high=value, low=value, close=value, volume=0,
            timestamp=datetime(1970, 1, 1, tzinfo=UTC),
        ) for value in prices]
        position = compute_ut_bot(candles).position
        result["ut_bot"] = {1: "bull", -1: "bear"}.get(position)
    return result


def chart_table(
    closes: pd.DataFrame, symbols: list[str], volumes: pd.DataFrame | None = None,
) -> dict[str, dict]:
    """Return stable symbol ordering, including unavailable requested symbols."""
    return {
        symbol: chart_reading(
            closes[symbol] if symbol in closes else pd.Series(dtype=float),
            volumes[symbol] if volumes is not None and symbol in volumes else None,
        )
        for symbol in sorted(set(symbols))
    }
