# mrmrktkt/analysis/ml_models.py
"""ML models: XGBoost price direction and volatility prediction.

Two models:
- PriceDirectionModel: XGBoost classifier predicting next-day up/down
  probability from 18 technical + fundamental features.
- VolatilityModel: XGBoost regressor predicting expected move range
  from historical vol + sentiment features.

Walk-forward validation: train on 6-month windows, validate on the
next 1-month, stepping forward 30 days at a time.

Cold start behavior (from spec):
- Days 0-14: score=0.0, weight=0.0
- Days 15-30: score from model if trained, weight ramps 0.05->0.10
- Day 30+: full predictions, weight=0.15
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import joblib
import numpy as np
from numpy.typing import NDArray
from xgboost import XGBClassifier, XGBRegressor

from mrmrktkt.analysis.features import FEATURE_NAMES  # canonical source of truth

logger = logging.getLogger(__name__)

# Walk-forward constants
_TRADING_DAYS_PER_MONTH = 21


class ColdStartPhase(StrEnum):
    """Cold start phases from spec."""

    NO_DATA = "no_data"  # Day 0
    COLLECTING = "collecting"  # Days 1-14
    TRAINING = "training"  # Days 15-30
    READY = "ready"  # Day 30+


@dataclass
class MLScore:
    """ML prediction output."""

    direction_score: float = 0.0  # predicted up/down: -1.0 to +1.0
    volatility_score: float = 0.0  # expected volatility: 0.0 to 1.0
    confidence: float = 0.0  # model confidence: 0.0 to 1.0
    cold_start_phase: ColdStartPhase = ColdStartPhase.NO_DATA
    days_of_data: int = 0

    # Composite score: -1.0 to +1.0 (neutral during cold start)
    score: float = 0.0

    @property
    def cold_start_active(self) -> bool:
        """True if the ML model is still in cold start (not ready)."""
        return self.cold_start_phase != ColdStartPhase.READY

    @property
    def suggested_weight(self) -> float:
        """Suggested weight for this ML component based on cold start phase.

        From spec:
        - Days 1-14: 0.0 (weight redistributed to technical/fundamental)
        - Days 15-30: gradually increases from 0.05 to 0.10
        - Day 30+: full 0.15 weight
        """
        if self.cold_start_phase in (
            ColdStartPhase.NO_DATA,
            ColdStartPhase.COLLECTING,
        ):
            return 0.0
        if self.cold_start_phase == ColdStartPhase.TRAINING:
            # Linear interpolation: day 15 -> 0.05, day 30 -> 0.10
            progress = min(1.0, max(0.0, (self.days_of_data - 15) / 15.0))
            return round(0.05 + progress * 0.05, 4)
        # READY
        return 0.15


@dataclass
class WalkForwardResult:
    """Result of one walk-forward validation window."""

    window_index: int
    train_size: int
    val_size: int
    accuracy: float = 0.0  # classification accuracy (direction model)
    mae: float = 0.0  # mean absolute error (volatility model)


class PriceDirectionModel:
    """XGBoost classifier: predicts probability of next-day price increase.

    Features: 18-dimensional vector (see FEATURE_NAMES).
    Output: probability in [0.0, 1.0] where >0.5 = up, <0.5 = down.
    """

    def __init__(
        self,
        n_estimators: int = 100,
        max_depth: int = 4,
        learning_rate: float = 0.1,
        scale_pos_weight: float = 1.0,
    ) -> None:
        self.n_estimators = n_estimators
        self.max_depth = max_depth
        self.learning_rate = learning_rate
        self.scale_pos_weight = scale_pos_weight
        self._model = XGBClassifier(
            n_estimators=n_estimators,
            max_depth=max_depth,
            learning_rate=learning_rate,
            subsample=0.8,
            colsample_bytree=0.8,
            min_child_weight=5,
            reg_alpha=0.1,
            reg_lambda=1.5,
            scale_pos_weight=scale_pos_weight,
            eval_metric="logloss",
            verbosity=0,
        )
        self._trained = False

    def get_xgb_params(self) -> dict:
        """Return the XGBoost hyperparameters used by this model.

        Used by the training metadata sidecar to record the exact params
        alongside the saved model.
        """
        return {
            "n_estimators": self.n_estimators,
            "max_depth": self.max_depth,
            "learning_rate": self.learning_rate,
            "subsample": 0.8,
            "colsample_bytree": 0.8,
            "min_child_weight": 5,
            "reg_alpha": 0.1,
            "reg_lambda": 1.5,
            "scale_pos_weight": self.scale_pos_weight,
            "eval_metric": "logloss",
        }

    @property
    def is_trained(self) -> bool:
        return self._trained

    def train(self, X: NDArray, y: NDArray) -> None:
        """Train the direction model.

        Args:
            X: Feature matrix, shape (n_samples, 18).
            y: Binary labels, 1=up, 0=down.
        """
        self._model.fit(X, y)
        self._trained = True
        logger.info(
            "PriceDirectionModel trained on %d samples", len(y)
        )

    def predict(self, features: NDArray) -> float:
        """Predict probability of price going up.

        Args:
            features: 1-D array of shape (27,).

        Returns:
            Probability in [0.0, 1.0].
        """
        if not self._trained or self._model is None:
            return 0.5
        X = features.reshape(1, -1)
        # Handle feature shape mismatch (model trained on different vector size)
        expected = getattr(self._model, "n_features_in_", None)
        if isinstance(expected, int) and X.shape[1] != expected:
            if X.shape[1] < expected:
                X = np.pad(X, ((0, 0), (0, expected - X.shape[1])), constant_values=0.5)
            else:
                X = X[:, :expected]
        proba = self._model.predict_proba(X)[0]
        # proba is [prob_class_0, prob_class_1]; class 1 = up
        return float(proba[1])

    def predict_batch(self, X: NDArray) -> list[float]:
        """Predict for multiple samples."""
        if not self._trained:
            raise RuntimeError("PriceDirectionModel not trained")
        probas = self._model.predict_proba(X)
        return [float(p[1]) for p in probas]

    def feature_importances(self) -> list[float]:
        """Return feature importances from the trained model."""
        if not self._trained:
            raise RuntimeError("PriceDirectionModel not trained")
        return self._model.feature_importances_.tolist()

    def walk_forward(
        self,
        X: NDArray,
        y: NDArray,
        train_months: int = 6,
        val_months: int = 1,
        step_days: int = 30,
    ) -> list[WalkForwardResult]:
        """Walk-forward validation.

        Train on rolling window, validate on next window, step forward.

        Args:
            X: Full feature matrix.
            y: Full label vector.
            train_months: Training window in months (approx 21 trading days/month).
            val_months: Validation window in months.
            step_days: Days to step forward between windows.
        """
        train_size = train_months * _TRADING_DAYS_PER_MONTH
        val_size = val_months * _TRADING_DAYS_PER_MONTH
        total = len(X)
        results: list[WalkForwardResult] = []
        idx = 0
        start = 0

        while start + train_size + val_size <= total:
            train_end = start + train_size
            val_end = train_end + val_size

            X_train, y_train = X[start:train_end], y[start:train_end]
            X_val, y_val = X[train_end:val_end], y[train_end:val_end]

            # Compute per-window scale_pos_weight so walk-forward mirrors
            # the full-dataset class-balance correction.
            n_pos_w = int((y_train == 1).sum())
            n_neg_w = int((y_train == 0).sum())
            spw = (n_neg_w / n_pos_w) if n_pos_w > 0 else 1.0

            model = PriceDirectionModel(
                n_estimators=self._model.n_estimators,
                max_depth=self._model.max_depth,
                learning_rate=self._model.learning_rate,
                scale_pos_weight=spw,
            )
            model.train(X_train, y_train)

            preds = model._model.predict(X_val)
            accuracy = float(np.mean(preds == y_val))

            results.append(WalkForwardResult(
                window_index=idx,
                train_size=len(X_train),
                val_size=len(X_val),
                accuracy=accuracy,
            ))

            start += step_days
            idx += 1

        logger.info(
            "Walk-forward validation: %d windows, avg accuracy=%.3f",
            len(results),
            np.mean([r.accuracy for r in results]) if results else 0.0,
        )
        return results


class VolatilityModel:
    """XGBoost regressor: predicts expected move range (volatility).

    Features: same 18-dimensional vector as PriceDirectionModel.
    Output: predicted volatility (positive float, e.g., expected % move).
    """

    def __init__(
        self,
        n_estimators: int = 100,
        max_depth: int = 4,
        learning_rate: float = 0.1,
    ) -> None:
        self.n_estimators = n_estimators
        self.max_depth = max_depth
        self.learning_rate = learning_rate
        self._model = XGBRegressor(
            n_estimators=n_estimators,
            max_depth=max_depth,
            learning_rate=learning_rate,
            subsample=0.8,
            colsample_bytree=0.8,
            min_child_weight=5,
            reg_alpha=0.1,
            reg_lambda=1.5,
            eval_metric="mae",
            verbosity=0,
        )
        self._trained = False

    def get_xgb_params(self) -> dict:
        """Return the XGBoost hyperparameters used by this model."""
        return {
            "n_estimators": self.n_estimators,
            "max_depth": self.max_depth,
            "learning_rate": self.learning_rate,
            "subsample": 0.8,
            "colsample_bytree": 0.8,
            "min_child_weight": 5,
            "reg_alpha": 0.1,
            "reg_lambda": 1.5,
            "eval_metric": "mae",
        }

    @property
    def is_trained(self) -> bool:
        return self._trained

    def train(self, X: NDArray, y: NDArray) -> None:
        """Train the volatility model.

        Args:
            X: Feature matrix, shape (n_samples, 18).
            y: Volatility targets (positive floats).
        """
        self._model.fit(X, y)
        self._trained = True
        logger.info("VolatilityModel trained on %d samples", len(y))

    def predict(self, features: NDArray) -> float:
        """Predict expected volatility.

        Args:
            features: 1-D array of shape (27,).

        Returns:
            Predicted volatility (>= 0.0).
        """
        if not self._trained or self._model is None:
            return 0.02
        X = features.reshape(1, -1)
        # Handle feature shape mismatch (model trained on different vector size)
        expected = getattr(self._model, "n_features_in_", None)
        if isinstance(expected, int) and X.shape[1] != expected:
            if X.shape[1] < expected:
                X = np.pad(X, ((0, 0), (0, expected - X.shape[1])), constant_values=0.5)
            else:
                X = X[:, :expected]
        pred = float(self._model.predict(X)[0])
        return max(0.0, pred)  # volatility is non-negative

    def predict_batch(self, X: NDArray) -> list[float]:
        """Predict for multiple samples."""
        if not self._trained:
            raise RuntimeError("VolatilityModel not trained")
        preds = self._model.predict(X)
        return [max(0.0, float(p)) for p in preds]

    def walk_forward(
        self,
        X: NDArray,
        y: NDArray,
        train_months: int = 6,
        val_months: int = 1,
        step_days: int = 30,
    ) -> list[WalkForwardResult]:
        """Walk-forward validation for the volatility model.

        Same windowing as PriceDirectionModel but reports MAE.
        """
        train_size = train_months * _TRADING_DAYS_PER_MONTH
        val_size = val_months * _TRADING_DAYS_PER_MONTH
        total = len(X)
        results: list[WalkForwardResult] = []
        idx = 0
        start = 0

        while start + train_size + val_size <= total:
            train_end = start + train_size
            val_end = train_end + val_size

            X_train, y_train = X[start:train_end], y[start:train_end]
            X_val, y_val = X[train_end:val_end], y[train_end:val_end]

            model = VolatilityModel(
                n_estimators=self._model.n_estimators,
                max_depth=self._model.max_depth,
                learning_rate=self._model.learning_rate,
            )
            model.train(X_train, y_train)

            preds = model._model.predict(X_val)
            mae = float(np.mean(np.abs(preds - y_val)))

            results.append(WalkForwardResult(
                window_index=idx,
                train_size=len(X_train),
                val_size=len(X_val),
                mae=mae,
            ))

            start += step_days
            idx += 1

        logger.info(
            "Walk-forward validation (vol): %d windows, avg MAE=%.4f",
            len(results),
            np.mean([r.mae for r in results]) if results else 0.0,
        )
        return results


class MLModels:
    """ML prediction engine.

    Wraps PriceDirectionModel and VolatilityModel. Returns neutral
    MLScore during cold start. When trained and given features,
    returns real predictions.
    """

    def __init__(self) -> None:
        self._direction_model = PriceDirectionModel()
        self._volatility_model = VolatilityModel()
        # Degenerate model detection: track recent composite scores
        self._recent_predictions: list[float] = []
        self._degenerate_detected: bool = False
        self._degenerate_logged: bool = False

    @property
    def direction_model(self) -> PriceDirectionModel:
        return self._direction_model

    @direction_model.setter
    def direction_model(self, model: PriceDirectionModel) -> None:
        self._direction_model = model

    @property
    def volatility_model(self) -> VolatilityModel:
        return self._volatility_model

    @volatility_model.setter
    def volatility_model(self, model: VolatilityModel) -> None:
        self._volatility_model = model

    def train(
        self,
        X: NDArray,
        direction_labels: NDArray,
        volatility_targets: NDArray,
        scale_pos_weight: float | None = None,
    ) -> None:
        """Train both models on feature matrix and labels.

        Args:
            X: feature matrix (n_samples, n_features).
            direction_labels: binary up/down labels.
            volatility_targets: regression targets.
            scale_pos_weight: optional class-imbalance correction for the
                XGBoost classifier. When provided, the direction model is
                rebuilt with this weight so imbalanced datasets don't
                collapse into majority-class predictions.
        """
        # Rebuild direction model with the requested class-imbalance weight
        # so scale_pos_weight actually takes effect on this fit() call.
        if scale_pos_weight is not None:
            self._direction_model = PriceDirectionModel(
                n_estimators=self._direction_model.n_estimators,
                max_depth=self._direction_model.max_depth,
                learning_rate=self._direction_model.learning_rate,
                scale_pos_weight=scale_pos_weight,
            )

        self._direction_model.train(X, direction_labels)
        self._volatility_model.train(X, volatility_targets)
        # Reset degenerate detection so the retrained model gets a fresh evaluation
        self._recent_predictions.clear()
        self._degenerate_detected = False
        self._degenerate_logged = False
        logger.info(
            "MLModels: both models trained (scale_pos_weight=%.3f)",
            self._direction_model.scale_pos_weight,
        )

    def predict(
        self,
        symbol: str,
        days_of_data: int = 0,
        features: NDArray | None = None,
    ) -> MLScore:
        """Return an ML prediction for a symbol.

        Args:
            symbol: Stock ticker.
            days_of_data: How many days of historical data are available.
            features: 27-element feature vector (None during cold start).

        Returns:
            MLScore with predictions if models are trained and features
            are provided, otherwise neutral (score=0.0).
        """
        phase = self._determine_phase(days_of_data)

        logger.debug(
            "ML predict for %s: phase=%s, days=%d",
            symbol,
            phase,
            days_of_data,
        )

        # Cold start or no features: return neutral
        if phase in (ColdStartPhase.NO_DATA, ColdStartPhase.COLLECTING):
            return MLScore(
                cold_start_phase=phase,
                days_of_data=days_of_data,
            )

        # Models not trained or no features provided
        if (
            not self._direction_model.is_trained
            or not self._volatility_model.is_trained
            or features is None
        ):
            return MLScore(
                cold_start_phase=phase,
                days_of_data=days_of_data,
            )

        # Feature shape migration: pad 25-element vectors to 27 for
        # models trained on the older shape, or handle new 27-element
        # vectors with models expecting 25 features.
        if features.shape[0] == 25:
            # Old 25-feature vector: pad with neutral IV defaults (0.5)
            features = np.append(features, [0.5, 0.5])

        # Real predictions
        up_prob = self._direction_model.predict(features)
        vol_pred = self._volatility_model.predict(features)

        # Direction score: map [0, 1] probability to [-1, +1] with moderate
        # sensitivity.  60% -> 0.25, 70% -> 0.50, 80% -> 0.75, 90% -> 1.0.
        # The previous 4.0x multiplier saturated at 62.5%, destroying signal
        # granularity.  2.5x preserves meaningful differentiation across the
        # probability range that matters for trading decisions.
        direction_score = round(
            max(-1.0, min(1.0, (up_prob - 0.5) * 2.5)), 4
        )

        # Volatility score: normalize to [0, 1] range for the MLScore field
        volatility_score = round(min(1.0, vol_pred / 0.05), 4)

        # Volatility signal for composite: high predicted vol → small
        # risk-off nudge, low vol → small risk-on nudge.
        vol_signal = round(0.3 * (1.0 - 2.0 * volatility_score), 4)
        # vol_signal: +0.3 at 0% vol (risk-on), -0.3 at 5%+ vol (risk-off)

        # Confidence: how far from 0.5 the direction prob is, clamped to [0, 1]
        confidence = round(min(1.0, abs(up_prob - 0.5) * 2.5), 4)

        # Composite: direction-heavy, with a volatility adjustment
        composite = round(direction_score * 0.8 + vol_signal * 0.2, 4)
        composite = max(-1.0, min(1.0, composite))

        # Track predictions to detect degenerate model (constant output)
        self._recent_predictions.append(composite)
        if len(self._recent_predictions) > 20:
            self._recent_predictions = self._recent_predictions[-20:]

        # If we have enough samples, check for degeneracy
        if len(self._recent_predictions) >= 10:
            unique_scores = len(set(round(s, 3) for s in self._recent_predictions))
            if unique_scores <= 2:  # All predictions are (nearly) identical
                if not self._degenerate_logged:
                    self._degenerate_logged = True
                    logger.warning(
                        "ML model appears degenerate: %d/%d predictions are identical (score=%.3f). "
                        "Falling back to neutral until model is retrained.",
                        len(self._recent_predictions) - unique_scores + 1,
                        len(self._recent_predictions),
                        composite,
                    )
                self._degenerate_detected = True
                return MLScore(
                    cold_start_phase=phase,
                    days_of_data=days_of_data,
                    score=0.0,  # Neutral fallback
                )
            else:
                # Model is producing varied output — clear degenerate flag
                if self._degenerate_detected:
                    logger.info("ML model recovered from degenerate state")
                self._degenerate_detected = False
                self._degenerate_logged = False

        return MLScore(
            direction_score=direction_score,
            volatility_score=volatility_score,
            confidence=confidence,
            cold_start_phase=phase,
            days_of_data=days_of_data,
            score=composite,
        )

    def save(self, model_dir: Path) -> None:
        """Save trained models to disk alongside minimal meta.json sidecars."""
        import json as _json
        from datetime import datetime, timezone as _tz

        model_dir.mkdir(parents=True, exist_ok=True)
        if self._direction_model.is_trained:
            joblib.dump(self._direction_model._model, model_dir / "direction.joblib")
            try:
                meta = {
                    "trained_at": datetime.now(_tz.utc).isoformat(),
                    "model_type": "direction_classifier",
                    "scale_pos_weight": self._direction_model.scale_pos_weight,
                    "xgb_params": self._direction_model.get_xgb_params(),
                    "feature_names": list(FEATURE_NAMES) if "FEATURE_NAMES" in globals() else [],
                }
                try:
                    importances = getattr(self._direction_model._model, "feature_importances_", None)
                    if importances is not None:
                        meta["feature_importances"] = [float(x) for x in importances]
                except Exception:
                    pass
                (model_dir / "direction.meta.json").write_text(_json.dumps(meta, indent=2))
            except Exception:
                logger.warning("Failed to write direction.meta.json sidecar", exc_info=True)
        if self._volatility_model.is_trained:
            joblib.dump(self._volatility_model._model, model_dir / "volatility.joblib")
            try:
                meta = {
                    "trained_at": datetime.now(_tz.utc).isoformat(),
                    "model_type": "volatility_regressor",
                    "xgb_params": self._volatility_model.get_xgb_params(),
                    "feature_names": list(FEATURE_NAMES) if "FEATURE_NAMES" in globals() else [],
                }
                (model_dir / "volatility.meta.json").write_text(_json.dumps(meta, indent=2))
            except Exception:
                logger.warning("Failed to write volatility.meta.json sidecar", exc_info=True)
        logger.info("ML models saved to %s", model_dir)

    def load(self, model_dir: Path) -> bool:
        """Load trained models from disk. Returns True if loaded successfully."""
        direction_path = model_dir / "direction.joblib"
        volatility_path = model_dir / "volatility.joblib"
        loaded = False
        if direction_path.exists():
            self._direction_model._model = joblib.load(direction_path)
            self._direction_model._trained = True
            loaded = True
        if volatility_path.exists():
            self._volatility_model._model = joblib.load(volatility_path)
            self._volatility_model._trained = True
            loaded = True
        if loaded:
            logger.info("ML models loaded from %s", model_dir)
        return loaded

    @staticmethod
    def _determine_phase(days_of_data: int) -> ColdStartPhase:
        if days_of_data <= 0:
            return ColdStartPhase.NO_DATA
        if days_of_data <= 14:
            return ColdStartPhase.COLLECTING
        if days_of_data <= 30:
            return ColdStartPhase.TRAINING
        return ColdStartPhase.READY
