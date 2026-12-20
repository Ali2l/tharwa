"""ML Model Health Report: evaluates whether the ML models are actually predictive.

Answers: "Is the ML model good, or just old enough to run?"
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any

from sqlalchemy import select, func, or_

from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import AnalysisSnapshot, Trade

logger = logging.getLogger(__name__)


class HealthVerdict(StrEnum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


@dataclass
class ConvictionBucket:
    """Performance breakdown by conviction level."""
    label: str  # HIGH, MEDIUM, LOW
    trade_count: int = 0
    avg_pnl_pct: float = 0.0
    win_rate: float = 0.0


@dataclass
class AgreementAnalysis:
    """ML agreement vs disagreement performance."""
    agreed_count: int = 0
    agreed_avg_pnl: float = 0.0
    agreed_win_rate: float = 0.0
    disagreed_count: int = 0
    disagreed_avg_pnl: float = 0.0
    disagreed_win_rate: float = 0.0
    ml_adds_value: bool = False


@dataclass
class WalkForwardWindow:
    """Results from one walk-forward validation window."""
    window_index: int = 0
    train_size: int = 0
    val_size: int = 0
    accuracy: float = 0.0  # direction model
    mae: float = 0.0  # volatility model


@dataclass
class ModelHealthReport:
    """Complete ML model health assessment."""
    # Overall
    verdict: HealthVerdict = HealthVerdict.RED
    verdict_reasons: list[str] = field(default_factory=list)
    generated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    # Direction Accuracy
    total_predictions: int = 0
    correct_predictions: int = 0
    direction_accuracy: float = 0.0

    # Cold Start
    cold_start_phase: str = "unknown"
    days_of_data: int = 0
    snapshot_count: int = 0

    # Conviction Buckets
    conviction_buckets: list[ConvictionBucket] = field(default_factory=list)

    # ML Agreement
    agreement: AgreementAnalysis = field(default_factory=AgreementAnalysis)

    # Walk-Forward
    walk_forward_windows: list[WalkForwardWindow] = field(default_factory=list)
    walk_forward_avg_accuracy: float = 0.0
    walk_forward_std: float = 0.0

    # Feature Importance
    top_features: list[tuple[str, float]] = field(default_factory=list)

    # Recommendations
    recommendations: list[str] = field(default_factory=list)

    # Model file existence (from disk)
    direction_trained: bool = False
    volatility_trained: bool = False
    last_retrain: str | None = None  # ISO-8601 string or None

    # Training sidecar metadata (from direction.meta.json)
    training_metadata: dict[str, Any] | None = None


class ModelHealthChecker:
    """Evaluates ML model health from database data."""

    def __init__(self, db: Database, asset_class: str = "stock") -> None:
        self._db = db
        self._asset_class = asset_class

    def _load_training_metadata(self, asset_class: str) -> dict | None:
        """Load training sidecar metadata from direction.meta.json."""
        data_dir = Path(os.environ.get("MRMRKTKT_DATA", str(Path.home() / ".mrmrktkt")))
        subdir = "models_crypto" if asset_class == "crypto" else "models"
        meta_path = data_dir / subdir / "direction.meta.json"
        if not meta_path.exists():
            return None
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            logger.debug("Could not read training metadata from %s", meta_path)
            return None

    def _check_model_files(self, report: ModelHealthReport) -> None:
        """Check disk for model files and populate trained/last_retrain fields."""
        data_dir = Path(os.environ.get("MRMRKTKT_DATA", str(Path.home() / ".mrmrktkt")))
        subdir = "models_crypto" if self._asset_class == "crypto" else "models"
        models_dir = data_dir / subdir

        direction_path = models_dir / "direction.joblib"
        volatility_path = models_dir / "volatility.joblib"

        report.direction_trained = direction_path.exists()
        report.volatility_trained = volatility_path.exists()

        # Determine last_retrain: prefer sidecar, fallback to file mtime
        meta = report.training_metadata
        if meta and "trained_at" in meta:
            report.last_retrain = meta["trained_at"]
        elif direction_path.exists():
            try:
                mtime = direction_path.stat().st_mtime
                report.last_retrain = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
            except Exception:
                report.last_retrain = None
        else:
            report.last_retrain = None

    async def generate_report(self, ml_models=None) -> ModelHealthReport:
        """Generate a comprehensive model health report."""
        report = ModelHealthReport()

        try:
            # Load sidecar metadata first (used by _check_model_files)
            report.training_metadata = self._load_training_metadata(self._asset_class)
            self._check_model_files(report)

            await self._check_data_volume(report)
            await self._check_direction_accuracy(report)
            await self._check_conviction_buckets(report)
            await self._check_ml_agreement(report)

            if ml_models:
                self._check_feature_importance(report, ml_models)

            self._compute_verdict(report)
            self._generate_recommendations(report)
        except Exception:
            logger.exception("Failed to generate ML health report")
            report.verdict = HealthVerdict.RED
            report.verdict_reasons.append("Report generation failed")

        return report

    def _asset_class_filter(self):
        """Return SQLAlchemy filter clause for the current asset class."""
        if self._asset_class == "crypto":
            return AnalysisSnapshot.asset_class == "crypto"
        # stock: exclude rows explicitly tagged as crypto
        return or_(AnalysisSnapshot.asset_class.is_(None), AnalysisSnapshot.asset_class != "crypto")

    async def _check_data_volume(self, report: ModelHealthReport) -> None:
        """Count snapshots and determine cold start phase."""
        ac_filter = self._asset_class_filter()
        async with self._db.session() as session:
            result = await session.execute(
                select(func.count(AnalysisSnapshot.id)).where(ac_filter)
            )
            report.snapshot_count = result.scalar() or 0

            # Count distinct calendar days (accurate even if all data is from one day)
            day_query = select(func.count(func.distinct(func.date(AnalysisSnapshot.timestamp)))).where(ac_filter)
            day_result = await session.execute(day_query)
            distinct_days = day_result.scalar() or 0
            report.days_of_data = max(1, distinct_days)

            if report.snapshot_count == 0:
                report.cold_start_phase = "no_data"
            elif report.days_of_data < 15:
                report.cold_start_phase = "collecting"
            elif report.days_of_data < 30:
                report.cold_start_phase = "training"
            else:
                report.cold_start_phase = "ready"

    async def _check_direction_accuracy(self, report: ModelHealthReport) -> None:
        """Compare ml_prediction sign vs actual next-trading-day price movement.

        Snapshots are grouped by (symbol, date). For each snapshot with an
        ml_prediction, the actual direction is determined by comparing the
        snapshot's close_price to the last close_price on the *next* trading
        day for the same symbol. This aligns with the daily-return label
        generation used in training.
        """
        from collections import defaultdict
        from datetime import timezone as tz

        ac_filter = self._asset_class_filter()
        async with self._db.session() as session:
            result = await session.execute(
                select(AnalysisSnapshot)
                .where(
                    AnalysisSnapshot.close_price.isnot(None),
                    AnalysisSnapshot.close_price > 0,
                    ac_filter,
                )
                .order_by(AnalysisSnapshot.symbol, AnalysisSnapshot.timestamp)
            )
            snapshots = result.scalars().all()

        if len(snapshots) < 2:
            return

        # Group by symbol -> date -> list of snapshots
        by_symbol_date: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
        for s in snapshots:
            if s.timestamp is None:
                continue
            ts = s.timestamp
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=tz.utc)
            date_key = ts.date().isoformat()
            by_symbol_date[s.symbol][date_key].append(s)

        correct = 0
        total = 0

        for symbol, dates_dict in by_symbol_date.items():
            # Build sorted list of (date_str, last_snapshot_close)
            sorted_dates = sorted(dates_dict.keys())
            # Map: date_str -> last snapshot's close_price for that day
            day_close: dict[str, float] = {}
            # Also collect snapshots with ml_prediction for comparison
            day_ml_snapshots: dict[str, list] = {}
            for date_key in sorted_dates:
                snaps = dates_dict[date_key]
                snaps.sort(key=lambda s: s.timestamp if s.timestamp else s.timestamp)
                last_close = snaps[-1].close_price
                if last_close and last_close > 0:
                    day_close[date_key] = last_close
                # Collect all snapshots with ml_prediction on this day
                ml_snaps = [s for s in snaps if s.ml_prediction is not None and s.close_price and s.close_price > 0]
                if ml_snaps:
                    day_ml_snapshots[date_key] = ml_snaps

            # For each day with ml_predictions, find next trading day's close
            for i, date_key in enumerate(sorted_dates):
                if date_key not in day_ml_snapshots:
                    continue
                # Find next trading day with a valid close
                next_day_close = None
                for j in range(i + 1, len(sorted_dates)):
                    nd = sorted_dates[j]
                    if nd in day_close:
                        next_day_close = day_close[nd]
                        break
                if next_day_close is None:
                    continue

                for snap in day_ml_snapshots[date_key]:
                    predicted_up = snap.ml_prediction > 0
                    actual_up = next_day_close > snap.close_price
                    total += 1
                    if predicted_up == actual_up:
                        correct += 1

        report.total_predictions = total
        report.correct_predictions = correct
        report.direction_accuracy = (correct / total) if total > 0 else 0.0

    def _trade_asset_class_filter(self):
        """Return SQLAlchemy filter clause for Trade by asset class.

        Crypto symbols contain a "/" (e.g. BTC/USD); stock symbols do not.
        """
        if self._asset_class == "crypto":
            return Trade.symbol.like("%/%")
        return ~Trade.symbol.like("%/%")

    async def _check_conviction_buckets(self, report: ModelHealthReport) -> None:
        """Bucket closed trades by conviction and measure performance."""
        trade_filter = self._trade_asset_class_filter()
        async with self._db.session() as session:
            result = await session.execute(
                select(Trade).where(Trade.status == "closed", trade_filter)
            )
            trades = result.scalars().all()

        buckets = {
            "HIGH": {"trades": [], "threshold": 0.7},
            "MEDIUM": {"trades": [], "threshold": 0.4},
            "LOW": {"trades": [], "threshold": 0.0},
        }

        for t in trades:
            score = t.conviction_score or 0
            if score >= 0.7:
                buckets["HIGH"]["trades"].append(t)
            elif score >= 0.4:
                buckets["MEDIUM"]["trades"].append(t)
            else:
                buckets["LOW"]["trades"].append(t)

        for label in ["HIGH", "MEDIUM", "LOW"]:
            bucket_trades = buckets[label]["trades"]
            count = len(bucket_trades)
            if count == 0:
                report.conviction_buckets.append(ConvictionBucket(label=label))
                continue

            pnls = [t.pnl_percent or 0 for t in bucket_trades]
            wins = sum(1 for p in pnls if p > 0)

            report.conviction_buckets.append(ConvictionBucket(
                label=label,
                trade_count=count,
                avg_pnl_pct=sum(pnls) / count,
                win_rate=(wins / count * 100) if count > 0 else 0,
            ))

    async def _check_ml_agreement(self, report: ModelHealthReport) -> None:
        """Check if signal-agreed trades outperform signal-disagreed trades.

        NOTE: ``Trade.score`` is the *composite* final score (technical +
        fundamental + sentiment + ML combined), not the ML-only prediction.
        Comparing the composite score to trade outcome is partially tautological
        because the composite score *drives* the trade decision. We use it here
        as a "signal agreement" metric -- measuring whether the composite
        signal's direction correlates with profitable outcomes. For a true
        ML-only agreement metric, the ``AnalysisSnapshot.ml_prediction`` column
        would need to be joined by symbol + approximate timestamp, which is
        deferred to a future improvement.
        """
        trade_filter = self._trade_asset_class_filter()
        async with self._db.session() as session:
            # Get closed trades that have associated analysis snapshots
            result = await session.execute(
                select(Trade).where(
                    Trade.status == "closed",
                    Trade.pnl_percent.isnot(None),
                    trade_filter,
                )
            )
            trades = result.scalars().all()

            # Try to look up ML-specific predictions from AnalysisSnapshot
            # for each trade via analysis_snapshot_id foreign key.
            ml_predictions: dict[int, float] = {}
            trade_ids_with_snap = [
                t.analysis_snapshot_id for t in trades
                if t.analysis_snapshot_id is not None
            ]
            if trade_ids_with_snap:
                snap_result = await session.execute(
                    select(AnalysisSnapshot.id, AnalysisSnapshot.ml_prediction)
                    .where(
                        AnalysisSnapshot.id.in_(trade_ids_with_snap),
                        AnalysisSnapshot.ml_prediction.isnot(None),
                    )
                )
                for row in snap_result:
                    ml_predictions[row[0]] = row[1]

        agreed_pnls = []
        disagreed_pnls = []

        for t in trades:
            # Prefer ML-specific prediction from the linked AnalysisSnapshot.
            # Fall back to composite score if no snapshot link is available.
            ml_pred = None
            if t.analysis_snapshot_id and t.analysis_snapshot_id in ml_predictions:
                ml_pred = ml_predictions[t.analysis_snapshot_id]
            if ml_pred is None:
                ml_pred = t.score if t.score is not None else (t.conviction_score or 0)

            trade_direction = 1 if t.action == "BUY" or t.action == "buy" else -1

            pnl = t.pnl_percent or 0

            if (ml_pred > 0 and trade_direction > 0) or (ml_pred < 0 and trade_direction < 0):
                agreed_pnls.append(pnl)
            else:
                disagreed_pnls.append(pnl)

        analysis = AgreementAnalysis()

        if agreed_pnls:
            analysis.agreed_count = len(agreed_pnls)
            analysis.agreed_avg_pnl = sum(agreed_pnls) / len(agreed_pnls)
            analysis.agreed_win_rate = sum(1 for p in agreed_pnls if p > 0) / len(agreed_pnls) * 100

        if disagreed_pnls:
            analysis.disagreed_count = len(disagreed_pnls)
            analysis.disagreed_avg_pnl = sum(disagreed_pnls) / len(disagreed_pnls)
            analysis.disagreed_win_rate = sum(1 for p in disagreed_pnls if p > 0) / len(disagreed_pnls) * 100

        analysis.ml_adds_value = analysis.agreed_avg_pnl > analysis.disagreed_avg_pnl
        report.agreement = analysis

    def _check_feature_importance(self, report: ModelHealthReport, ml_models) -> None:
        """Extract feature importances from trained models."""
        try:
            if hasattr(ml_models, '_direction_model') and ml_models._direction_model.is_trained:
                model = ml_models._direction_model._model
                if hasattr(model, 'feature_importances_'):
                    from mrmrktkt.analysis.features import FEATURE_NAMES
                    importances = model.feature_importances_
                    pairs = list(zip(FEATURE_NAMES, importances))
                    pairs.sort(key=lambda x: x[1], reverse=True)
                    report.top_features = pairs[:10]
        except Exception:
            logger.warning("Could not extract feature importances")

    def _compute_verdict(self, report: ModelHealthReport) -> None:
        """Determine GREEN/YELLOW/RED verdict."""
        reasons = []
        score = 0  # positive = good

        # Data volume
        if report.snapshot_count < 50:
            reasons.append("Insufficient data (<50 snapshots)")
            score -= 2
        elif report.snapshot_count < 150:
            reasons.append("Limited data (<150 snapshots)")
            score -= 1
        else:
            score += 1

        # Direction accuracy
        if report.total_predictions >= 20:
            if report.direction_accuracy >= 0.55:
                reasons.append(f"Direction accuracy {report.direction_accuracy * 100:.1f}% (good)")
                score += 2
            elif report.direction_accuracy >= 0.50:
                reasons.append(f"Direction accuracy {report.direction_accuracy * 100:.1f}% (borderline)")
            else:
                reasons.append(f"Direction accuracy {report.direction_accuracy * 100:.1f}% (poor)")
                score -= 2
        else:
            reasons.append(f"Only {report.total_predictions} predictions (need 20+)")
            score -= 1

        # ML agreement
        if report.agreement.agreed_count >= 5 and report.agreement.disagreed_count >= 5:
            if report.agreement.ml_adds_value:
                reasons.append("ML-agreed trades outperform (good)")
                score += 1
            else:
                reasons.append("ML-agreed trades underperform (bad)")
                score -= 2

        # Conviction buckets
        if report.conviction_buckets:
            high = next((b for b in report.conviction_buckets if b.label == "HIGH"), None)
            low = next((b for b in report.conviction_buckets if b.label == "LOW"), None)
            if high and low and high.trade_count >= 3 and low.trade_count >= 3:
                if high.avg_pnl_pct > low.avg_pnl_pct:
                    reasons.append("High conviction outperforms low (good)")
                    score += 1
                else:
                    reasons.append("High conviction underperforms low (concerning)")
                    score -= 1

        # Cold start
        if report.cold_start_phase in ("no_data", "collecting"):
            reasons.append(f"Cold start: {report.cold_start_phase}")
            score -= 1

        report.verdict_reasons = reasons

        if score >= 3:
            report.verdict = HealthVerdict.GREEN
        elif score >= 0:
            report.verdict = HealthVerdict.YELLOW
        else:
            report.verdict = HealthVerdict.RED

    def _generate_recommendations(self, report: ModelHealthReport) -> None:
        """Generate actionable recommendations."""
        recs = []
        label = "Crypto ML model" if self._asset_class == "crypto" else "Stock ML model"

        if report.cold_start_phase == "no_data":
            recs.append(f"{label}: system needs to run during market hours to collect analysis data.")
        elif report.cold_start_phase == "collecting":
            recs.append(f"{label}: collecting data ({report.days_of_data}/15 days). ML will start training at day 15.")
        elif report.cold_start_phase == "training":
            recs.append(f"{label}: training phase ({report.days_of_data}/30 days). ML weight is ramping up gradually.")

        if report.snapshot_count < 150:
            recs.append(f"{label}: need {150 - report.snapshot_count} more snapshots for ML training (currently {report.snapshot_count}).")

        if report.total_predictions > 20 and report.direction_accuracy < 0.50:
            recs.append(f"{label}: direction accuracy below 50% — model is worse than random. Consider disabling ML weight until more data accumulates.")

        if report.agreement.agreed_count > 0 and not report.agreement.ml_adds_value:
            recs.append(f"{label}: ML-agreed trades underperform. The ML component may be adding noise rather than signal.")

        if not report.top_features:
            recs.append(f"{label}: feature importances unavailable — models may not be trained yet.")

        if report.verdict == HealthVerdict.GREEN:
            recs.append(f"{label} is performing well. Consider increasing ML weight from 15% to 20%.")

        report.recommendations = recs
