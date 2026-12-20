# tests/test_features.py
"""Tests for normalized ML feature vector builder."""
import math

import numpy as np
import pytest

from mrmrktkt.analysis.features import FEATURE_NAMES, build_feature_vector
from mrmrktkt.analysis.technical import TechnicalScore
from mrmrktkt.analysis.sentiment import SentimentScore
from mrmrktkt.analysis.regime import MarketRegime
from mrmrktkt.data.base import FundamentalData, EarningsInfo


def _make_technical(**overrides) -> TechnicalScore:
    """Build a TechnicalScore with sensible defaults and optional overrides."""
    defaults = dict(
        rsi=50.0,
        macd_value=0.5,
        mfi=50.0,
        obv=500_000.0,
        cmf=0.1,
        vwap=150.0,
        atr=3.0,
        bb_percent=0.5,
        sma_20=148.0,
        sma_50=145.0,
        sma_200=140.0,
        score=0.3,
    )
    defaults.update(overrides)
    return TechnicalScore(**defaults)


def _make_fundamentals(**overrides) -> FundamentalData:
    defaults = dict(
        symbol="TEST",
        pe_ratio=25.0,
        revenue_growth=0.15,
        debt_to_equity=1.2,
    )
    defaults.update(overrides)
    return FundamentalData(**defaults)


def _make_regime(**overrides) -> MarketRegime:
    defaults = dict(score=0.3)
    defaults.update(overrides)
    return MarketRegime(**defaults)


def _make_sentiment(**overrides) -> SentimentScore:
    defaults = dict(news_score=0.2, social_score=-0.1, score=0.1)
    defaults.update(overrides)
    return SentimentScore(**defaults)


def _build(**overrides):
    """Shorthand: build feature vector with defaults and overrides.

    Accepts ``technical``, ``fundamentals``, ``earnings``, ``sentiment``,
    ``regime``, ``current_price`` keys.
    """
    kw = dict(
        technical=_make_technical(),
        fundamentals=_make_fundamentals(),
        earnings=None,
        sentiment=_make_sentiment(),
        regime=_make_regime(),
        current_price=150.0,
    )
    kw.update(overrides)
    return build_feature_vector(**kw)


# ---------- Core shape and type ----------


def test_feature_vector_length():
    """Feature vector must always be exactly 25 elements."""
    vec = _build()
    assert vec.shape == (len(FEATURE_NAMES),)
    assert vec.dtype == np.float64


def test_feature_names_match_vector_length():
    """FEATURE_NAMES list must have one name per element."""
    assert len(FEATURE_NAMES) == 27


# ---------- Price-relative normalization ----------


def test_price_level_features_are_relative():
    """Stocks at different price levels with identical SMA *ratios* should
    produce the same price-relative features.

    AAPL at $150 with SMA-20=$148 has the same price/SMA ratio as a
    hypothetical stock at $400 with SMA-20=$394.67 (same ratio 150/148).
    """
    ratio_sma20 = 150.0 / 148.0
    ratio_sma50 = 150.0 / 145.0
    ratio_sma200 = 150.0 / 140.0
    ratio_vwap = 150.0 / 150.0

    # AAPL-like stock at $150
    tech_aapl = _make_technical(
        sma_20=148.0, sma_50=145.0, sma_200=140.0, vwap=150.0, atr=3.0,
    )
    vec_aapl = _build(technical=tech_aapl, current_price=150.0)

    # MSFT-like stock at $400, same ratios
    price_msft = 400.0
    tech_msft = _make_technical(
        sma_20=price_msft / ratio_sma20,
        sma_50=price_msft / ratio_sma50,
        sma_200=price_msft / ratio_sma200,
        vwap=price_msft / ratio_vwap,
        atr=3.0 * (price_msft / 150.0),  # same ATR % of price
    )
    vec_msft = _build(technical=tech_msft, current_price=price_msft)

    # Price-relative indices: vwap(5), atr(6), sma20(8), sma50(9), sma200(10)
    for idx in [5, 6, 8, 9, 10]:
        assert abs(vec_aapl[idx] - vec_msft[idx]) < 1e-6, (
            f"Feature {FEATURE_NAMES[idx]} (idx={idx}) differs: "
            f"AAPL={vec_aapl[idx]:.6f}, MSFT={vec_msft[idx]:.6f}"
        )


# ---------- Individual normalization checks ----------


def test_rsi_normalized_0_to_1():
    """RSI 70 -> 0.7, RSI 30 -> 0.3."""
    vec70 = _build(technical=_make_technical(rsi=70.0))
    assert abs(vec70[0] - 0.7) < 1e-9

    vec30 = _build(technical=_make_technical(rsi=30.0))
    assert abs(vec30[0] - 0.3) < 1e-9


def test_mfi_normalized_0_to_1():
    """MFI 80 -> 0.8."""
    vec = _build(technical=_make_technical(mfi=80.0))
    assert abs(vec[2] - 0.8) < 1e-9


def test_obv_bounded():
    """Very large OBV values are bounded via tanh to [-1, 1]."""
    # Huge positive OBV
    vec_big = _build(technical=_make_technical(obv=1e12))
    assert -1.0 <= vec_big[3] <= 1.0
    assert vec_big[3] > 0.99  # tanh(1e6) ~ 1.0

    # Huge negative OBV
    vec_neg = _build(technical=_make_technical(obv=-1e12))
    assert -1.0 <= vec_neg[3] <= 1.0
    assert vec_neg[3] < -0.99

    # Zero OBV
    vec_zero = _build(technical=_make_technical(obv=0.0))
    assert abs(vec_zero[3]) < 1e-6


def test_atr_as_percentage():
    """ATR=$3 on $150 stock -> 0.02."""
    vec = _build(
        technical=_make_technical(atr=3.0),
        current_price=150.0,
    )
    assert abs(vec[6] - 0.02) < 1e-9


def test_pe_ratio_capped():
    """PE of 500 is capped to 1.0 (min(500,100)/100)."""
    vec = _build(fundamentals=_make_fundamentals(pe_ratio=500.0))
    assert abs(vec[11] - 1.0) < 1e-9


def test_pe_ratio_normal():
    """PE of 25 -> 0.25."""
    vec = _build(fundamentals=_make_fundamentals(pe_ratio=25.0))
    assert abs(vec[11] - 0.25) < 1e-9


def test_debt_equity_normalized():
    """D/E of 2.5 -> 0.5, D/E of 10 capped -> 1.0."""
    vec25 = _build(fundamentals=_make_fundamentals(debt_to_equity=2.5))
    assert abs(vec25[14] - 0.5) < 1e-9

    vec10 = _build(fundamentals=_make_fundamentals(debt_to_equity=10.0))
    assert abs(vec10[14] - 1.0) < 1e-9


def test_revenue_growth_capped():
    """Revenue growth capped to [-1, 1]."""
    vec_high = _build(fundamentals=_make_fundamentals(revenue_growth=5.0))
    assert abs(vec_high[12] - 1.0) < 1e-9

    vec_low = _build(fundamentals=_make_fundamentals(revenue_growth=-3.0))
    assert abs(vec_low[12] - (-1.0)) < 1e-9


def test_eps_surprise_capped():
    """EPS surprise capped to [-1, 1]."""
    earnings = EarningsInfo(symbol="TEST", last_eps_surprise=5.0)
    vec = _build(earnings=earnings)
    assert abs(vec[13] - 1.0) < 1e-9

    earnings_neg = EarningsInfo(symbol="TEST", last_eps_surprise=-5.0)
    vec_neg = _build(earnings=earnings_neg)
    assert abs(vec_neg[13] - (-1.0)) < 1e-9


def test_macd_tanh_bounded():
    """MACD normalized via tanh to [-1, 1]."""
    vec_big = _build(technical=_make_technical(macd_value=100.0))
    assert -1.0 <= vec_big[1] <= 1.0
    assert vec_big[1] > 0.99

    vec_neg = _build(technical=_make_technical(macd_value=-100.0))
    assert -1.0 <= vec_neg[1] <= 1.0
    assert vec_neg[1] < -0.99


def test_price_to_sma_ratio_above():
    """Price above SMA -> ratio > 1.0."""
    vec = _build(
        technical=_make_technical(sma_20=140.0),
        current_price=150.0,
    )
    expected = 150.0 / 140.0
    assert abs(vec[8] - expected) < 1e-9


def test_price_to_sma_ratio_below():
    """Price below SMA -> ratio < 1.0."""
    vec = _build(
        technical=_make_technical(sma_20=160.0),
        current_price=150.0,
    )
    expected = 150.0 / 160.0
    assert abs(vec[8] - expected) < 1e-9


def test_price_to_vwap_ratio():
    """VWAP ratio = price / vwap."""
    vec = _build(
        technical=_make_technical(vwap=148.0),
        current_price=150.0,
    )
    expected = 150.0 / 148.0
    assert abs(vec[5] - expected) < 1e-9


# ---------- None / missing value safety ----------


def test_none_defaults_are_safe():
    """All None inputs produce valid array with no NaN or Inf."""
    tech = TechnicalScore()  # all fields None except score=0.0
    fund = FundamentalData(symbol="TEST")  # all None
    regime = MarketRegime()  # defaults

    vec = build_feature_vector(
        technical=tech,
        fundamentals=fund,
        earnings=None,
        sentiment=None,
        regime=regime,
        current_price=100.0,
    )

    assert vec.shape == (len(FEATURE_NAMES),)
    assert not np.any(np.isnan(vec)), f"NaN in feature vector: {vec}"
    assert not np.any(np.isinf(vec)), f"Inf in feature vector: {vec}"


def test_zero_price_no_crash():
    """current_price=0 should not cause division by zero."""
    vec = _build(current_price=0.0)
    assert vec.shape == (len(FEATURE_NAMES),)
    assert not np.any(np.isnan(vec))
    assert not np.any(np.isinf(vec))


def test_none_sma_gives_ratio_one():
    """When SMA is None (defaulting to 0), ratio should be 1.0 (neutral)."""
    tech = _make_technical(sma_20=None, sma_50=None, sma_200=None, vwap=None)
    vec = _build(technical=tech, current_price=150.0)

    # SMA None -> raw 0.0 -> condition "sma > 0" false -> 1.0
    for idx in [5, 8, 9, 10]:  # vwap, sma20, sma50, sma200
        assert abs(vec[idx] - 1.0) < 1e-9, (
            f"Feature {FEATURE_NAMES[idx]} should be 1.0 for None input, got {vec[idx]}"
        )


# ---------- Sentiment and regime pass-through ----------


def test_sentiment_passthrough():
    """News and social sentiment should pass through unchanged."""
    sent = _make_sentiment(news_score=0.75, social_score=-0.5)
    vec = _build(sentiment=sent)
    assert abs(vec[15] - 0.75) < 1e-9
    assert abs(vec[16] - (-0.5)) < 1e-9


def test_regime_passthrough():
    """Regime score passes through unchanged."""
    vec = _build(regime=_make_regime(score=-0.6))
    assert abs(vec[17] - (-0.6)) < 1e-9


# ---------- New cross-signal and cross-asset features ----------


def test_sentiment_velocity_default_zero():
    """Without explicit sentiment_velocity, feature 18 defaults to 0."""
    vec = _build()
    assert abs(vec[18]) < 1e-9


def test_sentiment_velocity_passthrough():
    """Sentiment velocity passes through with [-2, 2] clamping."""
    vec = _build(sentiment_velocity=0.5)
    assert abs(vec[18] - 0.5) < 1e-9

    vec_clamped = _build(sentiment_velocity=5.0)
    assert abs(vec_clamped[18] - 2.0) < 1e-9

    vec_neg = _build(sentiment_velocity=-3.0)
    assert abs(vec_neg[18] - (-2.0)) < 1e-9


def test_corr_vix_default_zero():
    """Without explicit corr_vix, feature 19 defaults to 0."""
    vec = _build()
    assert abs(vec[19]) < 1e-9


def test_corr_btc_default_zero():
    """Without explicit corr_btc, feature 20 defaults to 0."""
    vec = _build()
    assert abs(vec[20]) < 1e-9


def test_correlation_passthrough():
    """Correlation values pass through unchanged."""
    vec = _build(corr_vix=0.85, corr_btc=-0.3)
    assert abs(vec[19] - 0.85) < 1e-9
    assert abs(vec[20] - (-0.3)) < 1e-9
