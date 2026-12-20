"""Tests for the ML pipeline: feature vector consistency, defaults, and score output.

Covers:
- Bug #1:  build_feature_vector and normalize_raw_snapshot produce the same count
- Bug #26: RSI/MFI default to neutral 0.5 (not 0.0) when None
- Bug #2:  MLModels.predict() returns meaningful scores at 60%/75% confidence
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from mrmrktkt.analysis.features import (
    FEATURE_NAMES,
    build_feature_vector,
    normalize_raw_snapshot,
)
from mrmrktkt.analysis.ml_models import ColdStartPhase, MLModels, MLScore
from mrmrktkt.analysis.regime import MarketRegime, RegimeLabel
from mrmrktkt.analysis.sentiment import SentimentScore
from mrmrktkt.analysis.technical import TechnicalScore
from mrmrktkt.data.base import EarningsInfo, FundamentalData


# ── Helpers ──────────────────────────────────────────────────────────────────


def _make_technical(**overrides) -> TechnicalScore:
    """Return a TechnicalScore with sensible defaults for all fields."""
    defaults = dict(
        rsi=55.0,
        macd_value=0.5,
        macd_signal=0.3,
        macd_histogram=0.2,
        bb_upper=110.0,
        bb_middle=100.0,
        bb_lower=90.0,
        bb_percent=0.6,
        sma_20=98.0,
        sma_50=95.0,
        sma_200=90.0,
        atr=2.5,
        volume_sma_20=1_000_000,
        volume_ratio=1.2,
        support=88.0,
        resistance=112.0,
        mfi=60.0,
        obv=5_000_000.0,
        cmf=0.15,
        vwap=99.0,
        score=0.3,
    )
    defaults.update(overrides)
    return TechnicalScore(**defaults)


def _make_fundamentals(**overrides) -> FundamentalData:
    defaults = dict(
        symbol="AAPL",
        pe_ratio=25.0,
        revenue_growth=0.12,
        debt_to_equity=1.5,
    )
    defaults.update(overrides)
    return FundamentalData(**defaults)


def _make_regime(**overrides) -> MarketRegime:
    defaults = dict(label=RegimeLabel.TRENDING_UP, score=0.5)
    defaults.update(overrides)
    return MarketRegime(**defaults)


# ── Feature Vector Consistency (Bug #1 fix) ─────────────────────────────────


class TestFeatureVectorConsistency:
    """build_feature_vector and normalize_raw_snapshot must produce the same
    number of features, and that count must equal len(FEATURE_NAMES).
    """

    def test_feature_count_matches(self):
        """build_feature_vector and normalize_raw_snapshot produce the same length."""
        tech = _make_technical()
        fund = _make_fundamentals()
        regime = _make_regime()

        vec = build_feature_vector(
            technical=tech,
            fundamentals=fund,
            earnings=None,
            sentiment=None,
            regime=regime,
            current_price=100.0,
        )

        norm = normalize_raw_snapshot(
            rsi=55.0, macd=0.5, mfi=60.0, obv=5e6, cmf=0.15,
            vwap=99.0, atr=2.5, bb_percent=0.6,
            sma_20=98.0, sma_50=95.0, sma_200=90.0,
            pe_ratio=25.0, revenue_growth=0.12, eps_surprise=0.0,
            debt_equity=1.5, news_sentiment=0.0, social_sentiment=0.0,
            regime_score=0.5, close_price=100.0,
        )

        assert len(vec) == len(norm), (
            f"build_feature_vector({len(vec)}) != normalize_raw_snapshot({len(norm)})"
        )
        assert len(vec) == len(FEATURE_NAMES)

    def test_normalize_raw_snapshot_produces_correct_count(self):
        """normalize_raw_snapshot returns exactly 25 floats."""
        result = normalize_raw_snapshot(
            rsi=50.0, macd=0.0, mfi=50.0, obv=0.0, cmf=0.0,
            vwap=100.0, atr=1.0, bb_percent=0.5,
            sma_20=100.0, sma_50=100.0, sma_200=100.0,
            pe_ratio=20.0, revenue_growth=0.0, eps_surprise=0.0,
            debt_equity=1.0, news_sentiment=0.0, social_sentiment=0.0,
            regime_score=0.0, close_price=100.0,
        )
        assert len(result) == len(FEATURE_NAMES)

    def test_build_feature_vector_length(self):
        """build_feature_vector returns exactly len(FEATURE_NAMES) elements."""
        tech = _make_technical()
        fund = _make_fundamentals()
        regime = _make_regime()
        sentiment = SentimentScore(news_score=0.3, social_score=0.1, score=0.2)

        vec = build_feature_vector(
            technical=tech,
            fundamentals=fund,
            earnings=EarningsInfo(symbol="AAPL", last_eps_surprise=0.05),
            sentiment=sentiment,
            regime=regime,
            current_price=150.0,
        )

        assert vec.shape == (len(FEATURE_NAMES),)
        assert vec.dtype == np.float64


# ── Feature Defaults (Bug #26 fix) ──────────────────────────────────────────


class TestFeatureDefaults:
    """When RSI/MFI are None the normalized feature must be 0.5 (neutral),
    not 0.0 which would indicate oversold / no money flow.
    """

    def test_rsi_default_is_neutral(self):
        """RSI=None produces rsi_norm=0.5 in the feature vector."""
        tech = _make_technical(rsi=None)
        fund = _make_fundamentals()
        regime = _make_regime()

        vec = build_feature_vector(
            technical=tech,
            fundamentals=fund,
            earnings=None,
            sentiment=None,
            regime=regime,
            current_price=100.0,
        )

        rsi_index = FEATURE_NAMES.index("rsi_norm")
        assert vec[rsi_index] == pytest.approx(0.5, abs=1e-9), (
            f"RSI=None should default to 0.5 (neutral), got {vec[rsi_index]}"
        )

    def test_mfi_default_is_neutral(self):
        """MFI=None produces mfi_norm=0.5 in the feature vector."""
        tech = _make_technical(mfi=None)
        fund = _make_fundamentals()
        regime = _make_regime()

        vec = build_feature_vector(
            technical=tech,
            fundamentals=fund,
            earnings=None,
            sentiment=None,
            regime=regime,
            current_price=100.0,
        )

        mfi_index = FEATURE_NAMES.index("mfi_norm")
        assert vec[mfi_index] == pytest.approx(0.5, abs=1e-9), (
            f"MFI=None should default to 0.5 (neutral), got {vec[mfi_index]}"
        )


# ── ML Score Output (Bug #2 fix) ────────────────────────────────────────────


class TestMLScoreOutput:
    """MLModels.predict() should return meaningful (non-near-zero) scores
    when the direction model reports 60% or 75% confidence.
    """

    def _make_ml_models_with_mock(self, up_prob: float, vol_pred: float = 0.02) -> MLModels:
        """Create an MLModels instance with mocked trained models."""
        models = MLModels()

        # Mock direction model
        mock_dir_model = MagicMock()
        mock_dir_model.predict_proba.return_value = np.array(
            [[1.0 - up_prob, up_prob]]
        )
        models._direction_model._model = mock_dir_model
        models._direction_model._trained = True

        # Mock volatility model
        mock_vol_model = MagicMock()
        mock_vol_model.predict.return_value = np.array([vol_pred])
        models._volatility_model._model = mock_vol_model
        models._volatility_model._trained = True

        return models

    def test_predict_60pct_confidence_meaningful_score(self):
        """60% up probability should produce composite score > 0.1."""
        models = self._make_ml_models_with_mock(up_prob=0.6)
        features = np.random.randn(len(FEATURE_NAMES))

        result = models.predict(symbol="AAPL", days_of_data=60, features=features)

        assert isinstance(result, MLScore)
        assert result.cold_start_phase == ColdStartPhase.READY
        # With the (prob - 0.5) * 2.5 mapping, 0.6 -> direction_score = 0.25
        # composite = 0.25 * 0.8 + vol_adjustment * 0.2 => should be > 0.1
        assert result.score > 0.1, (
            f"60% confidence should produce score > 0.1, got {result.score}"
        )

    def test_predict_75pct_confidence_strong_score(self):
        """75% up probability should produce composite score > 0.35."""
        models = self._make_ml_models_with_mock(up_prob=0.75)
        features = np.random.randn(len(FEATURE_NAMES))

        result = models.predict(symbol="AAPL", days_of_data=60, features=features)

        assert isinstance(result, MLScore)
        # With (0.75 - 0.5) * 2.5 = 0.625 direction_score
        # composite = 0.625 * 0.8 + vol * 0.2 => should be > 0.35
        assert result.score > 0.35, (
            f"75% confidence should produce score > 0.35, got {result.score}"
        )

    def test_predict_50pct_confidence_near_zero(self):
        """50% up probability (coin flip) should produce score near 0."""
        models = self._make_ml_models_with_mock(up_prob=0.5)
        features = np.random.randn(len(FEATURE_NAMES))

        result = models.predict(symbol="AAPL", days_of_data=60, features=features)

        assert isinstance(result, MLScore)
        # (0.5 - 0.5) * 2.5 = 0.0 direction, composite near 0
        assert abs(result.direction_score) < 0.01, (
            f"50% confidence direction_score should be ~0, got {result.direction_score}"
        )
        # Composite may have a small vol adjustment but should be close to 0
        assert abs(result.score) < 0.15, (
            f"50% confidence composite should be near 0, got {result.score}"
        )

    def test_predict_cold_start_returns_neutral(self):
        """During cold start (< 15 days data), score should be 0."""
        models = MLModels()  # untrained

        result = models.predict(symbol="AAPL", days_of_data=5)

        assert result.cold_start_phase == ColdStartPhase.COLLECTING
        assert result.score == 0.0
        assert result.direction_score == 0.0

    def test_predict_no_data_returns_neutral(self):
        """With 0 days of data, phase should be NO_DATA, score 0."""
        models = MLModels()

        result = models.predict(symbol="AAPL", days_of_data=0)

        assert result.cold_start_phase == ColdStartPhase.NO_DATA
        assert result.score == 0.0
