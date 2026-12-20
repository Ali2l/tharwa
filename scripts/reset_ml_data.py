#!/usr/bin/env python3
"""Reset ML models and analysis snapshots after pipeline fixes.

Use this script after major changes to the scoring/ML pipeline that
invalidate old training data. Preserves trade history, positions,
daily performance, and halal screening records.

Usage:
    python scripts/reset_ml_data.py [--data-dir ~/.mrmrktkt]
"""
import argparse
import shutil
import sqlite3
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Reset ML models and analysis snapshots")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path.home() / ".mrmrktkt",
        help="Data directory (default: ~/.mrmrktkt)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be deleted without actually deleting",
    )
    args = parser.parse_args()

    data_dir = args.data_dir
    if not data_dir.exists():
        print(f"Data directory not found: {data_dir}")
        sys.exit(1)

    print(f"Data directory: {data_dir}")
    print(f"Mode: {'DRY RUN' if args.dry_run else 'LIVE'}")
    print()

    # 1. Delete ML model files
    models_dir = data_dir / "models"
    if models_dir.exists():
        model_files = list(models_dir.glob("*.joblib"))
        print(f"ML Models ({len(model_files)} files):")
        for f in model_files:
            print(f"  DELETE: {f.name} ({f.stat().st_size / 1024:.1f} KB)")
            if not args.dry_run:
                f.unlink()
        if not model_files:
            print("  (none found)")
    else:
        print("ML Models: directory not found (skip)")

    print()

    # 2. Clear analysis_snapshots table from DB
    db_path = data_dir / "mrmrktkt.db"
    if db_path.exists():
        conn = sqlite3.connect(str(db_path))
        cursor = conn.cursor()

        # Count before
        cursor.execute("SELECT COUNT(*) FROM analysis_snapshots")
        snap_count = cursor.fetchone()[0]
        print(f"Analysis Snapshots: {snap_count} records")

        # Count signals
        cursor.execute("SELECT COUNT(*) FROM signals")
        sig_count = cursor.fetchone()[0]
        print(f"Signals: {sig_count} records")

        if not args.dry_run:
            cursor.execute("DELETE FROM analysis_snapshots")
            print(f"  DELETED: {snap_count} analysis snapshots")

            cursor.execute("DELETE FROM signals")
            print(f"  DELETED: {sig_count} signals")

            conn.commit()
        else:
            print(f"  WOULD DELETE: {snap_count} snapshots, {sig_count} signals")

        # Show what's preserved
        print()
        print("PRESERVED (not deleted):")
        for table in ["trades", "positions", "daily_performance", "halal_screening", "ohlcv_candles"]:
            try:
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                count = cursor.fetchone()[0]
                print(f"  {table}: {count} records")
            except sqlite3.OperationalError:
                print(f"  {table}: (table not found)")

        conn.close()
    else:
        print(f"Database not found: {db_path}")

    print()
    if args.dry_run:
        print("DRY RUN complete. Run without --dry-run to execute.")
    else:
        print("Reset complete. ML models deleted, snapshots/signals cleared.")
        print("The system will retrain from scratch on next startup.")


if __name__ == "__main__":
    main()
