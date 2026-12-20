"""Small result files are optional, bounded and cached off the event loop."""
from __future__ import annotations

import asyncio
import copy
import json
import os
from datetime import UTC, datetime, timedelta
from threading import Event

from mrmrktkt.hunt import analyst_test_result as reader

NOW = datetime(2026, 11, 28, 6, tzinfo=UTC)


def result_payload(now=NOW):
    return {
        "as_of": now.isoformat(), "generated_at": now.isoformat(),
        "verdict": "too_early", "summary": "The offline analyst test has measured one finished idea.",
        "facts": {"closed_ideas": 1, "total_closed_ideas": 1, "ideas_needed": 9,
                  "excess_count": 1, "percentile_count": 1, "wait_count": 0,
                  "mean_excess_after_cost": -.20105, "mean_pick_percentile": 60,
                  "mean_wait_value": None, "dollars_above_sp500": -201.05,
                  "api_spend_usd": 2, "net_usd": -203.05},
        "rule": {"min_ideas": 10, "percentile_pass": 55, "percentile_fail": 45,
                 "assumed_cost_bps": 5, "registered": "2026-11-28"},
        "ideas": [{"id": 1, "title": "Saved idea", "opened": "2026-11-24T16:00:00+00:00",
                   "closed": "2026-11-25T16:00:00+00:00", "return": .1,
                   "excess_after_cost": -.20105, "pick_percentile": 60, "wait_value": None,
                   "invested_usd": 1000, "provisional": False,
                   "pick_comparison": {"value": 60, "included": 100, "excluded": 0,
                                       "membership": "as_of_open", "reason": None},
                   "measurement_window": {"start": "2026-11-24", "end": "2026-11-25"}}],
        "source_backup": {"file": "mrmrktkt-20261128.db", "date": "2026-11-28"},
        "job": {"duration_seconds": .2, "ideas_measured": 1, "ideas_reused": 0, "errors": []},
    }


def save_result(root, payload):
    path = root / "analyst_test" / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))
    return path


async def test_reader_rejects_missing_oversized_malformed_and_invalid_values(tmp_path):
    assert await reader.read_analyst_test(tmp_path, now=NOW) is None
    path = save_result(tmp_path, result_payload())
    path.write_bytes(b" " * reader.MAX_BYTES)
    assert await reader.read_analyst_test(tmp_path, now=NOW) is None
    for raw in (b"{", b"[]", b'{"verdict": "adds_value"}'):
        path.write_bytes(raw)
        assert await reader.read_analyst_test(tmp_path, now=NOW) is None
    good = result_payload()
    for field, value in (("pick_percentile", 101), ("excess_after_cost", float("nan")),
                         ("invested_usd", -1), ("wait_value", {"wait_value": 0}),
                         ("measurement_window", {"start": "bad", "end": None})):
        payload = copy.deepcopy(good)
        payload["ideas"][0][field] = value
        save_result(tmp_path, payload)
        assert await reader.read_analyst_test(tmp_path, now=NOW) is None
    assert reader.validate_result(good)


async def test_reader_caches_parse_by_mtime_including_invalid_files_and_marks_stale(tmp_path, monkeypatch):
    path = save_result(tmp_path, result_payload())
    loads, parses = reader.json.loads, []

    def counted(*args, **kwargs):
        parses.append(1)
        return loads(*args, **kwargs)

    monkeypatch.setattr(reader.json, "loads", counted)
    for _ in range(12):
        assert await reader.read_analyst_test(tmp_path, now=NOW) == result_payload()
    assert len(parses) == 1
    assert "stale" not in await reader.read_analyst_test(tmp_path, now=NOW + timedelta(hours=48))
    assert (await reader.read_analyst_test(tmp_path, now=NOW + timedelta(hours=48, seconds=1)))["stale"]
    assert "stale" not in await reader.read_analyst_test(tmp_path, now=NOW)
    path.write_text("broken")
    changed = path.stat().st_mtime_ns + 1_000_000
    os.utime(path, ns=(changed, changed))
    for _ in range(8):
        assert await reader.read_analyst_test(tmp_path, now=NOW) is None
    assert len(parses) == 2
    save_result(tmp_path, result_payload())
    assert await reader.read_analyst_test(tmp_path, now=NOW) == result_payload()
    assert len(parses) == 3


async def test_timed_out_reads_share_one_worker_until_it_finishes(tmp_path, monkeypatch):
    release, entered, calls = Event(), Event(), []

    def slow(path):
        calls.append(path)
        entered.set()
        release.wait(2)

    monkeypatch.setattr(reader, "_read", slow)
    monkeypatch.setattr(reader, "READ_TIMEOUT", .01)
    try:
        assert await reader.read_analyst_test(tmp_path, now=NOW) is None
        assert entered.is_set()
        assert await asyncio.gather(*(reader.read_analyst_test(tmp_path, now=NOW) for _ in range(20))) == [None] * 20
        assert len(calls) == 1
    finally:
        release.set()
        pending = reader._PENDING[asyncio.get_running_loop()]
        await asyncio.gather(*pending.values())
