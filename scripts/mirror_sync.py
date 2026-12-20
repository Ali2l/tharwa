"""Fetch an immutable SQLite backup for the Mac's read-only dashboard mirror."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

STEP_TIMEOUT = 20
SSH_OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]


def _check_database(path: Path) -> None:
    # An empty file also passes SQLite's integrity check; it is not a saved DB.
    with path.open("rb") as handle:
        if handle.read(16) != b"SQLite format 3\x00":
            raise sqlite3.DatabaseError("Invalid SQLite snapshot")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise sqlite3.DatabaseError("Invalid SQLite snapshot")


def _atomic_write(path: Path, contents: bytes) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def keep_daily_snapshot(snapshot: Path, data_dir: Path, *, now: datetime | None = None,
                        timezone: str = "Asia/Riyadh") -> Path:
    """Retain the last successful immutable snapshot of each owner's day."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    day = now.astimezone(ZoneInfo(timezone)).strftime("%Y%m%d")
    daily = Path(data_dir) / "daily"
    daily.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = daily / f"mrmrktkt-{day}.db"
    fd, temporary = tempfile.mkstemp(prefix=".daily-", suffix=".db", dir=daily)
    try:
        # This is a verified immutable download, never the live WAL database.
        with os.fdopen(fd, "wb") as output, Path(snapshot).open("rb") as source:
            shutil.copyfileobj(source, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
        saved = sorted((path for path in daily.iterdir()
                        if re.fullmatch(r"mrmrktkt-\d{8}\.db", path.name)
                        and path.is_file() and not path.is_symlink()), reverse=True)
        for old in saved[30:]:
            old.unlink(missing_ok=True)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return destination


def _snapshot_timezone(config: bytes | None) -> str:
    if config is None:
        return "Asia/Riyadh"
    try:
        loaded = yaml.safe_load(config) or {}
        timezone = loaded.get("telegram", {}).get("timezone", "Asia/Riyadh")
        ZoneInfo(timezone)
        return timezone
    except (AttributeError, TypeError, ValueError, ZoneInfoNotFoundError, yaml.YAMLError):
        return "Asia/Riyadh"


def publish_snapshot(
    downloaded_db: Path,
    data_dir: Path,
    *,
    downloaded_config: Path | None = None,
) -> dict[str, str]:
    """Validate a download, then atomically publish its immutable snapshot name.

    The caller owns the downloaded files. The mirror, rather than the sync job,
    prunes old snapshots once it has finished switching database connections.
    """
    downloaded_db = Path(downloaded_db)
    data_dir = Path(data_dir).expanduser()
    _check_database(downloaded_db)
    # Read before publishing anything, so a missing config preserves the old copy.
    config = Path(downloaded_config).read_bytes() if downloaded_config else None
    snapshots = data_dir / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True, mode=0o700)
    now = datetime.now(UTC)
    name = f"mrmrktkt-{now:%Y%m%dT%H%M%S%fZ}.db"
    destination = snapshots / name
    if destination.exists():
        raise FileExistsError("Snapshot timestamp already exists")
    metadata = {"db": name, "taken_at": now.isoformat()}
    fd, temporary = tempfile.mkstemp(prefix=".download-", dir=snapshots)
    try:
        with os.fdopen(fd, "wb") as output, downloaded_db.open("rb") as source:
            shutil.copyfileobj(source, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
        if config is not None:
            _atomic_write(data_dir / "config.yaml", config)
        _atomic_write(data_dir / "current.json", json.dumps(metadata).encode())
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    finally:
        Path(temporary).unlink(missing_ok=True)
    keep_daily_snapshot(destination, data_dir, now=now, timezone=_snapshot_timezone(config))
    return metadata


@contextmanager
def _sync_lock(data_dir: Path) -> Iterator[bool]:
    """Use an OS lock, which is released even if the previous job was killed."""
    import fcntl

    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(data_dir / ".sync.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _python_command(executable: str) -> str:
    # SSH's command is always interpreted by the remote login shell. Only the
    # executable needs shell syntax; every data path travels as Python on stdin.
    if re.match(r"^[A-Za-z]:[\\/]", executable) or "\\" in executable:
        return "& '" + executable.replace("'", "''") + "' -"
    return shlex.quote(executable) + " -"


def _remote_python(host: str, executable: str, program: str) -> str:
    result = subprocess.run(
        ["ssh", *SSH_OPTIONS, "--", host, _python_command(executable)],
        input=program.encode("utf-8"),
        capture_output=True,
        timeout=STEP_TIMEOUT,
        check=True,
    )
    return result.stdout.decode("utf-8").strip()


def _fetch(host: str, remote_path: str, destination: Path) -> None:
    # Modern OpenSSH scp uses SFTP: the remote path is an argument, not a shell
    # fragment. Forward slashes also work for Windows drive-letter paths.
    if re.match(r"^[A-Za-z]:[\\/]", remote_path):
        remote_path = remote_path.replace("\\", "/")
    subprocess.run(
        ["scp", "-q", *SSH_OPTIONS, "--", f"{host}:{remote_path}", str(destination)],
        capture_output=True,
        timeout=STEP_TIMEOUT,
        check=True,
    )


def sync_snapshot(args: argparse.Namespace) -> None:
    """Back up remotely, download privately, and publish only a checked copy."""
    data_dir = Path(args.data).expanduser().resolve()
    with _sync_lock(data_dir) as acquired:
        if not acquired:
            return
        with tempfile.TemporaryDirectory(prefix=".sync-", dir=data_dir) as stage:
            stage_dir = Path(stage)
            temporary_name = f".mrmrktkt-mirror-{uuid4().hex}.db"
            program = f"""from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import time

source = Path({args.remote_db!r}).expanduser().resolve()
temporary = source.with_name({temporary_name!r})
fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
os.close(fd)
started = time.monotonic()
def progress(status, remaining, total):
    if time.monotonic() - started > 15:
        raise TimeoutError('Snapshot backup timed out')
try:
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original:
        with closing(sqlite3.connect(temporary)) as backup:
            original.backup(backup, pages=256, progress=progress)
except BaseException:
    temporary.unlink(missing_ok=True)
    raise
sys.stdout.buffer.write(str(temporary).encode('utf-8'))
"""
            downloaded_db = stage_dir / "database.db"
            try:
                remote_backup = _remote_python(args.ssh_host, args.remote_python, program)
                if not remote_backup or "\n" in remote_backup:
                    raise ValueError("Remote backup did not return a path")
                _fetch(args.ssh_host, remote_backup, downloaded_db)
            finally:
                # The name is known before SSH starts, so cleanup is attempted
                # even when the backup completes but the connection drops.
                _remote_python(
                    args.ssh_host,
                    args.remote_python,
                    "from pathlib import Path\n"
                    f"source = Path({args.remote_db!r}).expanduser().resolve()\n"
                    f"source.with_name({temporary_name!r}).unlink(missing_ok=True)\n",
                )
            downloaded_config = stage_dir / "config.yaml"
            _fetch(args.ssh_host, args.remote_config, downloaded_config)
            publish_snapshot(
                downloaded_db, data_dir, downloaded_config=downloaded_config,
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh-host", default="gpu")
    parser.add_argument("--remote-python", required=True, help="Remote Python executable (no arguments)")
    parser.add_argument("--remote-db", required=True)
    parser.add_argument("--remote-config", required=True)
    parser.add_argument("--data", required=True, help="Private mirror data directory on this computer")
    args = parser.parse_args(argv)
    try:
        sync_snapshot(args)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        # Do not expose remote output, config contents, paths, or credentials.
        print("Mirror sync unavailable; keeping the previous saved copy.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
