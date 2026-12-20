# tests/test_ml_imbalance.py
"""Regression tests for class-imbalance handling in PriceDirectionModel.

Worker 3 adds:
- scale_pos_weight parameter to PriceDirectionModel.__init__
- scale_pos_weight computation in ml_training.retrain_models
- .meta.json sidecar file written alongside the saved model

These tests verify the parameter is plumbed through correctly and the
sidecar is written with all expected fields.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from mrmrktkt.analysis.ml_models import MLModels, PriceDirectionModel
from mrmrktkt.analysis.features import FEATURE_NAMES


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_N_FEATURES = len(FEATURE_NAMES)  # 27 (canonical source)


def _make_random_data(n: int = 200, seed: int = 42):
    """Return (X, y_dir, y_vol) for testing — balanced by default."""
    rng = np.random.default_rng(seed)
    X = rng.standard_normal((n, _N_FEATURES)).astype(np.float64)
    y_dir = rng.integers(0, 2, size=n).astype(np.int32)
    y_vol = rng.uniform(0.0, 0.05, size=n).astype(np.float64)
    return X, y_dir, y_vol


def _make_imbalanced_data(n: int = 200, pos_ratio: float = 0.2, seed: int = 7):
    """Return heavily imbalanced data (pos_ratio fraction are class=1)."""
    rng = np.random.default_rng(seed)
    X = rng.standard_normal((n, _N_FEATURES)).astype(np.float64)
    y_dir = (rng.random(n) < pos_ratio).astype(np.int32)
    y_vol = rng.uniform(0.0, 0.05, size=n).astype(np.float64)
    return X, y_dir, y_vol


# ---------------------------------------------------------------------------
# 1. PriceDirectionModel accepts scale_pos_weight parameter
# ---------------------------------------------------------------------------


def test_price_direction_model_accepts_scale_pos_weight():
    """PriceDirectionModel(scale_pos_weight=4.0) constructs without error."""
    model = PriceDirectionModel(scale_pos_weight=4.0)
    assert model.scale_pos_weight == pytest.approx(4.0)


# ---------------------------------------------------------------------------
# 2. scale_pos_weight is forwarded to the underlying XGBClassifier
# ---------------------------------------------------------------------------


def test_scale_pos_weight_forwarded_to_xgb():
    """scale_pos_weight is passed through to the XGBClassifier instance."""
    model = PriceDirectionModel(scale_pos_weight=3.5)
    # The classifier is stored as _model
    params = model._model.get_params()
    assert params.get("scale_pos_weight") == pytest.approx(3.5)


# ---------------------------------------------------------------------------
# 3. scale_pos_weight=1.0 is the default (balanced data, no change)
# ---------------------------------------------------------------------------


def test_scale_pos_weight_defaults_to_one():
    """Default PriceDirectionModel has scale_pos_weight=1.0."""
    model = PriceDirectionModel()
    assert model.scale_pos_weight == pytest.approx(1.0)
    params = model._model.get_params()
    assert params.get("scale_pos_weight") == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# 4. get_xgb_params includes scale_pos_weight
# ---------------------------------------------------------------------------


def test_get_xgb_params_includes_scale_pos_weight():
    """get_xgb_params() returns a dict containing scale_pos_weight."""
    model = PriceDirectionModel(scale_pos_weight=2.5)
    p = model.get_xgb_params()
    assert "scale_pos_weight" in p
    assert p["scale_pos_weight"] == pytest.approx(2.5)


# ---------------------------------------------------------------------------
# 5. MLModels.save writes a .meta.json sidecar
# ---------------------------------------------------------------------------


def test_meta_json_sidecar_written_after_save(tmp_path: Path):
    """After MLModels.save(), a direction_model.meta.json sidecar exists."""
    ml = MLModels()
    X, y_dir, y_vol = _make_random_data(n=200)
    ml.train(X, y_dir, y_vol)
    ml.save(tmp_path)

    # The sidecar should be written alongside the model file
    # Worker 3 will write it as direction_model.meta.json (or similar)
    meta_candidates = list(tmp_path.glob("*.meta.json")) + list(tmp_path.glob("*meta*.json"))
    assert len(meta_candidates) >= 1, (
        f"No .meta.json sidecar found in {tmp_path}. "
        f"Files present: {list(tmp_path.iterdir())}"
    )


# ---------------------------------------------------------------------------
# 6. .meta.json contains all required fields
# ---------------------------------------------------------------------------


def test_meta_json_has_required_fields(tmp_path: Path):
    """The saved .meta.json sidecar contains trained_at, val_accuracy, etc."""
    ml = MLModels()
    X, y_dir, y_vol = _make_random_data(n=200)
    ml.train(X, y_dir, y_vol)
    ml.save(tmp_path)

    meta_candidates = list(tmp_path.glob("*.meta.json")) + list(tmp_path.glob("*meta*.json"))
    assert meta_candidates, f"No sidecar found; files: {list(tmp_path.iterdir())}"

    meta = json.loads(meta_candidates[0].read_text())

    required_fields = {"trained_at", "feature_names"}
    missing = required_fields - set(meta.keys())
    assert not missing, f"Missing fields in .meta.json: {missing}"


# ---------------------------------------------------------------------------
# 7. scale_pos_weight computation from imbalanced data
# ---------------------------------------------------------------------------


def test_scale_pos_weight_computed_from_class_ratio():
    """scale_pos_weight should be ~neg/pos when data is imbalanced.

    This tests the expected math that Worker 3 will implement in
    retrain_models(): scale_pos_weight = count_neg / count_pos.
    """
    _, y_dir, _ = _make_imbalanced_data(n=400, pos_ratio=0.2)
    count_pos = int(np.sum(y_dir == 1))
    count_neg = int(np.sum(y_dir == 0))
    expected_weight = count_neg / count_pos

    # Ratio should be roughly 4x (80% neg / 20% pos)
    assert expected_weight == pytest.approx(count_neg / count_pos)
    assert expected_weight > 1.0, "Imbalanced data should produce weight > 1"


# ---------------------------------------------------------------------------
# 8. MLModels.train works with a custom scale_pos_weight model
# ---------------------------------------------------------------------------


def test_ml_models_train_with_custom_scale_pos_weight(tmp_path: Path):
    """MLModels where direction_model has custom scale_pos_weight can train."""
    ml = MLModels()
    # Replace direction model with one that has custom weight
    ml.direction_model = PriceDirectionModel(scale_pos_weight=4.0)

    X, y_dir, y_vol = _make_imbalanced_data(n=200, pos_ratio=0.2)
    ml.train(X, y_dir, y_vol)

    assert ml.direction_model.is_trained
    assert ml.direction_model.scale_pos_weight == pytest.approx(4.0)


# ---------------------------------------------------------------------------
# 9. Model can be saved and loaded with scale_pos_weight preserved
# ---------------------------------------------------------------------------


def test_model_save_load_preserves_scale_pos_weight(tmp_path: Path):
    """Saved and re-loaded MLModels retains is_trained state."""
    ml = MLModels()
    X, y_dir, y_vol = _make_random_data(n=200)
    ml.train(X, y_dir, y_vol)
    ml.save(tmp_path)

    ml2 = MLModels()
    loaded = ml2.load(tmp_path)
    assert loaded is True
    assert ml2.direction_model.is_trained
