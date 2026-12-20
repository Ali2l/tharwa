"""All live reporting consumes only the optional offline result file."""
from __future__ import annotations

import copy
import json
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from mrmrktkt.core.config import HuntSleeveConfig, V2Config
from mrmrktkt.dashboard import messages
from mrmrktkt.dashboard.mirror import create_mirror_app
from mrmrktkt.dashboard.readiness import _hunting_evidence
from mrmrktkt.dashboard.routes import _analyst_test_reports, api_router
from mrmrktkt.dashboard.weekly_snapshot import _hunting_report
from mrmrktkt.hunt import analyst_test_result as reader
from mrmrktkt.hunt.scoring import HuntReporting
from mrmrktkt.hunt.store import ThesisStore
from mrmrktkt.storage.database import Database
from tests.test_analyst_test_result import NOW, result_payload, save_result


async def test_endpoint_reads_file_without_database_or_reporting_and_mirror_needs_live_upstream(tmp_path, monkeypatch):
    class Forbidden:
        def __getattr__(self, name):
            raise AssertionError("The analyst endpoint must not consult trading or database objects")

    upstream = FastAPI()
    upstream.include_router(api_router)
    upstream.state.data_dir = tmp_path
    upstream.state.hunt_reporting = upstream.state.db = Forbidden()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream), base_url="http://127.0.0.1") as client:
        response = await client.get("/api/v2/analyst-test")
        assert response.status_code == 503 and response.json() == {"detail": "not available yet"}
        fresh = result_payload(datetime.now(UTC))
        save_result(tmp_path, fresh)
        response = await client.get("/api/v2/analyst-test")
        assert response.status_code == 200 and response.json() == fresh
        save_result(tmp_path, result_payload(datetime.now(UTC) - timedelta(days=3)))
        assert (await client.get("/api/v2/analyst-test")).json()["stale"] is True

    mirror = create_mirror_app(tmp_path, "http://127.0.0.1:9001", upstream_transport=httpx.ASGITransport(app=upstream))
    manager = mirror.state.mirror

    async def forbidden_snapshot():
        raise AssertionError("The analyst endpoint must not open a mirror database")

    monkeypatch.setattr(manager, "refresh_snapshot", forbidden_snapshot)
    try:
        manager.source = "live"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mirror), base_url="http://127.0.0.1") as client:
            response = await client.get("/api/v2/analyst-test")
            assert response.status_code == 200 and response.headers["x-mrmrktkt-source"] == "live"
            manager.source = "copy"
            response = await client.get("/api/v2/analyst-test")
            assert response.status_code == 503 and response.json() == {"detail": "not available yet"}
    finally:
        await manager.close()


@pytest.mark.parametrize("available", [False, True])
async def test_weekly_and_readiness_use_same_optional_result_and_ignore_embedded_test(tmp_path, available):
    db = Database(tmp_path / "mrmrktkt.db")
    await db.initialize()
    store = ThesisStore(db)
    old = {"summary": "OLD EMBEDDED TEST MUST NOT APPEAR", "facts": {"total_closed_ideas": 99}}
    report = {"week_end": "2026-11-27", "track_record": {
        "count": 4, "hit_rate": .5, "mean_excess": .02, "analyst_test": old},
        "opened": [], "closed": [], "judge_spend_usd": 2, "judge_runs": 1}
    payload = result_payload()
    if available:
        save_result(tmp_path, payload)
    try:
        await store.save_weekly_report(report, NOW)
        facts = await _hunting_report(db, date(2026, 11, 27), now=NOW)
        combined = messages.hunt_weekly_report(replace(facts, enabled=True)).html
        cfg = V2Config(enabled=True, hunt=HuntSleeveConfig(enabled=True))
        reporting = HuntReporting(store, None, None, None, cfg)
        standalone = (await reporting.weekly_notification(NOW)).html
        enriched = (await _analyst_test_reports(tmp_path, [report]))[0]["track_record"]
        item = {"key": "evidence_hunting", "state": "attention", "source": "manual", "detail": "Owner's note", "progress": None}
        original = dict(item)
        await _hunting_evidence(item, SimpleNamespace(data_dir=tmp_path), NOW)
        for text in (combined, standalone):
            assert "OLD EMBEDDED" not in text
            assert (payload["summary"] in text) is available
            assert ("2 of 4 closed ideas beat" in text) is (not available)
        if available:
            assert enriched["analyst_test"]["summary"] == payload["summary"]
            assert item["source"] == "computed" and item["state"] == "not_yet"
        else:
            assert "analyst_test" not in enriched and item == original
        assert (await store.weekly_report(date(2026, 11, 27)))["track_record"]["analyst_test"] == old
    finally:
        await db.close()


@pytest.fixture
async def unavailable_consumers(tmp_path):
    """Exercise the endpoint and both weekly/readiness consumers against one file."""
    db = Database(tmp_path / "mrmrktkt.db")
    await db.initialize()
    store = ThesisStore(db)
    report = {"week_end": "2026-11-27", "track_record": {"count": 4, "hit_rate": .5},
              "opened": [], "closed": [], "judge_spend_usd": 2, "judge_runs": 1}
    await store.save_weekly_report(report, NOW)
    cfg = V2Config(enabled=True, hunt=HuntSleeveConfig(enabled=True))
    reporting = HuntReporting(store, None, None, None, cfg)
    app = FastAPI()
    app.include_router(api_router)
    app.state.data_dir = tmp_path
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            async def check(payload):
                save_result(tmp_path, payload)
                began = time.perf_counter()
                response = await client.get("/api/v2/analyst-test")
                assert response.status_code == 503 and response.json() == {"detail": "not available yet"}
                assert time.perf_counter() - began < .5
                began = time.perf_counter()
                facts = await _hunting_report(db, date(2026, 11, 27), now=NOW)
                assert facts.analyst_test_summary is None
                assert "2 of 4 closed ideas beat" in messages.hunt_weekly_report(replace(facts, enabled=True)).html
                assert "2 of 4 closed ideas beat" in (await reporting.weekly_notification(NOW)).html
                assert "analyst_test" not in (await _analyst_test_reports(tmp_path, [report]))[0]["track_record"]
                assert time.perf_counter() - began < .5
                item = {"key": "evidence_hunting", "state": "attention", "source": "manual",
                        "detail": "not available", "progress": None}
                original = dict(item)
                began = time.perf_counter()
                await _hunting_evidence(item, SimpleNamespace(data_dir=tmp_path), NOW)
                assert item == original and time.perf_counter() - began < .5

            yield check
    finally:
        await db.close()


async def test_oversized_strings_are_unavailable_and_weekly_summary_formatting_is_linear(unavailable_consumers):
    good = result_payload()
    good["summary"], good["ideas"][0]["title"], good["source_backup"]["file"] = "a" * 400, "b" * 200, "c" * 100
    assert reader.validate_result(good)
    for path, value in ((('summary',), "s" * 401), (('summary',), "/" + "a" * 19_998 + "/"),
                        (('summary',), "s" * 2_000_000), (('ideas', 0, 'title'), "t" * 201),
                        (('source_backup', 'file'), "f" * 101),
                        (('ideas', 0, 'pick_comparison', 'reason'), "unknown_reason"),
                        (('job', 'errors'), ["unknown_category"])):
        payload = copy.deepcopy(good)
        target = payload
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        await unavailable_consumers(payload)
    began = time.perf_counter()
    message = messages.hunt_weekly_report(messages.HuntWeeklyReportFacts(
        week_end=date(2026, 11, 27), enabled=True, closed_total=1,
        analyst_test_summary="/" + "a" * 20_000 + "/"))
    assert time.perf_counter() - began < .25 and len(message.html) < 200


async def test_reports_keep_only_compact_result_and_reject_more_than_500_ideas(tmp_path):
    payload = result_payload(datetime.now(UTC))
    payload["summary"] = "😀" * 400
    payload["ideas"][0]["title"] = "😀" * 200
    payload["ideas"] = [{**payload["ideas"][0], "id": index} for index in range(500)]
    payload["ideas_truncated"] = True
    path = save_result(tmp_path, payload)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    reports = [{"week_end": "2026-11-27", "track_record": {"count": 4, "analyst_test": payload}} for _ in range(12)]
    enriched = await _analyst_test_reports(tmp_path, reports)
    compact = reader.compact_result(payload)
    assert set(compact) == {"as_of", "verdict", "summary", "facts", "rule", "stale"}
    assert compact["stale"] is False
    assert all(report["track_record"]["analyst_test"] == compact for report in enriched)
    cfg = V2Config(enabled=True, hunt=HuntSleeveConfig(enabled=True))
    reporting = HuntReporting(None, None, None, None, cfg, data_dir=tmp_path)
    assert await reporting.analyst_test() == compact
    assert len(json.dumps(enriched, ensure_ascii=False).encode("utf-8")) < 54_180
    app = FastAPI()
    app.include_router(api_router)
    app.state.data_dir = tmp_path
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        response = await client.get("/api/v2/analyst-test")
        assert response.status_code == 200 and len(response.json()["ideas"]) == 500
        assert len(response.content) < 2_000_000
        payload["ideas"].append(copy.deepcopy(payload["ideas"][0]))
        save_result(tmp_path, payload)
        response = await client.get("/api/v2/analyst-test")
        assert response.status_code == 503 and response.json() == {"detail": "not available yet"}
    assert reader.compact_result({**result_payload(), "stale": True})["stale"] is True


async def test_surrogates_and_control_strings_are_unavailable_without_serialization_errors(unavailable_consumers):
    for path in (("summary",), ("ideas", 0, "title"), ("source_backup", "file")):
        for damaged in ("bad\ud800text", "bad\ntext", "bad\x7ftext", "bad\u0085text", "bad\u202etext"):
            payload = result_payload()
            target = payload
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = damaged
            await unavailable_consumers(payload)
