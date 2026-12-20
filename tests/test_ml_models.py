# tests/test_ml_models.py
import pytest
from datetime import datetime, timezone, timedelta

from mrmrktkt.analysis.ml_models import MLModels, MLScore, ColdStartPhase


def test_ml_score_dataclass():
    score = MLScore(
        direction_score=0.0,
        volatility_score=0.0,
        confidence=0.0,
        cold_start_phase=ColdStartPhase.NO_DATA,
        days_of_data=0,
        score=0.0,
    )
    assert score.score == 0.0
    assert score.cold_start_active


def test_cold_start_no_data():
    ml = MLModels()
    result = ml.predict("AAPL", days_of_data=0)
    assert isinstance(result, MLScore)
    assert result.score == 0.0
    assert result.cold_start_phase == ColdStartPhase.NO_DATA
    assert result.cold_start_active is True
    assert result.confidence == 0.0


def test_cold_start_early_phase():
    ml = MLModels()
    result = ml.predict("AAPL", days_of_data=10)
    assert result.score == 0.0
    assert result.cold_start_phase == ColdStartPhase.COLLECTING
    assert result.cold_start_active is True


def test_cold_start_training_phase():
    ml = MLModels()
    result = ml.predict("AAPL", days_of_data=20)
    assert result.score == 0.0
    assert result.cold_start_phase == ColdStartPhase.TRAINING
    assert result.cold_start_active is True


def test_cold_start_graduated():
    ml = MLModels()
    result = ml.predict("AAPL", days_of_data=35)
    # Still returns 0.0 because no trained model exists yet
    assert result.score == 0.0
    assert result.cold_start_phase == ColdStartPhase.READY
    assert result.cold_start_active is False


def test_suggested_weight_no_data():
    ml = MLModels()
    result = ml.predict("AAPL", days_of_data=0)
    assert result.suggested_weight == 0.0


def test_suggested_weight_training():
    ml = MLModels()
    result = ml.predict("AAPL", days_of_data=20)
    assert 0.0 < result.suggested_weight < 0.15


def test_suggested_weight_ready():
    ml = MLModels()
    result = ml.predict("AAPL", days_of_data=35)
    assert result.suggested_weight == 0.15


def test_multiple_symbols():
    ml = MLModels()
    result_a = ml.predict("AAPL", days_of_data=5)
    result_b = ml.predict("MSFT", days_of_data=25)
    assert result_a.cold_start_phase == ColdStartPhase.COLLECTING
    assert result_b.cold_start_phase == ColdStartPhase.TRAINING
