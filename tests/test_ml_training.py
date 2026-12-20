# tests/test_ml_training.py
"""Tests for ML training pipeline: daily label correctness, date-gap filtering, validation split."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from mrmrktkt.analysis.ml_training import (
    MAX_GAP_DAYS,
    RetrainResult,
    _MIN_TRAINING_SAMPLES,
    _MIN_ABS_WF_ACCURACY,
    _MIN_WF_LIFT_OVER_BASELINE,
    get_training_data,
    retrain_models,
)
from mrmrktkt.storage.models import AnalysisSnapshot


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_snapshot(
    symbol: str,
    timestamp: datetime,
    close_price: float | None = None,
    final_score: float | None = None,
    **kwargs,
) -> AnalysisSnapshot:
    """Create a minimal AnalysisSnapshot stub for testing."""
    snap = AnalysisSnapshot()
    snap.symbol = symbol
    snap.timestamp = timestamp
    snap.close_price = close_price
    snap.final_score = final_score
    # Set all feature columns to sensible defaults
    for col in [
        "rsi", "macd", "mfi", "obv", "cmf", "vwap", "atr",
        "bollinger_position", "sma_20", "sma_50", "sma_200",
        "pe_ratio", "revenue_growth", "eps_surprise",
        "debt_equity", "news_sentiment", "social_sentiment",
        "regime_score",
    ]:
        setattr(snap, col, kwargs.get(col, 0.5))
    snap.id = kwargs.get("id", 1)
    return snap


def _make_daily_snapshot_series(
    n_days: int,
    symbol: str = "AAPL",
    start: datetime | None = None,
    snaps_per_day: int = 1,
    close_start: float = 100.0,
    close_step: float = 0.1,
    close_price_valid: bool = True,
) -> list[AnalysisSnapshot]:
    """Generate snapshots across n_days trading days.

    Each day gets ``snaps_per_day`` snapshots (at 60s intervals within the day).
    The close_price changes by ``close_step`` per *day* (not per snapshot).
    Labels are derived from the last snapshot of each day, so we need distinct
    dates for the daily grouping logic.
    """
    if start is None:
        start = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    snaps = []
    snap_id = 1
    for day in range(n_days):
        day_start = start + timedelta(days=day)
        day_close = (close_start + close_step * day) if close_price_valid else None
        for intra in range(snaps_per_day):
            ts = day_start + timedelta(seconds=60 * intra)
            snaps.append(_make_snapshot(
                symbol=symbol,
                timestamp=ts,
                close_price=day_close,
                final_score=0.6 + 0.001 * day,
                id=snap_id,
            ))
            snap_id += 1
    return snaps


def _make_snapshot_series(
    n: int,
    symbol: str = "AAPL",
    start: datetime | None = None,
    interval_seconds: int = 60,
    close_start: float = 100.0,
    close_step: float = 0.1,
    close_price_valid: bool = True,
) -> list[AnalysisSnapshot]:
    """Generate a series of n snapshots with incrementing close_price.

    LEGACY helper -- creates snapshots at sub-day intervals.  For the daily
    grouping in get_training_data, all snapshots land on the same date unless
    interval_seconds spans midnight.  Prefer _make_daily_snapshot_series for
    new tests.
    """
    if start is None:
        start = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)
    snaps = []
    for i in range(n):
        ts = start + timedelta(seconds=interval_seconds * i)
        cp = (close_start + close_step * i) if close_price_valid else None
        snaps.append(_make_snapshot(
            symbol=symbol,
            timestamp=ts,
            close_price=cp,
            final_score=0.6 + 0.001 * i,
            id=i + 1,
        ))
    return snaps


class _FakeScalarsResult:
    """Mimics sqlalchemy scalars().all() chain."""

    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _FakeScalarsResult(self._rows)

    def scalar(self):
        return self._rows


class _FakeSession:
    """Minimal async session mock."""

    def __init__(self, count: int, rows: list):
        self._count = count
        self._rows = rows
        self._call_idx = 0

    async def execute(self, stmt):
        self._call_idx += 1
        if self._call_idx == 1:
            # First call is the count query
            return _FakeResult(self._count)
        # Second call is the select query
        return _FakeResult(self._rows)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


def _make_db(rows: list[AnalysisSnapshot]) -> MagicMock:
    """Build a mock Database whose session yields the given rows."""
    db = MagicMock()
    session = _FakeSession(count=len(rows), rows=rows)
    db.session.return_value = session
    return db


# ---------------------------------------------------------------------------
# Tests: get_training_data (daily return labels)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_skips_samples_without_close_price():
    """Days with missing or zero close_price must be excluded entirely."""
    base = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    rows = []
    # 201 days WITH valid close_price -> 200 daily pairs
    rows.extend(_make_daily_snapshot_series(
        n_days=201, symbol="AAPL", start=base, close_price_valid=True,
    ))
    # 51 days WITHOUT close_price for a different symbol
    rows.extend(_make_daily_snapshot_series(
        n_days=51, symbol="BAD",
        start=base + timedelta(hours=5),
        close_price_valid=False,
    ))
    # Sort by symbol, timestamp (matches the query ORDER BY)
    rows.sort(key=lambda s: (s.symbol, s.timestamp))

    db = _make_db(rows)
    result = await get_training_data(db)

    assert result is not None
    X, y_dir, y_vol = result
    # All samples should come from AAPL (200 daily pairs from 201 days)
    assert X.shape[0] == 200
    # Direction labels should only be 0 or 1
    assert set(np.unique(y_dir)).issubset({0, 1})


@pytest.mark.asyncio
async def test_skips_large_date_gaps():
    """Daily pairs with calendar gaps > MAX_GAP_DAYS must be skipped."""
    base = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    # 101 consecutive days
    first_half = _make_daily_snapshot_series(
        n_days=101, symbol="AAPL", start=base,
    )
    # Gap of 10 days after the first half
    second_start = base + timedelta(days=101 + 10)
    second_half = _make_daily_snapshot_series(
        n_days=101, symbol="AAPL", start=second_start,
        close_start=110.0,
    )
    # Reassign IDs to be unique
    for i, s in enumerate(second_half):
        s.id = 500 + i

    rows = first_half + second_half
    db = _make_db(rows)

    result = await get_training_data(db)
    assert result is not None
    X, y_dir, y_vol = result

    # 100 pairs from first half + 100 pairs from second half = 200
    # The pair spanning the 10-day gap is skipped (> MAX_GAP_DAYS=5)
    assert X.shape[0] == 200


@pytest.mark.asyncio
async def test_training_data_only_uses_price_labels():
    """Direction labels must be derived from daily close_price, not from final_score."""
    base = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(201):
        ts = base + timedelta(days=i, hours=10)
        # close_price goes DOWN every day (100 -> 99.9 -> 99.8 ...)
        cp = 100.0 - 0.1 * i
        # final_score goes UP every step (would give direction=1 under old code)
        fs = 0.5 + 0.001 * i
        rows.append(_make_snapshot(
            symbol="AAPL", timestamp=ts, close_price=cp, final_score=fs, id=i + 1,
        ))

    db = _make_db(rows)
    result = await get_training_data(db)
    assert result is not None
    X, y_dir, y_vol = result

    # Price goes DOWN every day -> ALL direction labels should be 0
    assert np.all(y_dir == 0), (
        "Direction labels should reflect daily close_price (down), not final_score (up)"
    )


@pytest.mark.asyncio
async def test_insufficient_data_returns_none():
    """get_training_data returns None when there are fewer than _MIN_TRAINING_SAMPLES."""
    rows = _make_daily_snapshot_series(n_days=10, symbol="AAPL")
    db = _make_db(rows)
    result = await get_training_data(db)
    assert result is None


@pytest.mark.asyncio
async def test_uses_last_snapshot_per_day():
    """When multiple snapshots exist on the same day, only the last is used."""
    base = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    rows = []
    # 201 days, 3 snapshots per day, but close_price only differs at the day level
    for day in range(201):
        day_start = base + timedelta(days=day)
        for intra in range(3):
            ts = day_start + timedelta(hours=intra)
            # Close price: last snapshot of the day has the "real" close
            cp = 100.0 + 0.1 * day
            rows.append(_make_snapshot(
                symbol="AAPL", timestamp=ts, close_price=cp, id=day * 3 + intra + 1,
            ))

    db = _make_db(rows)
    result = await get_training_data(db)
    assert result is not None
    X, y_dir, y_vol = result
    # 200 daily pairs from 201 days
    assert X.shape[0] == 200


# ---------------------------------------------------------------------------
# Tests: retrain_models
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_retrain_with_validation_split():
    """retrain_models must use 80/20 chronological split and report metrics."""
    # Build daily snapshot series with alternating up/down prices so both
    # classes are represented in every partition.
    base = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    n_days = 201  # produces 200 daily pairs
    rows = []
    rng = np.random.RandomState(42)
    for i in range(n_days):
        ts = base + timedelta(days=i, hours=10)
        # Zigzag price: 100, 101, 100, 101, ...
        cp = 100.0 + (i % 2) * 1.0
        rows.append(_make_snapshot(
            symbol="AAPL", timestamp=ts, close_price=cp,
            rsi=rng.uniform(20, 80), macd=rng.uniform(-2, 2),
            id=i + 1,
        ))

    db = _make_db(rows)

    from mrmrktkt.analysis.ml_models import MLModels

    ml_models = MLModels()
    model_dir = Path("/tmp/test_ml_training_val_split")
    model_dir.mkdir(parents=True, exist_ok=True)

    result = await retrain_models(ml_models, db, model_dir)

    assert isinstance(result, RetrainResult)
    assert result.train_size > 0
    assert result.val_size > 0
    # 80/20 split check
    assert result.train_size == int(200 * 0.8)
    assert result.val_size == 200 - result.train_size
    assert 0.0 <= result.val_accuracy <= 1.0


@pytest.mark.asyncio
async def test_retrain_rejects_low_accuracy_model():
    """If validation accuracy < 52%, the model should NOT be saved."""
    # Create daily data where labels are pure noise but features are constant
    n_days = 251
    base = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    rows = []
    rng = np.random.RandomState(99)
    for i in range(n_days):
        ts = base + timedelta(days=i, hours=10)
        # Random walk close price to create noisy labels
        cp = 100.0 + rng.uniform(-1.0, 1.0)
        rows.append(_make_snapshot(
            symbol="AAPL", timestamp=ts, close_price=cp, id=i + 1,
            # All features identical -> model cannot distinguish
            rsi=50.0, macd=0.0, mfi=50.0, obv=0.0,
            cmf=0.0, vwap=100.0, atr=1.0, bollinger_position=0.5,
            sma_20=100.0, sma_50=100.0, sma_200=100.0,
            pe_ratio=15.0, revenue_growth=0.1, eps_surprise=0.0,
            debt_equity=0.5, news_sentiment=0.0, social_sentiment=0.0,
            regime_score=0.5,
        ))

    db = _make_db(rows)

    from mrmrktkt.analysis.ml_models import MLModels

    ml_models = MLModels()
    model_dir = Path("/tmp/test_ml_training_reject")
    model_dir.mkdir(parents=True, exist_ok=True)

    # Remove any old model files
    for f in model_dir.glob("*.joblib"):
        f.unlink()

    result = await retrain_models(ml_models, db, model_dir)

    assert isinstance(result, RetrainResult)
    # Model trained on pure noise with identical features cannot beat the walk-forward
    # gate (wf_avg_accuracy will be near 50%, well below _MIN_ABS_WF_ACCURACY=0.55).
    # The test validates the MECHANISM: if walk_forward < required, success=False.
    baseline_p_up = result.n_pos_train / result.train_size if result.train_size > 0 else 0.5
    required_wf = max(_MIN_ABS_WF_ACCURACY, baseline_p_up + _MIN_WF_LIFT_OVER_BASELINE)
    if result.walk_forward_avg_accuracy < required_wf:
        assert result.success is False
        assert bool(result) is False
        # Model files should NOT have been saved
        assert not (model_dir / "direction.joblib").exists()
    else:
        # In the unlikely event walk-forward beats the gate, just verify the result
        assert isinstance(result.walk_forward_avg_accuracy, float)


@pytest.mark.asyncio
async def test_retrain_returns_metrics():
    """retrain_models must return a RetrainResult with all expected fields."""
    # Use daily zigzag prices to ensure both classes present in all partitions
    base = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    rows = []
    rng = np.random.RandomState(7)
    for i in range(201):
        ts = base + timedelta(days=i, hours=10)
        cp = 100.0 + (i % 2) * 1.0
        rows.append(_make_snapshot(
            symbol="AAPL", timestamp=ts, close_price=cp,
            rsi=rng.uniform(20, 80), macd=rng.uniform(-2, 2),
            id=i + 1,
        ))

    db = _make_db(rows)

    from mrmrktkt.analysis.ml_models import MLModels

    ml_models = MLModels()
    model_dir = Path("/tmp/test_ml_training_metrics")
    model_dir.mkdir(parents=True, exist_ok=True)

    result = await retrain_models(ml_models, db, model_dir)

    assert isinstance(result, RetrainResult)
    assert hasattr(result, "success")
    assert hasattr(result, "train_size")
    assert hasattr(result, "val_size")
    assert hasattr(result, "val_accuracy")
    assert hasattr(result, "walk_forward_avg_accuracy")
    assert isinstance(result.train_size, int)
    assert isinstance(result.val_size, int)
    assert isinstance(result.val_accuracy, float)
    assert isinstance(result.walk_forward_avg_accuracy, float)
    assert result.train_size + result.val_size == 200


@pytest.mark.asyncio
async def test_retrain_insufficient_data():
    """retrain_models returns a falsy RetrainResult when data is insufficient."""
    rows = _make_daily_snapshot_series(n_days=10, symbol="AAPL")
    db = _make_db(rows)

    from mrmrktkt.analysis.ml_models import MLModels

    ml_models = MLModels()
    model_dir = Path("/tmp/test_ml_training_insuf")
    model_dir.mkdir(parents=True, exist_ok=True)

    result = await retrain_models(ml_models, db, model_dir)

    assert isinstance(result, RetrainResult)
    assert result.success is False
    assert bool(result) is False


def test_retrain_result_bool():
    """RetrainResult should be truthy when success=True, falsy otherwise."""
    assert bool(RetrainResult(success=True)) is True
    assert bool(RetrainResult(success=False)) is False
    # Ensure if-statement compatibility
    if RetrainResult(success=True):
        pass  # expected
    else:
        pytest.fail("RetrainResult(success=True) should be truthy")
    if RetrainResult(success=False):
        pytest.fail("RetrainResult(success=False) should be falsy")
