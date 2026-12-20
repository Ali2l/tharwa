"""Read-only hold preview: python -m mrmrktkt.sleeves.cli hold --dry-run."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

logger = logging.getLogger(__name__)


def _snapshot(source: Path, target: Path) -> None:
    """Read the real DB (including its WAL) into an isolated, disposable snapshot."""
    if source.exists():
        with (
            closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(target)) as dest,
        ):
            src.backup(dest)


async def _preview() -> int:
    # Deferred imports keep --help independent of credentials, DB and app startup.
    from mrmrktkt.core.config import load_config
    from mrmrktkt.data.alpaca_bars import AlpacaDailyBars
    from mrmrktkt.data.halal_list import fetch_halal_list
    from mrmrktkt.data.sec_fundamentals import SecFundamentals
    from mrmrktkt.execution.alpaca import AlpacaBroker
    from mrmrktkt.sleeves.hold_sleeve import HoldSleeve
    from mrmrktkt.sleeves.ledger import SleeveLedger
    from mrmrktkt.storage.database import Database

    data_dir = Path(os.environ.get("MRMRKTKT_DATA") or Path.home() / ".mrmrktkt")
    cfg = load_config(data_dir / "config.yaml")
    key = os.environ.get("MRMRKTKT_ALPACA_API_KEY")
    secret = os.environ.get("MRMRKTKT_ALPACA_API_SECRET")
    if not key or not secret:
        try:
            import keyring

            key = key or keyring.get_password("mrmrktkt", "alpaca_api_key")
            secret = secret or keyring.get_password("mrmrktkt", "alpaca_api_secret")
        except Exception:
            logger.debug("Alpaca keychain unavailable; using environment credentials", exc_info=True)
    if not key or not secret:
        raise ValueError("Alpaca credentials are required for the read-only preview")
    broker = AlpacaBroker(
        key, secret, paper=cfg.broker.alpaca_paper,
    )
    with tempfile.TemporaryDirectory(prefix="mrmrktkt-hold-preview-") as directory:
        temporary = Path(directory)
        snapshot = temporary / "preview.db"
        _snapshot(data_dir / "mrmrktkt.db", snapshot)
        db = Database(snapshot)
        await db.initialize()
        try:
            await broker.connect()
            ledger = SleeveLedger(db)
            if not await ledger.is_initialised():
                print(f"Uninitialised ledger: hypothetical hold cash is {cfg.v2.hold_share_pct:g}% "
                      "of current Alpaca equity; legacy holdings are assumed flattened.")
            # Copy caches so a dry run does not update the real data directory.
            for name in ("sec", ".halal_list_spus.csv"):
                source, destination = data_dir / name, temporary / name
                if source.is_dir():
                    shutil.copytree(source, destination)
                elif source.is_file():
                    shutil.copy2(source, destination)
            sleeve = HoldSleeve(
                cfg.v2, ledger, broker, AlpacaDailyBars(key, secret),
                SecFundamentals(temporary / "sec", cfg.v2.sec_user_agent,
                                cfg.v2.hold.max_fundamentals_age_days,
                                cik_fallbacks=cfg.v2.sec_cik_fallbacks),
                lambda: fetch_halal_list(
                    temporary, cfg.universe.halal_list_url,
                    max_age_days=cfg.universe.halal_list_max_age_days,
                ),
            )
            report = await sleeve.rebalance(dry_run=True)
            print("Rank  Symbol       ROE       Momentum  Flags")
            for candidate in report.selection.candidates:
                roe = "missing" if candidate.roe is None else f"{candidate.roe:.2%}"
                momentum = "missing" if candidate.momentum is None else f"{candidate.momentum:.2%}"
                print(f"{candidate.rank or '-':>4}  {candidate.symbol:<10} {roe:>9} "
                      f"{momentum:>10}  {', '.join(candidate.flags) or '-'}")
            print("Targets: " + ", ".join(report.selection.targets))
            for note in report.selection.notes:
                print("Note: " + note)
            print(f"Hold value before: ${report.value_before:,.2f}")
            for order in report.planned:
                print(f"{order.side.upper():4} {order.quantity:6} {order.symbol:<10} "
                      f"@ ~${order.est_price:,.2f}  {order.reason}")
            if report.aborted_reason:
                print("ABORTED: " + report.aborted_reason)
                return 1
            print("Dry run only; no orders placed and no real ledger writes.")
            return 0
        finally:
            await broker.disconnect()
            await db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    hold = commands.add_parser("hold", help="Preview the hold sleeve portfolio")
    hold.add_argument("--dry-run", action="store_true", required=True,
                      help="Print a read-only plan; live execution is not available here")
    parser.parse_args()
    try:
        return asyncio.run(_preview())
    except Exception as exc:  # noqa: BLE001 - report CLI failures without starting any recovery workflow
        parser.exit(1, f"Hold preview failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
