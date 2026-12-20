"""ML model training pipeline: builds training data from snapshots and retrains XGBoost models.

Training labels use daily close_price returns. Snapshots are grouped by
(symbol, date) and only the last snapshot of each day is used. Labels compare
today's last close_price to the next trading day's last close_price, producing
direction and volatility targets that match the holding period of actual trades
(hours to days) rather than 60-second microstructure noise.
"""
import asyncio
import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from sqlalchemy import case, or_, select, func

from mrmrktkt.analysis.features import FEATURE_NAMES, normalize_raw_snapshot
from mrmrktkt.analysis.ml_models import MLModels
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import AnalysisSnapshot, Trade

logger = logging.getLogger(__name__)

# Minimum samples (daily symbol-date pairs) required before training
_MIN_TRAINING_SAMPLES = 150

# Maximum allowed gap between consecutive trading days for the same symbol.
# If the gap exceeds this many calendar days, the pair is skipped to avoid
# stale comparisons across long weekends, holidays, or data gaps.
MAX_GAP_DAYS = 5

# Deployment gate — applied AFTER training & walk-forward validation.
# A new model is only saved/deployed if walk-forward accuracy beats BOTH
# an absolute floor AND the always-up class-prior baseline by a margin.
# This prevents sub-baseline models (e.g., wf=0.539 when baseline=0.582)
# from auto-deploying via a lucky single-split val_accuracy.
_MIN_ABS_WF_ACCURACY = 0.55          # absolute floor
_MIN_WF_LIFT_OVER_BASELINE = 0.02    # required edge over always-up baseline

# Feature columns in AnalysisSnapshot that map to FEATURE_NAMES
_SNAPSHOT_FEATURE_COLS = [
    "rsi", "macd", "mfi", "obv", "cmf", "vwap", "atr",
    "bollinger_position",  # maps to bb_percent
    "sma_20", "sma_50", "sma_200",
    "pe_ratio", "revenue_growth", "eps_surprise",
    "debt_equity", "news_sentiment", "social_sentiment",
    "regime_score",
    "sentiment_velocity", "corr_vix_20d", "corr_btc_20d",
    "iv_rank", "iv_percentile",
]


@dataclass
class RetrainResult:
    """Result of a retrain_models() call.

    Behaves as truthy when ``success`` is True so that existing callers
    using ``if await retrain_models(...):`` continue to work.
    """
    success: bool = False
    train_size: int = 0
    val_size: int = 0
    val_accuracy: float = 0.0
    walk_forward_avg_accuracy: float = 0.0
    scale_pos_weight: float = 1.0
    n_pos_train: int = 0
    n_neg_train: int = 0

    def __bool__(self) -> bool:  # noqa: D105
        return self.success


def _write_training_metadata(
    model_dir: Path,
    ml_models: MLModels,
    *,
    asset_class: str,
    train_samples: int,
    val_samples: int,
    n_pos_train: int,
    n_neg_train: int,
    val_accuracy: float,
    walk_forward_accuracy: float,
    scale_pos_weight: float,
    deployment_gate_passed: bool,
) -> None:
    """Write per-model metadata JSON sidecars next to the joblib files.

    Produces ``direction.meta.json`` and ``volatility.meta.json`` inside
    ``model_dir``. Failures are logged as warnings and do not raise — the
    model save is the canonical artifact; metadata is diagnostic.
    """
    trained_at = datetime.now(tz=timezone.utc).isoformat()
    up_pct = (n_pos_train / max(train_samples, 1)) if train_samples > 0 else 0.0

    common = {
        "trained_at": trained_at,
        "asset_class": asset_class,
        "train_samples": int(train_samples),
        "val_samples": int(val_samples),
        "class_balance_train": {
            "up": int(n_pos_train),
            "down": int(n_neg_train),
            "up_pct": round(float(up_pct), 4),
        },
        "val_accuracy": round(float(val_accuracy), 4),
        "walk_forward_accuracy": round(float(walk_forward_accuracy), 4),
        "scale_pos_weight": round(float(scale_pos_weight), 4),
        "feature_names": list(FEATURE_NAMES),
        "deployment_gate_passed": bool(deployment_gate_passed),
    }

    # ── Direction model sidecar ──
    try:
        direction = ml_models.direction_model
        dir_meta = dict(common)
        dir_meta["model_type"] = "XGBClassifier"
        dir_meta["xgb_params"] = direction.get_xgb_params()
        try:
            importances = direction.feature_importances() if direction.is_trained else []
            dir_meta["feature_importances"] = {
                name: round(float(val), 6)
                for name, val in zip(FEATURE_NAMES, importances)
            }
        except Exception:
            logger.debug("Could not extract direction feature importances", exc_info=True)
            dir_meta["feature_importances"] = {}

        dir_path = model_dir / "direction.meta.json"
        dir_path.write_text(json.dumps(dir_meta, indent=2), encoding="utf-8")
    except Exception:
        logger.warning("Failed to write direction.meta.json sidecar", exc_info=True)

    # ── Volatility model sidecar ──
    try:
        volatility = ml_models.volatility_model
        vol_meta = dict(common)
        vol_meta["model_type"] = "XGBRegressor"
        vol_meta["xgb_params"] = volatility.get_xgb_params()
        # scale_pos_weight is classifier-only; strip it from the regressor view
        vol_meta["xgb_params"].pop("scale_pos_weight", None)
        try:
            if volatility.is_trained:
                importances = volatility._model.feature_importances_.tolist()
                vol_meta["feature_importances"] = {
                    name: round(float(val), 6)
                    for name, val in zip(FEATURE_NAMES, importances)
                }
            else:
                vol_meta["feature_importances"] = {}
        except Exception:
            logger.debug("Could not extract volatility feature importances", exc_info=True)
            vol_meta["feature_importances"] = {}

        vol_path = model_dir / "volatility.meta.json"
        vol_path.write_text(json.dumps(vol_meta, indent=2), encoding="utf-8")
    except Exception:
        logger.warning("Failed to write volatility.meta.json sidecar", exc_info=True)


async def get_training_data(
    db: Database,
    asset_class: str = "stock",
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Fetch training data from analysis snapshots using daily returns.

    Returns (X, direction_labels, volatility_targets) or None if insufficient data.

    Snapshots are grouped by (symbol, date). For each symbol-date group the
    *last* snapshot of the day is selected.  Labels compare today's last close
    to the next trading day's last close:
      - Direction: 1 if next_day_close > today_close, else 0
      - Volatility: abs(next_day_close - today_close) / today_close

    Pairs are skipped when:
    - Either day has no valid close_price (None or <= 0).
    - The calendar-day gap exceeds MAX_GAP_DAYS (e.g. data outage).

    Args:
        db: Database instance.
        asset_class: "stock" (default) to exclude crypto, "crypto" to include
            only crypto snapshots (sector == "crypto").
    """
    async with db.session() as session:
        if asset_class == "crypto":
            # Include only crypto snapshots
            asset_filter = [AnalysisSnapshot.asset_class == "crypto"]
        else:
            # Exclude crypto snapshots: filter by asset_class != "crypto".
            # Use or_(... is None) to include rows where asset_class is NULL
            # (legacy stock records that predate the asset_class column).
            asset_filter = [
                or_(
                    AnalysisSnapshot.asset_class.is_(None),
                    AnalysisSnapshot.asset_class != "crypto",
                ),
            ]

        # Count total snapshots for the requested asset class
        count_result = await session.execute(
            select(func.count(AnalysisSnapshot.id)).where(*asset_filter)
        )
        total = count_result.scalar()

        if total < _MIN_TRAINING_SAMPLES:
            logger.info(
                "Only %d %s snapshots, need %d for training",
                total, asset_class, _MIN_TRAINING_SAMPLES,
            )
            return None

        # Fetch snapshots for the requested asset class ordered by symbol, timestamp
        result = await session.execute(
            select(AnalysisSnapshot)
            .where(*asset_filter)
            .order_by(AnalysisSnapshot.symbol, AnalysisSnapshot.timestamp)
        )
        rows = result.scalars().all()

        # ── Compute per-symbol trade outcome statistics ──
        trade_stats_by_symbol: dict[str, dict] = {}
        try:
            trade_stats_query = await session.execute(
                select(
                    Trade.symbol,
                    func.count().label('trade_count'),
                    func.avg(Trade.pnl_percent).label('avg_pnl'),
                    func.sum(case((Trade.pnl_dollars > 0, 1), else_=0)).label('wins'),
                    func.sum(case(
                        (Trade.exit_type == 'sl_hit', 1), else_=0,
                    )).label('sl_hits'),
                )
                .where(Trade.exit_time.isnot(None))
                .group_by(Trade.symbol)
            )
            for row in trade_stats_query:
                count = row.trade_count
                trade_stats_by_symbol[row.symbol] = {
                    'win_rate': row.wins / count if count > 0 else 0.5,
                    'avg_pnl': row.avg_pnl or 0.0,
                    'sl_hit_rate': row.sl_hits / count if count > 0 else 0.5,
                    'trade_count': count,
                }
        except Exception:
            logger.debug("Could not query trade stats (table may not exist yet)", exc_info=True)

    # ── Group snapshots by (symbol, date) and keep last snapshot per day ──
    # Key: (symbol, date) -> list of snapshots
    by_symbol_date: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        sym = row.symbol
        if row.timestamp is not None:
            ts = row.timestamp
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            date_key = ts.date().isoformat()
        else:
            continue  # skip snapshots without timestamps
        by_symbol_date[sym][date_key].append(row)

    # For each symbol, build a list of (date_str, last_snapshot) sorted by date
    daily_snapshots: dict[str, list[tuple[str, object]]] = {}
    for sym, dates_dict in by_symbol_date.items():
        day_entries = []
        for date_key, snaps in dates_dict.items():
            # Pick the last snapshot of the day (latest timestamp)
            snaps.sort(key=lambda s: s.timestamp if s.timestamp else datetime_min_utc())
            last_snap = snaps[-1]
            day_entries.append((date_key, last_snap))
        # Sort by date
        day_entries.sort(key=lambda x: x[0])
        daily_snapshots[sym] = day_entries

    # ── Build feature matrix and labels from consecutive daily pairs ──
    features_list: list[list[float]] = []
    direction_labels: list[int] = []
    volatility_targets: list[float] = []

    skipped_no_price = 0
    skipped_date_gap = 0

    for symbol, day_entries in daily_snapshots.items():
        for i in range(len(day_entries) - 1):
            today_date, today_snap = day_entries[i]
            next_date, next_snap = day_entries[i + 1]

            # ── Price validation: skip when close_price is unavailable ──
            today_close = today_snap.close_price or 0.0
            next_close = next_snap.close_price or 0.0
            if today_close <= 0 or next_close <= 0:
                skipped_no_price += 1
                continue

            # ── Date-gap filter: skip if gap > MAX_GAP_DAYS ──
            from datetime import date as date_type
            d_today = date_type.fromisoformat(today_date)
            d_next = date_type.fromisoformat(next_date)
            gap_days = (d_next - d_today).days
            if gap_days <= 0 or gap_days > MAX_GAP_DAYS:
                skipped_date_gap += 1
                continue

            # Extract raw values from today's last snapshot, then normalize
            # to match features.py:build_feature_vector() output.
            raw: dict[str, float] = {}
            for col in _SNAPSHOT_FEATURE_COLS:
                val = getattr(today_snap, col, None)
                raw[col] = float(val) if val is not None else 0.0

            # Pass volume_sma if available for consistent OBV normalization
            volume_sma = getattr(today_snap, "volume_sma_20", None)
            # IV values: read from snapshot (may be None for crypto/old data)
            iv_rank_val = getattr(today_snap, "iv_rank", None)
            iv_pct_val = getattr(today_snap, "iv_percentile", None)

            feature_vec = normalize_raw_snapshot(
                rsi=raw["rsi"],
                macd=raw["macd"],
                mfi=raw["mfi"],
                obv=raw["obv"],
                cmf=raw["cmf"],
                vwap=raw["vwap"],
                atr=raw["atr"],
                bb_percent=raw["bollinger_position"],
                sma_20=raw["sma_20"],
                sma_50=raw["sma_50"],
                sma_200=raw["sma_200"],
                pe_ratio=raw["pe_ratio"],
                revenue_growth=raw["revenue_growth"],
                eps_surprise=raw["eps_surprise"],
                debt_equity=raw["debt_equity"],
                news_sentiment=raw["news_sentiment"],
                social_sentiment=raw["social_sentiment"],
                regime_score=raw["regime_score"],
                sentiment_velocity=raw["sentiment_velocity"],
                corr_vix=raw["corr_vix_20d"],
                corr_btc=raw["corr_btc_20d"],
                close_price=today_close,
                volume_sma=float(volume_sma) if volume_sma else None,
                trade_stats=trade_stats_by_symbol.get(symbol),
                iv_rank=float(iv_rank_val) if iv_rank_val is not None else None,
                iv_percentile=float(iv_pct_val) if iv_pct_val is not None else None,
            )

            # Direction label: did the price go up by next trading day?
            direction = 1 if next_close > today_close else 0
            # Volatility target: absolute daily percent change in price
            volatility = abs(next_close - today_close) / today_close

            features_list.append(feature_vec)
            direction_labels.append(direction)
            volatility_targets.append(volatility)

    if skipped_no_price or skipped_date_gap:
        logger.info(
            "Skipped %d daily pairs (no close_price) and %d pairs (date gap > %d days)",
            skipped_no_price, skipped_date_gap, MAX_GAP_DAYS,
        )

    if len(features_list) < _MIN_TRAINING_SAMPLES:
        logger.info(
            "Only %d usable %s daily samples after labeling, need %d",
            len(features_list), asset_class, _MIN_TRAINING_SAMPLES,
        )
        return None

    X = np.array(features_list, dtype=np.float64)
    y_dir = np.array(direction_labels, dtype=np.int32)
    y_vol = np.array(volatility_targets, dtype=np.float64)

    # Replace any NaN/inf with 0
    X = np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)

    logger.info("Training data (%s): %d daily samples, %d features", asset_class, X.shape[0], X.shape[1])
    return X, y_dir, y_vol


def datetime_min_utc():
    """Return a minimal UTC datetime for sorting fallback."""
    from datetime import datetime as dt
    return dt.min.replace(tzinfo=timezone.utc)


async def retrain_models(
    ml_models: MLModels,
    db: Database,
    model_dir: Path,
    asset_class: str = "stock",
) -> RetrainResult:
    """Retrain ML models from stored snapshots.

    Uses a chronological 80/20 train/validation split. The newly trained
    model is only saved if walk-forward avg accuracy beats both
    ``_MIN_ABS_WF_ACCURACY`` (absolute floor, 0.55) AND
    ``baseline_p_up + _MIN_WF_LIFT_OVER_BASELINE`` (i.e., the always-up
    class-prior baseline plus 0.02 lift). Validation accuracy is logged
    for diagnostics but no longer gates deployment — a lucky single
    chronological split could otherwise let a sub-baseline model through.

    Args:
        ml_models: MLModels instance to train and save.
        db: Database instance.
        model_dir: Directory where model files are saved.
        asset_class: "stock" (default) or "crypto" — controls which snapshots
            are used for training.

    Returns a ``RetrainResult`` (truthy when training succeeded and the
    model was deployed).
    """
    logger.info("Starting ML retraining (%s)...", asset_class)

    data = await get_training_data(db, asset_class=asset_class)
    if data is None:
        logger.info("Insufficient training data, skipping retraining")
        return RetrainResult(success=False)

    X, y_dir, y_vol = data
    n = X.shape[0]

    # ── Chronological 80/20 split ──
    split_idx = int(n * 0.8)
    if split_idx < 1 or (n - split_idx) < 1:
        logger.warning("Dataset too small for train/val split (%d samples)", n)
        return RetrainResult(success=False)

    X_train, X_val = X[:split_idx], X[split_idx:]
    y_dir_train, y_dir_val = y_dir[:split_idx], y_dir[split_idx:]
    y_vol_train, y_vol_val = y_vol[:split_idx], y_vol[split_idx:]

    # ── Class-balance diagnostics and scale_pos_weight ──
    # XGBoost convention: scale_pos_weight = sum(negatives) / sum(positives).
    # When positives (up labels) are overrepresented — as in our stock data
    # at ~63% up — this value is <1 and down-weights the majority class so
    # the classifier can't shortcut to "predict up always".
    n_pos = int((y_dir_train == 1).sum())
    n_neg = int((y_dir_train == 0).sum())

    # Degenerate dataset check: a single-class training set can't train a
    # meaningful classifier. Bail out loudly so the operator notices.
    if n_pos == 0 or n_neg == 0:
        logger.error(
            "Degenerate %s training set: %d pos / %d neg — need both classes. Skipping training.",
            asset_class, n_pos, n_neg,
        )
        return RetrainResult(
            success=False,
            train_size=split_idx,
            val_size=n - split_idx,
            n_pos_train=n_pos,
            n_neg_train=n_neg,
        )

    scale_pos_weight = (n_neg / n_pos) if n_pos > 0 else 1.0
    logger.info(
        "Training class balance (%s): %d pos / %d neg, scale_pos_weight=%.3f",
        asset_class, n_pos, n_neg, scale_pos_weight,
    )

    try:
        # Train on the training partition only, with class-imbalance correction
        await asyncio.to_thread(
            ml_models.train, X_train, y_dir_train, y_vol_train, scale_pos_weight,
        )

        # ── Validation accuracy ──
        dir_preds = await asyncio.to_thread(
            ml_models.direction_model._model.predict, X_val,
        )
        val_accuracy = float(np.mean(dir_preds == y_dir_val))
        logger.info(
            "Validation accuracy: %.3f (train=%d, val=%d)",
            val_accuracy, split_idx, n - split_idx,
        )

        # ── Walk-forward diagnostics ──
        wf_avg_accuracy = 0.0
        try:
            wf_results = await asyncio.to_thread(
                ml_models.direction_model.walk_forward, X, y_dir,
            )
            if wf_results:
                wf_avg_accuracy = float(np.mean([r.accuracy for r in wf_results]))
                logger.info(
                    "Walk-forward: %d windows, avg accuracy=%.3f",
                    len(wf_results), wf_avg_accuracy,
                )
        except Exception:
            logger.warning("Walk-forward validation failed (non-fatal)", exc_info=True)

        result = RetrainResult(
            success=False,
            train_size=split_idx,
            val_size=n - split_idx,
            val_accuracy=val_accuracy,
            walk_forward_avg_accuracy=wf_avg_accuracy,
            scale_pos_weight=scale_pos_weight,
            n_pos_train=n_pos,
            n_neg_train=n_neg,
        )

        baseline_p_up = n_pos / split_idx if split_idx > 0 else 0.5
        required_wf = max(_MIN_ABS_WF_ACCURACY, baseline_p_up + _MIN_WF_LIFT_OVER_BASELINE)
        gate_passed = wf_avg_accuracy >= required_wf
        if not gate_passed:
            logger.warning(
                "%s model NOT deployed: walk_forward=%.3f below required=%.3f "
                "(abs_floor=%.2f, baseline=%.3f, lift_req=%.2f, val_acc=%.3f)",
                asset_class, wf_avg_accuracy, required_wf,
                _MIN_ABS_WF_ACCURACY, baseline_p_up, _MIN_WF_LIFT_OVER_BASELINE,
                val_accuracy,
            )
            # Still write metadata for diagnostics even when the gate fails,
            # so operators can see why the model wasn't deployed. The sidecar
            # is written inside model_dir (which `save` would also create);
            # ensure the directory exists first.
            try:
                model_dir.mkdir(parents=True, exist_ok=True)
                _write_training_metadata(
                    model_dir,
                    ml_models,
                    asset_class=asset_class,
                    train_samples=split_idx,
                    val_samples=n - split_idx,
                    n_pos_train=n_pos,
                    n_neg_train=n_neg,
                    val_accuracy=val_accuracy,
                    walk_forward_accuracy=wf_avg_accuracy,
                    scale_pos_weight=scale_pos_weight,
                    deployment_gate_passed=False,
                )
            except Exception:
                logger.warning("Failed to write training metadata sidecar", exc_info=True)
            return result

        # Deploy the model trained on the training split (not re-exposed to
        # validation data). Retraining on full data would cause the deployed
        # model to have seen its own validation set, invalidating the accuracy
        # estimate. The training-split model is already loaded in ml_models.
        await asyncio.to_thread(ml_models.save, model_dir)

        # Write metadata sidecar alongside the deployed model. Failures here
        # are logged but do not abort the deploy — the joblib artifact is
        # what actually matters.
        try:
            _write_training_metadata(
                model_dir,
                ml_models,
                asset_class=asset_class,
                train_samples=split_idx,
                val_samples=n - split_idx,
                n_pos_train=n_pos,
                n_neg_train=n_neg,
                val_accuracy=val_accuracy,
                walk_forward_accuracy=wf_avg_accuracy,
                scale_pos_weight=scale_pos_weight,
                deployment_gate_passed=True,
            )
        except Exception:
            logger.warning("Failed to write training metadata sidecar", exc_info=True)

        result.success = True
        logger.info(
            "ML retraining complete (%s): train=%d, val=%d, val_acc=%.3f, "
            "walk_forward=%.3f (gate=%.3f) deployed",
            asset_class, split_idx, n - split_idx, val_accuracy,
            wf_avg_accuracy, required_wf,
        )
        return result

    except Exception:
        logger.exception("ML retraining failed")
        return RetrainResult(success=False)


async def try_load_or_train(
    ml_models: MLModels,
    db: Database,
    model_dir: Path,
    asset_class: str = "stock",
) -> None:
    """On startup: try to load saved models, or train from snapshots if available.

    Args:
        ml_models: MLModels instance to load or train.
        db: Database instance.
        model_dir: Directory where model files are saved/loaded.
        asset_class: "stock" (default) or "crypto" — controls which snapshots
            are used when training from scratch.
    """
    # Try loading saved models first
    loaded = await asyncio.to_thread(ml_models.load, model_dir)
    if loaded:
        logger.info("ML models loaded from disk (%s)", asset_class)
        return

    # No saved models - try training from snapshots
    result = await retrain_models(ml_models, db, model_dir, asset_class=asset_class)
    if result:
        logger.info(
            "ML models trained from historical %s snapshots (val_accuracy=%.3f)",
            asset_class, result.val_accuracy,
        )
    else:
        logger.info(
            "ML models in cold start mode (no saved models, insufficient %s snapshots)",
            asset_class,
        )
