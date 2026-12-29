"""Bounded, file-only access to the separately produced analyst test."""
from __future__ import annotations

import asyncio
import json
import math
import os
import stat
import unicodedata
from collections import OrderedDict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Lock
from weakref import WeakKeyDictionary

MAX_BYTES = 2 * 1024 * 1024
MAX_IDEAS = 500
COHORT_START_VERSIONS = (1, 7)
SUMMARY_LIMIT = 400
TITLE_LIMIT = 200
STRING_LIMIT = 100
READ_TIMEOUT = 0.15
ERROR_CATEGORIES = frozenset({"membership_unavailable", "malformed_evidence", "resource_limit", "market_data_unavailable"})
COMPARISON_REASONS = frozenset({"not_bought", "no_membership_at_open", "too_few_comparables",
                                "return_unavailable", "malformed_evidence", "resource_limit", "market_data_unavailable"})
_CACHE = OrderedDict()
_CACHE_LOCK = Lock()
_PENDING = WeakKeyDictionary()
_TOP_LEVEL = {"as_of", "verdict", "summary", "facts", "rule", "ideas", "cohorts", "generated_at", "source_backup", "job"}
_COHORT_KEYS = {"from_version", "to_version", "first_run_at", "verdict", "summary", "facts"}
_COUNTS = ("closed_ideas", "total_closed_ideas", "ideas_needed", "excess_count", "percentile_count", "wait_count")
_MEANS = ("mean_excess_after_cost", "mean_pick_percentile", "mean_wait_value", "dollars_above_sp500", "api_spend_usd", "net_usd")
_IDEA_KEYS = {"id", "title", "opened", "closed", "return", "excess_after_cost", "pick_percentile", "wait_value", "invested_usd", "provisional", "pick_comparison", "measurement_window"}


def result_data_dir(data_dir=None, *, db=None) -> Path:
    """Resolve configuration without opening a database or touching the filesystem."""
    if data_dir is not None:
        return Path(data_dir).expanduser()
    if db is not None and isinstance(getattr(db, "_db_path", None), (str, Path)):
        return Path(db._db_path).parent
    return Path(os.environ.get("MRMRKTKT_DATA") or Path.home() / ".mrmrktkt").expanduser()


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _nullable(value):
    return value is None or _number(value)


def _count(value):
    return type(value) is int and 0 <= value <= 2 ** 53


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _day(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _safe_string(value, limit=STRING_LIMIT):
    if not isinstance(value, str) or len(value) > limit:
        return False
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) in {"Cc", "Cf"} for char in value)


def _safe_tree(value, depth=0, field=None):
    if depth > 12:
        return False
    if isinstance(value, str):
        return _safe_string(value, SUMMARY_LIMIT if field == "summary" else TITLE_LIMIT if field == "title" else STRING_LIMIT)
    if value is None or type(value) is bool:
        return True
    if type(value) in (int, float):
        return _number(value)
    if isinstance(value, list):
        return all(_safe_tree(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return all(_safe_string(key) and _safe_tree(item, depth + 1, key) for key, item in value.items())
    return False


def validate_idea(idea):
    """Validate one published idea, including partially unavailable measures."""
    if not isinstance(idea, dict) or set(idea) - {"cohort"} != _IDEA_KEYS or not _safe_tree(idea):
        return False
    if "cohort" in idea and (not _count(idea["cohort"]) or not 1 <= idea["cohort"] <= len(COHORT_START_VERSIONS)):
        return False
    if not _count(idea["id"]) or not isinstance(idea["title"], str) or type(idea["provisional"]) is not bool:
        return False
    if any(value is not None and not (_day(value) or _timestamp(value)) for value in (idea["opened"], idea["closed"])):
        return False
    if any(not _nullable(idea[key]) for key in ("return", "excess_after_cost", "pick_percentile", "invested_usd")):
        return False
    if idea["pick_percentile"] is not None and not 0 <= idea["pick_percentile"] <= 100:
        return False
    if idea["invested_usd"] is not None and idea["invested_usd"] < 0:
        return False
    comparison, window, wait = idea["pick_comparison"], idea["measurement_window"], idea["wait_value"]
    if not isinstance(comparison, dict) or set(comparison) != {"value", "included", "excluded", "membership", "reason"}:
        return False
    if (not _nullable(comparison["value"]) or comparison["value"] != idea["pick_percentile"]
            or not _count(comparison["included"])
            or not _count(comparison["excluded"]) or comparison["membership"] not in ("as_of_open", "unavailable")
            or not (comparison["reason"] is None or isinstance(comparison["reason"], str)
                    and comparison["reason"] in COMPARISON_REASONS)):
        return False
    if idea["pick_percentile"] is not None and (comparison["membership"] != "as_of_open" or comparison["included"] < 100):
        return False
    if not isinstance(window, dict) or set(window) != {"start", "end"}:
        return False
    if any(value is not None and not _day(value) for value in window.values()):
        return False
    if all(window.values()) and window["end"] < window["start"]:
        return False
    return wait is None or (isinstance(wait, dict) and set(wait) == {"buy_at_once_return", "actual_return", "wait_value"}
                            and all(_nullable(value) for value in wait.values()))


def cohort_ranges():
    """Inclusive version bounds in publication order."""
    for index, start in enumerate(COHORT_START_VERSIONS, 1):
        end = COHORT_START_VERSIONS[index] - 1 if index < len(COHORT_START_VERSIONS) else None
        yield start, end


def _valid_score(value):
    if value["verdict"] not in ("too_early", "adds_value", "worse", "no_evidence") or not isinstance(value["summary"], str):
        return False
    facts = value["facts"]
    if not isinstance(facts, dict) or set(facts) != set(_COUNTS + _MEANS):
        return False
    if any(not _count(facts[key]) for key in _COUNTS) or any(not _nullable(facts[key]) for key in _MEANS):
        return False
    return (facts["total_closed_ideas"] >= facts["closed_ideas"]
            and all(facts[key] <= facts["closed_ideas"] for key in ("excess_count", "percentile_count", "wait_count"))
            and (facts["mean_pick_percentile"] is None or 0 <= facts["mean_pick_percentile"] <= 100)
            and (facts["api_spend_usd"] is None or facts["api_spend_usd"] >= 0))


def _valid_cohorts(cohorts):
    if not isinstance(cohorts, list) or len(cohorts) != len(COHORT_START_VERSIONS):
        return False
    for cohort, (start, end) in zip(cohorts, cohort_ranges(), strict=True):
        if (not isinstance(cohort, dict) or set(cohort) != _COHORT_KEYS
                or type(cohort["from_version"]) is not int or cohort["from_version"] != start
                or (end is not None and type(cohort["to_version"]) is not int) or cohort["to_version"] != end
                or (cohort["first_run_at"] is not None and not _timestamp(cohort["first_run_at"]))
                or not _valid_score(cohort)):
            return False
    return True


def validate_result(value) -> bool:
    """Validate the wire schema only; never compute measurements or a verdict."""
    try:
        if (not isinstance(value, dict) or set(value) - {"ideas_truncated"} not in (_TOP_LEVEL, _TOP_LEVEL - {"cohorts"})
                or ("ideas_truncated" in value and type(value["ideas_truncated"]) is not bool)
                or not _safe_tree(value)):
            return False
        if not _timestamp(value["as_of"]) or not _timestamp(value["generated_at"]) or not _valid_score(value):
            return False
        if "cohorts" in value and not _valid_cohorts(value["cohorts"]):
            return False
        rule, source, job = value["rule"], value["source_backup"], value["job"]
        if (not isinstance(rule, dict) or set(rule) != {"min_ideas", "percentile_pass", "percentile_fail", "assumed_cost_bps", "registered"}
                or rule["min_ideas"] != 10 or rule["percentile_pass"] != 55 or rule["percentile_fail"] != 45
                or rule["registered"] != "2026-11-28" or not _number(rule["assumed_cost_bps"]) or rule["assumed_cost_bps"] < 0):
            return False
        if (not isinstance(source, dict) or set(source) != {"file", "date"} or not isinstance(source["file"], str)
                or not source["file"] or Path(source["file"]).name != source["file"]
                or not (source["date"] is None or _day(source["date"]))):
            return False
        if (not isinstance(job, dict) or set(job) != {"duration_seconds", "ideas_measured", "ideas_reused", "errors"}
                or not _number(job["duration_seconds"]) or job["duration_seconds"] < 0
                or not _count(job["ideas_measured"]) or not _count(job["ideas_reused"])
                or not isinstance(job["errors"], list)
                or len(job["errors"]) > len(ERROR_CATEGORIES)
                or any(not isinstance(error, str) or error not in ERROR_CATEGORIES for error in job["errors"])):
            return False
        return (isinstance(value["ideas"], list) and len(value["ideas"]) <= MAX_IDEAS
                and all(validate_idea(idea) and ("cohort" in idea) == ("cohorts" in value)
                        for idea in value["ideas"]))
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return False


def _reject_constant(value):
    raise ValueError("Non-finite JSON constant")


def _read(path):
    try:
        metadata = path.stat()
        stamp = (metadata.st_mtime_ns, metadata.st_size, metadata.st_ino)
        with _CACHE_LOCK:
            if path in _CACHE and _CACHE[path][0] == stamp:
                _CACHE.move_to_end(path)
                return _CACHE[path][1]
        result = None
        if stat.S_ISREG(metadata.st_mode) and metadata.st_size < MAX_BYTES:
            with path.open("rb") as stream:
                raw = stream.read(MAX_BYTES)
            if len(raw) < MAX_BYTES:
                parsed = json.loads(raw, parse_constant=_reject_constant)
                result = parsed if validate_result(parsed) else None
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        result = None
        if "stamp" not in locals():
            return None
    with _CACHE_LOCK:
        _CACHE[path] = (stamp, result)
        _CACHE.move_to_end(path)
        while len(_CACHE) > 16:
            _CACHE.popitem(last=False)
    return result


def compact_result(result):
    """Bound the analyst contribution to reports; ideas belong only to its endpoint."""
    if result is None:
        return None
    return {**{key: result[key] for key in ("as_of", "verdict", "summary", "facts", "rule")},
            "stale": bool(result.get("stale", False))}


async def read_analyst_test(data_dir=None, *, now=None):
    """One stat per poll; one bounded read/parse per changed file, outside the event loop."""
    path = result_data_dir(data_dir) / "analyst_test" / "result.json"
    pending = _PENDING.setdefault(asyncio.get_running_loop(), {})
    task = pending.get(path)
    if task is None or task.done():
        task = asyncio.create_task(asyncio.to_thread(_read, path))
        pending[path] = task

        def finished(done):
            if pending.get(path) is done:
                pending.pop(path, None)

        task.add_done_callback(finished)
    try:
        result = await asyncio.wait_for(asyncio.shield(task), READ_TIMEOUT)
    except TimeoutError:
        return None
    if result is None:
        return None
    result = dict(result)
    now = now or datetime.now(UTC)
    now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    if now - _timestamp(result["generated_at"]) > timedelta(hours=48):
        result["stale"] = True
    return result
