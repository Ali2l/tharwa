#!/usr/bin/env python3
"""Clean up old duplicate positions from before GOOG/GOOGL dedup.

Closes duplicate/stale DB position records that no longer match
the paper broker's actual position state.

Usage:
    python scripts/cleanup_old_positions.py
"""
import sqlite3
import sys
from pathlib import Path


def main():
    data_dir = Path.home() / ".mrmrktkt"
    db_path = data_dir / "mrmrktkt.db"

    if not db_path.exists():
        print(f"DB not found: {db_path}")
        sys.exit(1)

    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    # Find duplicate open positions (same symbol, multiple open)
    cursor.execute("""
        SELECT symbol, COUNT(*) as cnt
        FROM positions
        WHERE status = 'open'
        GROUP BY symbol
        HAVING cnt > 1
    """)
    duplicates = cursor.fetchall()

    for symbol, count in duplicates:
        print(f"Duplicate: {symbol} has {count} open position records")
        # Keep only the latest one, close the rest
        cursor.execute("""
            UPDATE positions
            SET status = 'closed'
            WHERE symbol = ? AND status = 'open'
            AND id NOT IN (
                SELECT id FROM positions
                WHERE symbol = ? AND status = 'open'
                ORDER BY opened_at DESC LIMIT 1
            )
        """, (symbol, symbol))
        closed = cursor.rowcount
        print(f"  Closed {closed} duplicate records")

    # Close GOOG positions (keep GOOGL)
    cursor.execute(
        "SELECT COUNT(*) FROM positions WHERE symbol = 'GOOG' AND status = 'open'"
    )
    goog_count = cursor.fetchone()[0]
    if goog_count > 0:
        cursor.execute(
            "UPDATE positions SET status = 'closed' WHERE symbol = 'GOOG' AND status = 'open'"
        )
        print(f"Closed {goog_count} GOOG position(s) (keeping GOOGL)")

    conn.commit()

    # Show final state
    cursor.execute(
        "SELECT symbol, quantity, entry_price, status FROM positions "
        "WHERE status = 'open' ORDER BY symbol"
    )
    print("\nOpen positions after cleanup:")
    for row in cursor.fetchall():
        print(f"  {row[0]}: {row[1]} shares @ ${row[2]:.2f} [{row[3]}]")

    conn.close()
    print("\nDone.")


if __name__ == "__main__":
    main()
