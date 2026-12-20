# tests/test_greeks.py
import math
import pytest
from datetime import datetime, timezone, timedelta

from mrmrktkt.data.base import OptionsChain
from mrmrktkt.analysis.greeks import (
    GreeksAnalyzer,
    GreeksAnalysis,
    OptionGreeks,
    DTERecommendation,
)


def _sample_iv_history() -> list[float]:
    """52 weeks of IV values ranging from 0.15 to 0.55."""
    import random
    random.seed(42)
    return [0.15 + random.random() * 0.40 for _ in range(252)]


def _sample_options_chain() -> OptionsChain:
    """A simple options chain with calls and puts."""
    expiry = datetime.now(timezone.utc) + timedelta(days=35)
    return OptionsChain(
        symbol="AAPL",
        expiration=expiry,
        calls=[
            {
                "strike": 190.0,
                "bid": 8.50,
                "ask": 8.80,
                "last": 8.65,
                "volume": 1200,
                "open_interest": 5000,
                "implied_volatility": 0.28,
                "delta": 0.65,
                "gamma": 0.04,
                "theta": -0.08,
                "vega": 0.15,
            },
            {
                "strike": 195.0,
                "bid": 5.20,
                "ask": 5.50,
                "last": 5.35,
                "volume": 3500,
                "open_interest": 12000,
                "implied_volatility": 0.30,
                "delta": 0.50,
                "gamma": 0.05,
                "theta": -0.10,
                "vega": 0.18,
            },
            {
                "strike": 200.0,
                "bid": 2.80,
                "ask": 3.10,
                "last": 2.95,
                "volume": 2000,
                "open_interest": 8000,
                "implied_volatility": 0.32,
                "delta": 0.35,
                "gamma": 0.04,
                "theta": -0.07,
                "vega": 0.14,
            },
        ],
        puts=[
            {
                "strike": 190.0,
                "bid": 3.00,
                "ask": 3.30,
                "last": 3.15,
                "volume": 800,
                "open_interest": 3000,
                "implied_volatility": 0.29,
                "delta": -0.35,
                "gamma": 0.04,
                "theta": -0.07,
                "vega": 0.14,
            },
            {
                "strike": 195.0,
                "bid": 5.40,
                "ask": 5.70,
                "last": 5.55,
                "volume": 2500,
                "open_interest": 9000,
                "implied_volatility": 0.30,
                "delta": -0.50,
                "gamma": 0.05,
                "theta": -0.10,
                "vega": 0.18,
            },
        ],
    )


def test_greeks_analysis_dataclass():
    analysis = GreeksAnalysis(
        iv_rank=65.0,
        iv_percentile=72.0,
        current_iv=0.30,
        iv_52w_high=0.55,
        iv_52w_low=0.15,
        atm_greeks=OptionGreeks(
            delta=0.50, gamma=0.05, theta=-0.10, vega=0.18
        ),
    )
    assert 0 <= analysis.iv_rank <= 100
    assert 0 <= analysis.iv_percentile <= 100


def test_iv_rank_calculation():
    analyzer = GreeksAnalyzer()
    iv_history = _sample_iv_history()
    current_iv = 0.35
    rank = analyzer.compute_iv_rank(current_iv, iv_history)
    assert 0.0 <= rank <= 100.0


def test_iv_rank_at_extremes():
    analyzer = GreeksAnalyzer()
    history = [0.20, 0.25, 0.30, 0.35, 0.40]
    # Current IV at the high end
    rank_high = analyzer.compute_iv_rank(0.40, history)
    assert rank_high == 100.0
    # Current IV at the low end
    rank_low = analyzer.compute_iv_rank(0.20, history)
    assert rank_low == 0.0


def test_iv_percentile_calculation():
    analyzer = GreeksAnalyzer()
    iv_history = _sample_iv_history()
    current_iv = 0.35
    percentile = analyzer.compute_iv_percentile(current_iv, iv_history)
    assert 0.0 <= percentile <= 100.0


def test_analyze_chain():
    analyzer = GreeksAnalyzer()
    chain = _sample_options_chain()
    iv_history = _sample_iv_history()
    result = analyzer.analyze(chain, iv_history, underlying_price=195.0)
    assert isinstance(result, GreeksAnalysis)
    assert result.iv_rank is not None
    assert result.iv_percentile is not None
    assert result.atm_greeks is not None
    assert result.atm_greeks.delta is not None


def test_dte_recommendation_sell_premium():
    analyzer = GreeksAnalyzer()
    rec = analyzer.recommend_dte("sell_premium")
    assert isinstance(rec, DTERecommendation)
    assert rec.min_dte == 30
    assert rec.max_dte == 45


def test_dte_recommendation_buy_directional():
    analyzer = GreeksAnalyzer()
    rec = analyzer.recommend_dte("buy_directional")
    assert rec.min_dte == 14
    assert rec.max_dte == 30


def test_dte_recommendation_earnings_play():
    analyzer = GreeksAnalyzer()
    rec = analyzer.recommend_dte("earnings_play")
    assert rec.strategy == "earnings_play"


def test_dte_recommendation_debit_spread():
    analyzer = GreeksAnalyzer()
    rec = analyzer.recommend_dte("debit_spread")
    assert rec.min_dte == 30
    assert rec.max_dte == 60


def test_dte_recommendation_protective_put():
    analyzer = GreeksAnalyzer()
    rec = analyzer.recommend_dte("protective_put")
    assert rec.min_dte == 60
    assert rec.max_dte == 90


def test_analyze_empty_chain():
    analyzer = GreeksAnalyzer()
    chain = OptionsChain(
        symbol="EMPTY",
        expiration=datetime.now(timezone.utc) + timedelta(days=30),
        calls=[],
        puts=[],
    )
    result = analyzer.analyze(chain, [], underlying_price=100.0)
    assert result.atm_greeks is None
    assert result.iv_rank is None
