# tests/test_ml_real.py
"""Tests for real ML models: training, prediction, walk-forward validation.

This file tests the XGBoost-backed models added in Phase 6 Task 1.
Existing tests in test_ml_models.py are NOT modified.
"""
import numpy as np
import pytest

from mrmrktkt.analysis.ml_models import (
    ColdStartPhase,
    MLModels,
    MLScore,
    PriceDirectionModel,
    VolatilityModel,
    WalkForwardResult,
)


# --------------------------------------------------------------------------- #
# Synthetic data helpers
# --------------------------------------------------------------------------- #


def _make_training_data(n: int = 200, seed: int = 42):
    """Generate synthetic feature matrix and labels for testing.

    Features mimic: RSI, MACD, MFI, OBV, CMF, VWAP, ATR, BB%,
    SMA_20, SMA_50, SMA_200, PE, revenue_growth, EPS_surprise,
    debt_equity, news_sentiment, social_sentiment, regime_score,
    sentiment_velocity, corr_vix_20d, corr_btc_20d,
    symbol_win_rate, symbol_avg_pnl, symbol_sl_hit_rate, symbol_trade_count_norm.
    """
    rng = np.random.default_rng(seed)
    n_features = 27
    X = rng.standard_normal((n, n_features))
    # Direction labels: 1 if first feature > 0 (with noise), else 0
    direction_labels = (X[:, 0] + rng.normal(0, 0.3, n) > 0).astype(int)
    # Volatility targets: positive floats
    vol_targets = np.abs(X[:, 6]) * 2 + rng.uniform(0.5, 2.0, n)
    return X, direction_labels, vol_targets


# --------------------------------------------------------------------------- #
# PriceDirectionModel tests
# --------------------------------------------------------------------------- #


class TestPriceDirectionModel:
    def test_untrained_returns_neutral(self):
        model = PriceDirectionModel()
        assert not model.is_trained
        result = model.predict(np.zeros(27))
        assert result == 0.5  # neutral default when untrained

    def test_train_and_predict(self):
        X, y, _ = _make_training_data(200)
        model = PriceDirectionModel()
        model.train(X, y)
        assert model.is_trained

        prob = model.predict(X[0])
        assert 0.0 <= prob <= 1.0

    def test_predict_batch(self):
        X, y, _ = _make_training_data(200)
        model = PriceDirectionModel()
        model.train(X, y)

        probs = model.predict_batch(X[:10])
        assert len(probs) == 10
        assert all(0.0 <= p <= 1.0 for p in probs)

    def test_feature_importances(self):
        X, y, _ = _make_training_data(200)
        model = PriceDirectionModel()
        model.train(X, y)
        importances = model.feature_importances()
        assert len(importances) == 27
        assert all(v >= 0 for v in importances)


# --------------------------------------------------------------------------- #
# VolatilityModel tests
# --------------------------------------------------------------------------- #


class TestVolatilityModel:
    def test_untrained_returns_default(self):
        model = VolatilityModel()
        assert not model.is_trained
        result = model.predict(np.zeros(27))
        assert result == 0.02  # default volatility when untrained

    def test_train_and_predict(self):
        X, _, vol = _make_training_data(200)
        model = VolatilityModel()
        model.train(X, vol)
        assert model.is_trained

        predicted_vol = model.predict(X[0])
        assert predicted_vol >= 0.0

    def test_predict_batch(self):
        X, _, vol = _make_training_data(200)
        model = VolatilityModel()
        model.train(X, vol)

        preds = model.predict_batch(X[:10])
        assert len(preds) == 10
        assert all(v >= 0.0 for v in preds)


# --------------------------------------------------------------------------- #
# Walk-forward validation tests
# --------------------------------------------------------------------------- #


class TestWalkForward:
    def test_walk_forward_direction(self):
        X, y, _ = _make_training_data(300)
        model = PriceDirectionModel()
        results = model.walk_forward(
            X, y, train_months=6, val_months=1, step_days=30
        )
        assert len(results) > 0
        for r in results:
            assert 0.0 <= r.accuracy <= 1.0
            assert r.train_size > 0
            assert r.val_size > 0

    def test_walk_forward_volatility(self):
        X, _, vol = _make_training_data(300)
        model = VolatilityModel()
        results = model.walk_forward(
            X, vol, train_months=6, val_months=1, step_days=30
        )
        assert len(results) > 0
        for r in results:
            assert r.mae >= 0.0
            assert r.train_size > 0


# --------------------------------------------------------------------------- #
# MLModels integration tests
# --------------------------------------------------------------------------- #


class TestMLModelsIntegration:
    def test_cold_start_returns_neutral(self):
        ml = MLModels()
        score = ml.predict("AAPL", days_of_data=5)
        assert score.score == 0.0
        assert score.cold_start_phase == ColdStartPhase.COLLECTING
        assert score.cold_start_active

    def test_cold_start_no_data(self):
        ml = MLModels()
        score = ml.predict("AAPL", days_of_data=0)
        assert score.cold_start_phase == ColdStartPhase.NO_DATA
        assert score.score == 0.0

    def test_with_trained_models(self):
        X, direction_y, vol_y = _make_training_data(200)
        ml = MLModels()
        ml.train(X, direction_y, vol_y)

        score = ml.predict("AAPL", days_of_data=31, features=X[0])
        assert score.cold_start_phase == ColdStartPhase.READY
        assert not score.cold_start_active
        assert -1.0 <= score.direction_score <= 1.0
        assert score.volatility_score >= 0.0
        assert score.confidence > 0.0
        assert -1.0 <= score.score <= 1.0

    def test_training_phase_partial_weight(self):
        X, direction_y, vol_y = _make_training_data(200)
        ml = MLModels()
        ml.train(X, direction_y, vol_y)

        score = ml.predict("AAPL", days_of_data=20, features=X[0])
        assert score.cold_start_phase == ColdStartPhase.TRAINING
        assert 0.05 <= score.suggested_weight <= 0.10

    def test_predict_without_features_in_ready_phase(self):
        """If model is trained but no features passed, return neutral."""
        X, direction_y, vol_y = _make_training_data(200)
        ml = MLModels()
        ml.train(X, direction_y, vol_y)

        score = ml.predict("AAPL", days_of_data=31)
        assert score.score == 0.0  # no features -> neutral

    def test_suggested_weight_phases(self):
        """Verify suggested_weight across all cold start phases."""
        assert MLScore(cold_start_phase=ColdStartPhase.NO_DATA).suggested_weight == 0.0
        assert MLScore(cold_start_phase=ColdStartPhase.COLLECTING, days_of_data=10).suggested_weight == 0.0
        s = MLScore(cold_start_phase=ColdStartPhase.TRAINING, days_of_data=15)
        assert 0.04 <= s.suggested_weight <= 0.06
        s = MLScore(cold_start_phase=ColdStartPhase.TRAINING, days_of_data=30)
        assert 0.09 <= s.suggested_weight <= 0.11
        assert MLScore(cold_start_phase=ColdStartPhase.READY).suggested_weight == 0.15
