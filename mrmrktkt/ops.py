"""Direct local maintenance commands; never start the trading bot or Telegram."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy.exc import SQLAlchemyError

from mrmrktkt.core.log_redaction import install as install_log_redaction


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, help="Override MRMRKTKT_DATA or ~/.mrmrktkt")
    groups = parser.add_subparsers(dest="group", required=True)
    request = groups.add_parser("request").add_subparsers(dest="action", required=True)
    add = request.add_parser("add")
    add.add_argument("--title", required=True)
    add.add_argument("--detail", required=True)
    add.add_argument("--step", action="append", default=[])
    add.add_argument("--urgent", action="store_true")
    add.add_argument("--key")
    for action in ("done", "cancel"):
        request.add_parser(action).add_argument("id", type=int)
    request.add_parser("list")
    decision = groups.add_parser("decision").add_subparsers(dest="action", required=True)
    add = decision.add_parser("add")
    add.add_argument("--area", required=True, choices=("hold", "hunting", "crypto", "system", "money"))
    for field in ("title", "what", "why"):
        add.add_argument(f"--{field}", required=True)
    add.add_argument("--evidence", default="")
    decision.add_parser("list")
    note = groups.add_parser("note").add_subparsers(dest="action", required=True).add_parser("set")
    note.add_argument("--day", required=True)
    note.add_argument("--text", required=True)
    items = groups.add_parser("readiness").add_subparsers(dest="action", required=True)
    item = items.add_parser("set")
    item.add_argument("--key", required=True)
    item.add_argument("--group", dest="item_group", required=True,
                      choices=("machine", "strategies", "evidence", "owner"))
    item.add_argument("--title", required=True)
    item.add_argument("--state", required=True, choices=("done", "not_yet", "attention"))
    item.add_argument("--detail", default="")
    item.add_argument("--sort", type=int, default=0)
    items.add_parser("remove").add_argument("--key", required=True)
    items.add_parser("list")
    groups.add_parser("backup").add_subparsers(dest="action", required=True).add_parser("now")
    operator = groups.add_parser("operator").add_subparsers(dest="action", required=True).add_parser("run")
    operator.add_argument("--day", required=True)
    operator.add_argument("--no-model", action="store_true")
    analyst = groups.add_parser("analyst-test").add_subparsers(dest="action", required=True).add_parser("run")
    analyst.add_argument("--data-dir", type=Path)
    analyst.add_argument("--db", type=Path, help="Read-only backup override; the live database is refused")
    return parser


async def _run(args: argparse.Namespace) -> str:
    from mrmrktkt.core.config import AppConfig, load_config
    from mrmrktkt.dashboard import console
    from mrmrktkt.storage import readiness
    from mrmrktkt.storage.backup import run_backup
    from mrmrktkt.storage.database import Database

    # Deliberately match main.py without importing it (importing starts logging).
    data = args.data if args.data is not None else (
        Path(os.environ["MRMRKTKT_DATA"]) if os.environ.get("MRMRKTKT_DATA")
        else Path.home() / ".mrmrktkt"
    )
    db = Database(data / "mrmrktkt.db")
    await db.initialize()
    try:
        if args.group == "request":
            if args.action == "add":
                row = await console.add_request(db, title=args.title, detail=args.detail,
                                                steps=args.step, key=args.key,
                                                urgency="urgent" if args.urgent else "normal")
                return f"Request {row['id']} saved."
            if args.action == "list":
                rows = await console.list_requests(db)
                return "\n".join(f"{row['id']}. {row['title']}" for row in rows) or "Nothing needs you."
            row = await console.finish_request(db, args.id,
                                               status="done" if args.action == "done" else "cancelled")
            return f"Request {args.id} {row['status']}." if row else f"Request {args.id} was not found."
        if args.group == "decision":
            if args.action == "add":
                row = await console.add_decision(db, area=args.area, title=args.title,
                                                 what=args.what, why=args.why, evidence=args.evidence)
                return f"Decision {row['id']} saved."
            rows = await console.list_decisions(db)
            return "\n".join(f"{row['id']}. {row['title']}" for row in rows) or "No decisions yet."
        if args.group == "note":
            await console.set_note(db, args.day, args.text)
            return f"Note for {args.day} saved."
        if args.group == "readiness":
            if args.action == "set":
                row = await readiness.set_item(
                    db, key=args.key, group=args.item_group, title=args.title,
                    state=args.state, detail=args.detail, sort=args.sort,
                )
                return f"Readiness item {row['key']} saved."
            if args.action == "remove":
                removed = await readiness.remove_item(db, args.key)
                return "Readiness item removed." if removed else "Readiness item was not found."
            rows = await readiness.list_items(db)
            return "\n".join(
                f"{row['key']} [{row['group']}; {row['state']}] {row['title']}" for row in rows
            ) or "No manual readiness items yet."
        config_path = data / "config.yaml"
        config = load_config(config_path) if config_path.exists() else AppConfig()
        if args.group == "operator":
            from mrmrktkt.dashboard.operator import run_operator
            from mrmrktkt.sleeves.ledger import SleeveLedger

            install_log_redaction(logging.getLogger().handlers)

            state = SimpleNamespace(config=config, db=db, sleeve_ledger=SleeveLedger(db))
            result = await run_operator(state, args.day, no_model=args.no_model)
            return json.dumps(result, ensure_ascii=False, indent=2)
        timezone = config.telegram.timezone
        await run_backup(db, timezone=timezone)
        return "Database backup saved."
    finally:
        await db.close()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.group == "analyst-test":
        # This branch never imports live database setup or trading components.
        from mrmrktkt.hunt.analyst_test_job import run_command

        data = args.data_dir or args.data or Path(os.environ.get("MRMRKTKT_DATA", Path.home() / ".mrmrktkt"))
        return run_command(data, args.db)
    try:
        result = asyncio.run(_run(args))
    except (OSError, TypeError, ValueError, sqlite3.Error, SQLAlchemyError):
        print("Command failed; check the data folder and supplied values.", file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
