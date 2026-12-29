"""Bounded, standalone analyst measurement from a read-only daily backup.

No live database, broker, order execution, or bot lifecycle imports belong here.
The only market client is AlpacaDailyBars, isolated in a killable subprocess.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import logging
import multiprocessing
import os
import re
import secrets
import sqlite3
import stat
import sys
import time
import types
import unicodedata
from bisect import bisect_right
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import yaml

from mrmrktkt.core.scheduler import ET, get_market_close
from mrmrktkt.hunt.analyst_test import (
    ASSUMED_COST_BPS,
    MIN_COMPARABLES,
    MIN_IDEAS,
    PERCENTILE_FAIL,
    PERCENTILE_PASS,
    REGISTERED,
    analyst_verdict,
    daily_frame,
    excess_after_cost,
    fill_totals,
    finite,
    finite_sum,
    json_safe,
    pick_percentile,
    prior_session,
    trading_day,
    wait_value,
)
from mrmrktkt.hunt.analyst_test_result import COHORT_START_VERSIONS, cohort_ranges

MAX_FILE_BYTES = 2_000_000
MAX_ROW_BYTES = 262_144
MAX_EVIDENCE_BYTES = 16_000_000
MAX_IDEAS = 1_000
MAX_PUBLISHED_IDEAS = 500
MAX_SYMBOLS = 1_000
MAX_HISTORY_DAYS = 400
BATCH_SYMBOLS = 100
REQUEST_SECONDS = 30
JOB_SECONDS = 540
_BACKUP_NAME = re.compile(r"mrmrktkt-(\d{8})\.db\Z")
_SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,9}(?:-[A-Z0-9]{1,4})?\Z")
_MEMBERSHIP_NAME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.json\Z")
_IDEA_NAME = re.compile(r"[0-9]+\.json\Z")
_TEMP_NAME = re.compile(r"\.(?:analyst|market)-[a-f0-9]{32}\.tmp\Z")


class ResourceLimitError(ValueError):
    """A bound was reached; never silently truncate the verdict cohort."""


class MarketDataUnavailable(RuntimeError):
    """A sanitized market-data failure."""


class OutputConfinementError(RuntimeError):
    """Refuse every output mutation when its filesystem boundary is unsafe."""


class _OutputFiles:
    """Hold no-follow directory descriptors for every output operation."""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve(strict=True)
        self.root = None
        self.folders = {}
        try:
            self.root = os.open(self.data_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            self._open_folder("", self.root, "analyst_test")
            if "" in self.folders:
                for name in ("membership", "ideas"):
                    self._open_folder(name, self.folders[""], name)
            # Check every existing directory and file before creating anything.
            for folder, descriptor in self.folders.items():
                for name in os.listdir(descriptor):
                    metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                    if stat.S_ISLNK(metadata.st_mode):
                        raise OutputConfinementError
                    if self._file_name(folder, name):
                        self._regular(folder, name)
            for folder in ("", "membership", "ideas"):
                if folder not in self.folders:
                    self.verify()
                    parent = self.root if not folder else self.folders[""]
                    os.mkdir(folder or "analyst_test", mode=0o750, dir_fd=parent)
                    self._open_folder(folder, parent, folder or "analyst_test")
            self.verify()
        except (OSError, AttributeError, OutputConfinementError) as exc:
            self.close()
            raise OutputConfinementError from exc

    @staticmethod
    def _same(left, right):
        return (left.st_dev, left.st_ino) == (right.st_dev, right.st_ino)

    @staticmethod
    def _file_name(folder, name):
        return bool(_TEMP_NAME.fullmatch(name) or (not folder and name == "result.json")
                    or (folder == "membership" and _MEMBERSHIP_NAME.fullmatch(name))
                    or (folder == "ideas" and _IDEA_NAME.fullmatch(name)))

    def _open_folder(self, folder, parent, name):
        try:
            metadata = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid():
            raise OutputConfinementError
        descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        self.folders[folder] = descriptor
        if not self._same(metadata, os.fstat(descriptor)):
            raise OutputConfinementError

    def verify(self):
        try:
            metadata = self.data_dir.stat(follow_symlinks=False)
            if not stat.S_ISDIR(metadata.st_mode) or not self._same(metadata, os.fstat(self.root)):
                raise OutputConfinementError
            for folder, descriptor in self.folders.items():
                parent = self.root if not folder else self.folders[""]
                metadata = os.stat(folder or "analyst_test", dir_fd=parent, follow_symlinks=False)
                if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
                        or not self._same(metadata, os.fstat(descriptor))):
                    raise OutputConfinementError
        except OSError as exc:
            raise OutputConfinementError from exc

    def _regular(self, folder, name):
        if not self._file_name(folder, name):
            raise OutputConfinementError
        try:
            metadata = os.stat(name, dir_fd=self.folders[folder], follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid():
            raise OutputConfinementError
        return metadata

    def exists(self, folder, name):
        self.verify()
        return self._regular(folder, name) is not None

    def read(self, folder, name):
        self.verify()
        metadata = self._regular(folder, name)
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.folders[folder])
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise OutputConfinementError from exc
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if metadata is None or not stat.S_ISREG(opened.st_mode) or not self._same(metadata, opened):
                raise OutputConfinementError
            raw = stream.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise ValueError("Oversized JSON")
        return json.loads(raw)

    def temporary(self, folder, prefix):
        self.verify()
        name = f".{prefix}-{secrets.token_hex(16)}.tmp"
        try:
            descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o640, dir_fd=self.folders[folder])
        except OSError as exc:
            raise OutputConfinementError from exc
        return name, descriptor

    def unlink(self, folder, name):
        self.verify()
        if self._regular(folder, name) is not None:
            os.unlink(name, dir_fd=self.folders[folder])

    def close(self):
        for descriptor in self.folders.values():
            os.close(descriptor)
        self.folders.clear()
        if self.root is not None:
            os.close(self.root)
            self.root = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _utc(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(value, datetime):
        raise TypeError("Invalid timestamp")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _json(value):
    if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_ROW_BYTES:
        raise ValueError("Invalid evidence")
    def reject_constant(_):
        raise ValueError("Non-finite evidence")

    return json.loads(value, parse_constant=reject_constant)


def _read_json(path, maximum=MAX_FILE_BYTES):
    with Path(path).open("rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("Oversized JSON")
    return json.loads(raw)


def _database_text(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None  # Invalid TEXT becomes malformed evidence in that row only.


def _atomic_write(output, folder, name, value):
    """Publish a complete, strict JSON file; never expose the temporary content."""
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(payload) >= MAX_FILE_BYTES:
        raise ResourceLimitError("Result too large")
    output.verify()
    output._regular(folder, name)
    temporary = None
    try:
        temporary, descriptor = output.temporary(folder, "analyst")
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), 0o640)
            created = os.fstat(stream.fileno())
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        output.verify()
        output._regular(folder, name)
        source = output._regular(folder, temporary)
        if source is None or not output._same(created, source):
            raise OutputConfinementError
        os.replace(temporary, name, src_dir_fd=output.folders[folder], dst_dir_fd=output.folders[folder])
    finally:
        if temporary is not None:
            output.unlink(folder, temporary)


def _backup_date(path):
    match = _BACKUP_NAME.fullmatch(path.name)
    if match:
        try:
            return datetime.strptime(match[1], "%Y%m%d").date().isoformat()
        except ValueError:
            pass
    return None


def select_backup(data_dir: Path, override=None) -> Path:
    if override is None:
        candidates = [(day, path) for path in (data_dir / "backups").glob("mrmrktkt-*.db")
                      if (day := _backup_date(path)) is not None and path.is_file()]
        if not candidates:
            raise FileNotFoundError("No backup")
        override = max(candidates, key=lambda item: item[0])[1]
    path = Path(override).resolve(strict=True)
    live = (data_dir / "mrmrktkt.db").resolve()
    if path == live or (live.exists() and os.path.samefile(path, live)):
        raise ValueError("Live database refused")
    if not path.is_file():
        raise ValueError("Backup is not a file")
    return path


def _symbols(values):
    if not isinstance(values, list) or not values or len(values) > MAX_SYMBOLS:
        raise ValueError("Invalid membership")
    if any(not isinstance(value, str) or not _SYMBOL.fullmatch(value) for value in values):
        raise ValueError("Invalid symbol")
    return sorted(set(values))


def _memberships(data_dir, output, now, errors):
    """Capture the first observation of each NY day, without backdating it."""
    today = now.astimezone(ET).date()
    name = f"{today.isoformat()}.json"
    if not output.exists("membership", name):
        try:
            cache = _read_json(data_dir / "stock_universe.json")
            indexes = cache["indexes"]
            if cache.get("version") != 2 or not isinstance(indexes, dict) or not indexes.get("sp500"):
                raise ValueError("Invalid universe")
            symbols, fetched = set(), {}
            for key in ("sp500", "nasdaq100", "sp400"):
                group = indexes.get(key)
                if not group or not group.get("symbols"):
                    if key == "sp500":
                        raise ValueError("Missing required index")
                    continue
                stamp = group.get("fetched_at")
                if not finite(stamp) or not 0 <= now.timestamp() - stamp <= 3 * 86400:
                    raise ValueError("Stale universe")
                symbols.update(_symbols(group["symbols"]))
                fetched[key] = stamp
            if len(symbols) > MAX_SYMBOLS:
                raise ResourceLimitError("Membership too large")
            _atomic_write(output, "membership", name, {"at": now.isoformat(), "symbols": sorted(symbols),
                                                       "source_fetched_at": fetched})
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            errors.add("membership_unavailable")
    saved = []
    cutoff = today - timedelta(days=399)
    output.verify()
    for name in sorted(os.listdir(output.folders["membership"])):
        if not _MEMBERSHIP_NAME.fullmatch(name) or not output.exists("membership", name):
            continue
        try:
            day = date.fromisoformat(name[:-5])
        except ValueError:
            continue
        if day < cutoff:
            output.unlink("membership", name)
            continue
        if day > today:
            continue
        try:
            row = output.read("membership", name)
            observed, symbols = _utc(row["at"]), _symbols(row["symbols"])
            if observed <= now and observed.astimezone(ET).date() == day:
                saved.append({"at": observed.isoformat(), "symbols": symbols})
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            continue
    return saved


def _membership_at(memberships, opened):
    eligible = [item for item in memberships if _utc(item["at"]) <= opened
                and 0 <= (opened.astimezone(ET).date() - _utc(item["at"]).astimezone(ET).date()).days <= 7]
    return max(eligible, key=lambda item: item["at"]) if eligible else None


def _assumed_cost(data_dir):
    path = data_dir / "config.yaml"
    if not path.exists():
        return ASSUMED_COST_BPS
    with path.open("rb") as stream:
        raw = stream.read(MAX_ROW_BYTES + 1)
    if len(raw) > MAX_ROW_BYTES:
        raise ResourceLimitError("Config too large")
    config = yaml.safe_load(raw) or {}
    cost = config.get("v2", {}).get("hunt", {}).get("assumed_cost_bps", ASSUMED_COST_BPS)
    if not finite(cost) or cost < 0:
        raise ValueError("Invalid assumed cost")
    return float(cost)


def _truncate_text(value, limit):
    """Keep complete sentences or words when possible, with a strict character cap."""
    if len(value) <= limit:
        return value
    prefix = value[:limit]
    boundaries = [index + 1 for index, character in enumerate(prefix)
                  if character in ".!?" and value[index + 1:index + 2].isspace()]
    if boundaries:
        return prefix[:boundaries[-1]].rstrip()
    if value[limit:limit + 1].isspace():
        return prefix.rstrip()
    boundary = max((index for index, character in enumerate(prefix) if character.isspace()), default=limit)
    return prefix[:boundary].rstrip()


def _title(proposal):
    value = proposal.get("title", "") if isinstance(proposal, dict) else ""
    if not isinstance(value, str):
        return ""
    value = "".join(" " if unicodedata.category(character) in {"Cc", "Cf", "Cs"} else character
                    for character in value)
    return _truncate_text(value, 200)


def _blank(record, reason):
    def stamp(value):
        try:
            return _utc(value).isoformat() if value is not None else None
        except (ValueError, TypeError, OverflowError):
            return None

    return {"id": record["id"], "title": _title(record.get("proposal")),
            "opened": stamp(record.get("opened_at")), "closed": stamp(record.get("closed_at")),
            "return": None, "excess_after_cost": None, "pick_percentile": None, "wait_value": None,
            "invested_usd": None, "provisional": record.get("status") != "closed",
            "pick_comparison": {"value": None, "included": 0, "excluded": 0,
                                "membership": "unavailable", "reason": reason},
            "measurement_window": {"start": None, "end": None}}


def _load_evidence(connection, memberships, cost, now, deadline):
    rows, bytes_read = [], 0
    connection.row_factory = sqlite3.Row
    for raw in connection.execute(
        "SELECT id, CASE WHEN length(CAST(proposal AS BLOB))<=262144 THEN proposal ELSE NULL END AS proposal, "
        "status, opened_at, closed_at, created_at, run_id FROM theses ORDER BY id",
    ):
        if len(rows) >= MAX_IDEAS or time.monotonic() > deadline:
            raise ResourceLimitError("Evidence bound")
        record = dict(raw)
        # Run attribution is independent of the cached measurement fingerprint.
        run_id = record.pop("run_id")
        unknown_status = record["status"] not in {"waiting", "pending_entry", "open", "closing", "closed", "rejected"}
        if unknown_status:
            # Corrupt lifecycle evidence cannot safely exclude a possible closed purchase.
            record["status"] = "closed"
        evidence = {"record": record, "run_id": run_id, "bought": bool(record["opened_at"]), "malformed": False,
                    "events": [], "intents": {}, "membership": None, "symbols": set(),
                    "start": None, "end": None, "price_start": None}
        rows.append(evidence)
        try:
            if unknown_status:
                raise ValueError("Invalid status")
            bytes_read += len((record["proposal"] or "").encode("utf-8"))
            record["proposal"] = _json(record["proposal"])
            if (not isinstance(record["proposal"], dict)
                    or not isinstance(record["proposal"].get("title", ""), str)
                    or record["proposal"].get("kind") not in {"enter_now", "wait_for_trigger"}):
                raise TypeError("Invalid proposal")
            for key in ("created_at", "opened_at", "closed_at"):
                if record[key] is not None:
                    _utc(record[key])
            events = evidence["events"]
            event_bytes = 0
            for event_number, event in enumerate(connection.execute(
                "SELECT kind, CASE WHEN length(CAST(detail AS BLOB))<=262144 THEN detail ELSE NULL END AS detail, at "
                "FROM thesis_events WHERE thesis_id=? ORDER BY at,id",
                (record["id"],),
            )):
                event = dict(event)
                if event_number >= 1000 or not isinstance(event["kind"], str):
                    raise ValueError("Invalid event history")
                if event["kind"] != "fill":
                    continue
                evidence["bought"] = True  # Damage in any fill cannot prove no purchase.
                event_bytes += len((event["detail"] or "").encode("utf-8"))
                bytes_read += len((event["detail"] or "").encode("utf-8"))
                if len(events) >= 1000 or event_bytes > MAX_ROW_BYTES:
                    raise ValueError("Oversized fill history")
                event["detail"] = _json(event["detail"])
                _utc(event["at"])
                events.append(event)
            events.sort(key=lambda event: _utc(event["at"]))
            invested, proceeds, held = fill_totals(events)
            if events and invested is None:
                raise ValueError("Invalid fills")
            purchases = [event for event in events if event["detail"]["side"] == "buy"]
            sales = [event for event in events if event["detail"]["side"] == "sell"]
            evidence["bought"] = bool(purchases) or bool(record["opened_at"])
            if evidence["bought"] and not purchases:
                raise ValueError("Missing purchase")
            if record["status"] == "closed" and purchases and (held or not sales):
                raise ValueError("Incomplete closed fills")
            if purchases:
                opened = min(_utc(event["at"]) for event in purchases)
                evidence["start"] = opened.astimezone(ET).date()
                evidence["membership"] = _membership_at(memberships, opened)
                evidence["symbols"].update(evidence["membership"]["symbols"] if evidence["membership"] else [])
                evidence["symbols"].update(held)
                evidence["symbols"].add("SPY")
                evidence["end"] = (max(_utc(event["at"]).astimezone(ET).date() for event in sales)
                                   if not held else now.astimezone(ET).date())
                if evidence["end"] < evidence["start"]:
                    raise ValueError("Invalid fill window")
            proposal = record["proposal"]
            picks = set()
            if proposal.get("kind") == "wait_for_trigger":
                for scenario in proposal.get("scenarios", []):
                    for pick in scenario.get("picks", []):
                        picks.update(_symbols([pick["symbol"]]))
                evidence["symbols"].update(picks)
                evidence["price_start"] = prior_session(_utc(record["created_at"]).astimezone(ET).date())
                if not purchases:
                    until = date.fromisoformat(proposal["deadline"]) if proposal.get("deadline") else now.astimezone(ET).date()
                    evidence["end"] = prior_session(min(until, now.astimezone(ET).date()))
            evidence["picks"] = sorted(picks)
            evidence["price_start"] = evidence["price_start"] or evidence["start"]
            for order_id in {event["detail"].get("client_order_id") for event in events}:
                if not isinstance(order_id, str):
                    continue
                intent = connection.execute(
                    "SELECT CASE WHEN length(CAST(content_snippet AS BLOB))<=262144 THEN content_snippet ELSE NULL END "
                    "FROM events WHERE source='v2-hunt' AND event_type='order_intent' "
                    "AND headline=? ORDER BY id DESC LIMIT 1", (order_id,),
                ).fetchone()
                if intent:
                    value = _json(intent[0])
                    if not isinstance(value, dict):
                        raise ValueError("Invalid order intent")
                    evidence["intents"][order_id] = value
                    bytes_read += len(intent[0].encode("utf-8"))
            evidence.update(invested=invested, proceeds=proceeds, held=held)
            fingerprint = {"record": record, "events": events, "intents": evidence["intents"],
                           "cost": cost, "version": 3}
            evidence["fingerprint"] = hashlib.sha256(json.dumps(fingerprint, sort_keys=True, allow_nan=False).encode()).hexdigest()
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            evidence["malformed"] = True
            # Corrupt proposals/audits cannot establish that a closed idea never bought.
            evidence["bought"] = evidence["bought"] or record["status"] == "closed"
        if bytes_read > MAX_EVIDENCE_BYTES:
            raise ResourceLimitError("Evidence too large")
    return rows


def _run_cohort(usage):
    try:
        version = _json(usage).get("context_version")
    except (ValueError, AttributeError, RecursionError):
        return 1
    return bisect_right(COHORT_START_VERSIONS, version) if type(version) is int and version >= 1 else 1


def _load_runs(connection, deadline):
    """Count each run once, including runs that proposed no ideas."""
    spend, by_run = [], {}
    costs = {i: [] for i in range(1, len(COHORT_START_VERSIONS) + 1)}
    first_runs = {}
    for run_id, at, value, usage in connection.execute(
        "SELECT id, at, cost_usd, CASE WHEN length(CAST(usage AS BLOB))<=262144 THEN usage END FROM judge_runs",
    ):
        if time.monotonic() > deadline:
            raise ResourceLimitError("Evidence deadline")
        if len(spend) >= 100_000:
            raise ResourceLimitError("Too many analyst runs")
        number = _run_cohort(usage)
        by_run[run_id] = number
        cost = value if finite(value) and value >= 0 else None
        spend.append(cost)
        costs[number].append(cost)
        try:
            stamp = _utc(at)
        except (TypeError, ValueError, OverflowError):
            continue
        if number not in first_runs or stamp < first_runs[number]:
            first_runs[number] = stamp

    def total(values):
        return None if None in values else finite_sum(values)

    cohorts = [(first_runs[i].isoformat() if i in first_runs else None, total(values))
               for i, values in costs.items()]
    return total(spend), by_run, cohorts


class _NoTradingImports(importlib.abc.MetaPathFinder):
    """Fail closed if a future data-SDK version starts importing order clients."""

    def find_spec(self, fullname, path=None, target=None):
        if (fullname.startswith(("mrmrktkt.execution", "mrmrktkt.strategy"))
                or fullname in {"alpaca.trading.client", "alpaca.trading.stream", "alpaca.trading.requests"}):
            raise ImportError("Order code is forbidden in the analyst job")


def _market_bars_class():
    # alpaca.data.requests needs trading.enums.ContractType, but the installed
    # SDK's trading/__init__.py eagerly imports its order client. A namespace
    # package exposes those enums without running that unrelated initializer.
    # This compatibility boundary exists only inside the short-lived data child.
    spec = importlib.util.find_spec("alpaca")
    package = types.ModuleType("alpaca.trading")
    package.__path__ = [str(Path(next(iter(spec.submodule_search_locations))) / "trading")]
    package.__package__ = "alpaca.trading"
    package.__spec__ = importlib.machinery.ModuleSpec("alpaca.trading", loader=None, is_package=True)
    sys.modules["alpaca.trading"] = package
    sys.meta_path.insert(0, _NoTradingImports())
    from mrmrktkt.data.alpaca_bars import AlpacaDailyBars

    return AlpacaDailyBars


def _market_worker(data_dir, result_name, symbols, lookback):
    """Child owns SDK threads; the parent can kill DNS or thread-shutdown stalls."""
    logging.disable(logging.CRITICAL)
    try:
        with _OutputFiles(data_dir) as output:
            try:
                bars = _market_bars_class()(os.environ["MRMRKTKT_ALPACA_API_KEY"], os.environ["MRMRKTKT_ALPACA_API_SECRET"])
                frame = asyncio.run(bars.closes(symbols, lookback))
                if len(frame) > MAX_HISTORY_DAYS or len(frame.columns) > BATCH_SYMBOLS:
                    raise ResourceLimitError("Market data too large")
                value = {"frame": json.loads(frame.to_json(orient="split", date_format="iso"))}
            except OutputConfinementError:
                raise
            except Exception as exc:  # noqa: BLE001 -- only the exception class crosses the boundary
                value = {"error": type(exc).__name__}
            _atomic_write(output, "", result_name, value)
    except OutputConfinementError:
        print("output_confinement", file=sys.stderr)
        raise SystemExit(2) from None
    except Exception as exc:  # noqa: BLE001 -- even disk failures must not print a traceback
        print(type(exc).__name__, file=sys.stderr)


def _fetch_batch(symbols, lookback, timeout, output):
    context = multiprocessing.get_context("spawn")
    name, descriptor = output.temporary("", "market")
    os.close(descriptor)
    process = context.Process(target=_market_worker, args=(output.data_dir, name, symbols, lookback), daemon=True)
    try:
        process.start()
        process.join(timeout)
        if process.is_alive():
            raise TimeoutError("Market-data deadline")
        if process.exitcode == 2:
            raise OutputConfinementError
        result = output.read("", name)
        if result.get("error") is not None:
            # A remote exception's message is never transported or printed.
            print(result["error"], file=sys.stderr)
            raise MarketDataUnavailable
        frame = result["frame"]
        return pd.DataFrame(frame["data"], columns=frame["columns"], index=pd.to_datetime(frame["index"]))
    finally:
        if process.is_alive():
            process.kill()
        if process.pid is not None:
            process.join(timeout=1)
        output.unlink("", name)


def _cache_read(output, identity, evidence):
    """Caches are evidence-specific; saved legacy scores are never consulted."""
    try:
        cache = output.read("ideas", f"{identity}.json")
        if not isinstance(cache, dict) or set(cache) != {"fingerprint", "membership", "idea"}:
            return None
        item = cache["idea"]
        if cache.get("fingerprint") != evidence["fingerprint"] or item["provisional"] is not False:
            return None
        if item["id"] != evidence["record"]["id"] or item["measurement_window"] != {
            "start": evidence["start"].isoformat(), "end": evidence["end"].isoformat(),
        }:
            return None
        if not _cache_complete(item) or (evidence["record"]["proposal"].get("kind") == "wait_for_trigger"
                                         and item.get("wait_value") is None):
            return None
        opened = min(_utc(event["at"]) for event in evidence["events"] if event["detail"]["side"] == "buy").isoformat()
        proof = cache["membership"]
        if proof is None:
            if item["pick_percentile"] is not None or evidence["membership"] is not None:
                return None
        else:
            if not isinstance(proof, dict) or set(proof) != {"at", "symbols"}:
                return None
            symbols = _symbols(proof["symbols"])
            if symbols != proof["symbols"] or _membership_at([proof], _utc(opened)) != proof:
                return None
            comparison = item["pick_comparison"]
            if (item["pick_percentile"] is None or comparison["included"] + comparison["excluded"] != len(symbols)
                    or (evidence["membership"] is not None and evidence["membership"] != proof)):
                return None
            # The proof travels with finalized measures so 400-day membership
            # retention cannot erase a valid historical comparison.
        closed = _utc(evidence["record"]["closed_at"]).isoformat() if evidence["record"]["closed_at"] else None
        if (item["opened"] != opened or item["closed"] != closed
                or item["title"] != _title(evidence["record"]["proposal"])):
            return None
        expected_return = evidence["proceeds"] / evidence["invested"] - 1
        if abs(item["return"] - expected_return) > 1e-12 or item["invested_usd"] != evidence["invested"]:
            return None
        # Reject malformed/nan fields even outside the core reusable measures.
        if json_safe(item) != item or len(json.dumps(item, allow_nan=False)) > MAX_ROW_BYTES:
            return None
        return item
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ZeroDivisionError, OverflowError, RecursionError):
        return None


def _cache_complete(item):
    from mrmrktkt.hunt.analyst_test_result import validate_idea

    if not validate_idea(item):
        return False
    if item.get("provisional") is not False or not finite(item.get("return")) or item["return"] < -1:
        return False
    if not finite(item.get("excess_after_cost")) or not finite(item.get("invested_usd")) or item["invested_usd"] <= 0:
        return False
    comparison = item.get("pick_comparison")
    if not isinstance(comparison, dict) or set(comparison) != {"value", "included", "excluded", "membership", "reason"}:
        return False
    if any(type(comparison.get(key)) is not int or not 0 <= comparison[key] <= MAX_SYMBOLS for key in ("included", "excluded")):
        return False
    percentile = item.get("pick_percentile")
    if percentile is None:
        if (comparison["reason"] != "no_membership_at_open" or comparison["membership"] != "unavailable"
                or comparison["value"] is not None or comparison["included"] != 0 or comparison["excluded"] != 0):
            return False
    elif (not finite(percentile) or not 0 <= percentile <= 100 or comparison["value"] != percentile
          or comparison["reason"] is not None or comparison["membership"] != "as_of_open"
          or comparison["included"] < MIN_COMPARABLES):
        return False
    waiting = item.get("wait_value")
    return not (waiting is not None and (not isinstance(waiting, dict)
            or set(waiting) != {"buy_at_once_return", "actual_return", "wait_value"}
            or not all(finite(value) for value in waiting.values())
            or waiting["buy_at_once_return"] < -1 or waiting["actual_return"] < -1
            or abs(waiting["actual_return"] - waiting["buy_at_once_return"] - waiting["wait_value"]) > 1e-9))


def _measure(evidence, frame, cost, now):
    record = evidence["record"]
    item = _blank(record, "not_bought")
    if evidence["malformed"]:
        return _blank(record, "malformed_evidence"), False
    start, end = evidence["start"], evidence["end"]
    invested, proceeds, held = evidence["invested"], evidence["proceeds"], evidence["held"]
    actual, unavailable = None, False
    if evidence["bought"]:
        item["opened"] = min(_utc(event["at"]) for event in evidence["events"]
                             if event["detail"]["side"] == "buy").isoformat()
        if record["status"] == "closed" or not held:
            actual = proceeds / invested - 1
        else:
            after = max(_utc(event["at"]).astimezone(ET).date() for event in evidence["events"])
            days = [day for day in frame.index if day >= after and all(
                symbol in frame and finite(frame.loc[day, symbol]) and frame.loc[day, symbol] > 0 for symbol in held)]
            end = max(days) if days else None
            if end is not None:
                actual = (proceeds + sum(quantity * frame.loc[end, symbol] for symbol, quantity in held.items())) / invested - 1
        item.update(invested_usd=invested, **{"return": actual})
        benchmark = None
        if start in frame.index and end in frame.index and "SPY" in frame:
            opening, closing = frame.loc[start, "SPY"], frame.loc[end, "SPY"]
            if finite(opening) and opening > 0 and finite(closing) and closing > 0:
                benchmark = float(closing / opening - 1)
        if finite(actual) and finite(benchmark):
            item["excess_after_cost"] = excess_after_cost(actual - benchmark, evidence["events"], evidence["intents"], cost)
        else:
            unavailable = True
        membership = evidence["membership"]
        if membership is None:
            item["pick_comparison"]["reason"] = "no_membership_at_open"
        elif start is not None and end is not None:
            comparison = pick_percentile(frame, membership["symbols"], start, end, actual, membership="as_of_open")
            item.update(pick_percentile=comparison["value"], pick_comparison=comparison)
            if comparison["value"] is None and comparison["excluded"]:
                unavailable = True
        else:
            unavailable = True
    if record["proposal"].get("kind") == "wait_for_trigger":
        if not evidence["bought"]:
            latest = frame.index[-1] if len(frame.index) else None
            end = min(end, latest) if end is not None and latest is not None else None
        item["wait_value"] = (wait_value(frame, evidence["picks"], evidence["price_start"], end,
                                        actual if evidence["bought"] else 0.0) if end is not None else
                              {"buy_at_once_return": None, "actual_return": actual, "wait_value": None})
        unavailable |= item["wait_value"]["wait_value"] is None
    item["measurement_window"] = {"start": start.isoformat() if start else None, "end": end.isoformat() if end else None}
    if unavailable and item["pick_comparison"]["reason"] != "no_membership_at_open":
        item["pick_comparison"]["reason"] = "market_data_unavailable"
    return json_safe(item), unavailable


def _score(rows, measured, spend):
    closed = [row for row in rows if row["record"]["status"] == "closed"]
    bought = [measured[row["record"]["id"]] for row in closed if row["bought"]]
    score = analyst_verdict(bought, spend)
    score["facts"]["total_closed_ideas"] = len(closed)
    score["summary"] = _truncate_text(score["summary"], 400)
    return score


def run_job(data_dir, db_path=None, *, now=None, fetch_closes=None):
    """Return (published result, exit code); tests inject one synchronous fake fetch.

    Hard market budget: at most 10 sequential batches, 100 symbols each, 30s each.
    All ideas share at most 400 daily rows x 1,000 symbols (3.2 MB numeric data).
    Membership retains 400 days; evidence is limited to 16 MB / 1,000 ideas.
    A 540s job deadline leaves 60s inside the service's 600s / 400MiB envelope.
    """
    began = time.monotonic()
    deadline = began + JOB_SECONDS
    now, data_dir = _utc(now or datetime.now(UTC)), Path(data_dir).resolve(strict=True)
    backup = select_backup(data_dir, db_path)
    with _OutputFiles(data_dir) as output:
        return _run_measurement(data_dir, backup, now, fetch_closes, began, deadline, output)


def _run_measurement(data_dir, backup, now, fetch_closes, began, deadline, output):
    errors = set()
    memberships = _memberships(data_dir, output, now, errors)
    cost = _assumed_cost(data_dir)
    # immutable is safe because backups are complete SQLite backup snapshots.
    with sqlite3.connect(backup.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=1) as connection:
        connection.text_factory = _database_text
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA cache_size=-2048")
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        evidence = _load_evidence(connection, memberships, cost, now, deadline)
        spend, by_run, cohort_runs = _load_runs(connection, deadline)
    if spend is None:
        errors.add("malformed_evidence")
    measured, reused, pending, symbols, earliest = {}, 0, [], set(), None
    for row in evidence:
        identity = row["record"]["id"]
        if row["malformed"]:
            measured[identity] = _blank(row["record"], "malformed_evidence")
            errors.add("malformed_evidence")
            continue
        cached = (_cache_read(output, identity, row)
                  if row["record"]["status"] == "closed" and row["bought"] else None)
        if cached is not None:
            measured[identity], reused = cached, reused + 1
            continue
        start = row["price_start"]
        if start is not None and (now.astimezone(ET).date() - start).days > MAX_HISTORY_DAYS:
            measured[identity] = _blank(row["record"], "resource_limit")
            errors.add("resource_limit")
            continue
        pending.append(row)
        symbols.update(row["symbols"])
        if start is not None:
            earliest = min(start, earliest) if earliest else start
    frame, failed_symbols = pd.DataFrame(), set()
    if len(symbols) > MAX_SYMBOLS:
        errors.add("resource_limit")
    elif symbols:
        # Calendar count safely upper-bounds the trading rows needed by every window.
        lookback = min(MAX_HISTORY_DAYS, max(1, (now.astimezone(ET).date() - earliest).days + 5)) if earliest else 1
        frames = []
        symbols = sorted(symbols)
        for offset in range(0, len(symbols), BATCH_SYMBOLS):
            timeout = min(REQUEST_SECONDS, deadline - time.monotonic())
            if timeout <= 0:
                errors.add("resource_limit")
                break
            batch = symbols[offset:offset + BATCH_SYMBOLS]
            try:
                part = (fetch_closes(batch, lookback) if fetch_closes else _fetch_batch(batch, lookback, timeout, output))
                part = daily_frame(part)
                if len(part) > MAX_HISTORY_DAYS or len(part.columns) > BATCH_SYMBOLS:
                    raise ResourceLimitError("Oversized market data")
                part = part.loc[[day for day in part.index if trading_day(day)
                                 and datetime.combine(day, get_market_close(day), ET) <= now],
                                [symbol for symbol in part if symbol in batch]]
                frames.append(part)
            except OutputConfinementError:
                raise
            except Exception as exc:  # noqa: BLE001 -- partial results survive every market-data failure
                print(type(exc).__name__, file=sys.stderr)
                errors.add("market_data_unavailable")
                failed_symbols.update(batch)
        if frames:
            frame = pd.concat(frames, axis=1).sort_index()
    for row in pending:
        identity = row["record"]["id"]
        if time.monotonic() > deadline or len(symbols) > MAX_SYMBOLS:
            measured[identity] = _blank(row["record"], "resource_limit")
            errors.add("resource_limit")
            continue
        try:
            item, unavailable = _measure(row, frame, cost, now)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, ZeroDivisionError):
            item, unavailable = _blank(row["record"], "malformed_evidence"), False
            errors.add("malformed_evidence")
        if (row["membership"] and failed_symbols.intersection(row["membership"]["symbols"])
                and item["pick_comparison"]["reason"] != "malformed_evidence"):
            # A failed request cannot select a favorable comparison population.
            # Missing bars within a successful response still follow the pure
            # comparable/excluded rules; a known transport failure does not.
            item["pick_percentile"] = None
            item["pick_comparison"].update(value=None, reason="market_data_unavailable")
            unavailable = True
        measured[identity] = item
        if unavailable:
            errors.add("market_data_unavailable")
        if _cache_complete(item):
            _atomic_write(output, "ideas", f"{identity}.json", {
                "fingerprint": row["fingerprint"], "membership": row["membership"], "idea": item,
            })
    # Score all evidence before limiting the published list to recent ideas.
    grouped = {i: [] for i in range(1, len(COHORT_START_VERSIONS) + 1)}
    for row in evidence:
        number = by_run.get(row["run_id"], 1)
        measured[row["record"]["id"]]["cohort"] = number
        grouped[number].append(row)
    cohorts = []
    for rows, (start, end), (first_run, subtotal) in zip(grouped.values(), cohort_ranges(), cohort_runs, strict=True):
        cohorts.append({"from_version": start, "to_version": end, "first_run_at": first_run,
                        **_score(rows, measured, subtotal)})

    def recent(row):
        record = row["record"]
        for field in ("closed_at", "opened_at", "created_at"):
            try:
                return _utc(record[field]), record["id"]
            except (ValueError, TypeError, OverflowError):
                continue
        return datetime.min.replace(tzinfo=UTC), record["id"]

    published = sorted(evidence, key=recent, reverse=True)[:MAX_PUBLISHED_IDEAS]
    # Keep the existing stable presentation order within the retained recent set.
    published_ids = {row["record"]["id"] for row in published}
    result = {"as_of": now.isoformat(), **_score(evidence, measured, spend),
              "rule": {"min_ideas": MIN_IDEAS, "percentile_pass": PERCENTILE_PASS,
                       "percentile_fail": PERCENTILE_FAIL, "assumed_cost_bps": cost, "registered": REGISTERED},
              "ideas": [measured[row["record"]["id"]] for row in evidence if row["record"]["id"] in published_ids],
              "cohorts": cohorts,
              "ideas_truncated": len(evidence) > MAX_PUBLISHED_IDEAS, "generated_at": now.isoformat(),
              "source_backup": {"file": backup.name, "date": _backup_date(backup)},
              "job": {"duration_seconds": round(time.monotonic() - began, 6),
                      "ideas_measured": len(evidence) - reused, "ideas_reused": reused, "errors": sorted(errors)}}
    from mrmrktkt.hunt.analyst_test_result import validate_result

    if not validate_result(result):
        raise ValueError("Invalid generated result")
    _atomic_write(output, "", "result.json", result)
    return result, int(bool(errors & {"market_data_unavailable", "resource_limit"}))


def run_command(data_dir, db_path=None):
    try:
        result, code = run_job(data_dir, db_path)
    except OutputConfinementError:
        print("output_confinement", file=sys.stderr)
        print("Analyst test failed; no new result published.")
        return 1
    except Exception as exc:  # noqa: BLE001 -- CLI logs must never expose credentials or raw database contents
        print(type(exc).__name__, file=sys.stderr)
        print("Analyst test failed; no new result published.")
        return 1
    job = result["job"]
    print(f"Analyst test: {result['verdict']}; {job['ideas_measured']} measured, "
          f"{job['ideas_reused']} reused, {len(job['errors'])} error categories.")
    return code
