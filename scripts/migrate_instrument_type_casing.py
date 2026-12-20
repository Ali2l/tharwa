"""
One-off migration: normalize instrument_type columns to uppercase across all tables.

Affected tables:
  - positions.instrument_type   (STOCK, CRYPTO, OPTIONS)
  - trades.instrument_type      (STOCK, CRYPTO, OPTIONS, CALL, PUT, SPREAD, ...)
  - signals.instrument_type     (stock, spot, call, etc. — written as Instrument.value)

Run with: python scripts/migrate_instrument_type_casing.py

Safe to re-run (idempotent).
"""
import os
import sqlite3
from pathlib import Path

DATA_DIR = os.environ.get("MRMRKTKT_DATA", str(Path.home() / ".mrmrktkt"))
DB_PATH = Path(DATA_DIR) / "mrmrktkt.db"

# Tables that have an instrument_type column to normalize
TABLES = ["positions", "trades", "signals"]


def show_breakdown(cur: sqlite3.Cursor, table: str, label: str) -> None:
    try:
        cur.execute(
            f"SELECT instrument_type, COUNT(*) FROM {table} GROUP BY instrument_type"
        )
        rows = cur.fetchall()
        if not rows:
            print(f"  {table}: (empty)")
            return
        print(f"  {table}:")
        for val, count in rows:
            print(f"    {val!r}: {count}")
    except sqlite3.OperationalError as e:
        print(f"  {table}: skipped ({e})")


def normalize_table(cur: sqlite3.Cursor, table: str) -> int:
    """Uppercase instrument_type for all rows where it differs. Returns rows updated."""
    try:
        cur.execute(
            f"UPDATE {table} "
            f"SET instrument_type = UPPER(instrument_type) "
            f"WHERE instrument_type IS NOT NULL "
            f"  AND instrument_type != UPPER(instrument_type)"
        )
        return cur.rowcount
    except sqlite3.OperationalError as e:
        print(f"  WARNING: could not normalize {table}: {e}")
        return 0


def main() -> None:
    if not DB_PATH.exists():
        print(f"DB not found at {DB_PATH}")
        return

    print(f"Database: {DB_PATH}\n")

    with sqlite3.connect(str(DB_PATH)) as conn:
        cur = conn.cursor()

        print("=== BEFORE ===")
        for table in TABLES:
            show_breakdown(cur, table, "BEFORE")

        print("\n=== NORMALIZING ===")
        total_updated = 0
        for table in TABLES:
            updated = normalize_table(cur, table)
            total_updated += updated
            print(f"  {table}: updated {updated} row(s)")

        conn.commit()
        print(f"\nTotal rows updated: {total_updated}")

        print("\n=== AFTER ===")
        for table in TABLES:
            show_breakdown(cur, table, "AFTER")

    print("\nMigration complete.")


if __name__ == "__main__":
    main()
