"""The mirror forwards live requests and reads only published local copies."""
from __future__ import annotations

import json
import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from mrmrktkt.dashboard.mirror import COPY_UNAVAILABLE, create_mirror_app
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.storage.database import Database
from scripts.mirror_sync import publish_snapshot


async def _database(path: Path, budget: float = 100):
    db = Database(path)
    try:
        await db.initialize()
        await SleeveLedger(db).initialise({"hold": budget, "hunt": 20})
    finally:
        await db.close()


async def _snapshot(data: Path, number=1, budget=100):
    data.mkdir(parents=True, exist_ok=True)
    (data / "config.yaml").write_text("v2:\n  enabled: true\n  crypto_swing:\n    enabled: false\n")
    path = data / "snapshots" / f"mrmrktkt-20261126T12000{number}Z.db"
    await _database(path, budget)
    current = {"db": path.name, "taken_at": f"2026-11-26T12:00:0{number}+00:00"}
    pending = data / "current.pending"
    pending.write_text(json.dumps(current))
    pending.replace(data / "current.json")
    return current


@asynccontextmanager
async def _client(app):
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:9000",
    ) as client:
        yield client


def _upstream():
    app = FastAPI()
    app.state.healthy = True
    app.state.disconnected = False

    @app.get("/api/v2/system")
    async def system():
        if app.state.disconnected:
            raise httpx.ReadError("Upstream disconnected while reading the response")
        return JSONResponse({"ready": True}, status_code=200 if app.state.healthy else 503)

    @app.get("/api/echo")
    async def get(request: Request):
        return Response(request.scope["query_string"], status_code=206,
                        headers={"Content-Type": "application/x-mirror-test"})

    @app.post("/api/echo")
    async def post(request: Request):
        return Response(await request.body(), status_code=202,
                        headers={"Content-Type": "application/json; profile=mirror",
                                 "X-Echo-Token": request.headers.get("x-control-token", ""),
                                 "X-Echo-Origin": request.headers.get("origin", "")})

    return app


async def test_live_requests_forward_unchanged(tmp_path):
    upstream = _upstream()
    app = create_mirror_app(tmp_path, "http://127.0.0.1:9001",
                            upstream_transport=httpx.ASGITransport(app=upstream))
    async with _client(app) as client:
        response = await client.get("/api/echo?symbol=BRK%2FB&count=2")
        assert response.status_code == 206
        assert response.content == b"symbol=BRK%2FB&count=2"
        assert response.headers["content-type"] == "application/x-mirror-test"
        assert response.headers["x-mrmrktkt-source"] == "live"
        body = b'{"note":"keep spacing", "value":2}'
        response = await client.post("/api/echo?x=1", content=body, headers={
            "content-type": "application/json", "x-control-token": "test-only",
            "origin": "http://127.0.0.1:9000",
        })
        assert response.status_code == 202 and response.content == body
        assert response.headers["content-type"] == "application/json; profile=mirror"
        assert response.headers["x-mrmrktkt-source"] == "live"
        assert response.headers["x-echo-token"] == "test-only"
        assert response.headers["x-echo-origin"] == "http://127.0.0.1:9000"
        assert (await client.get("/api/events")).status_code == 404
        assert (await client.get("/ws")).status_code == 404
        mirror = app.state.mirror
        upstream.state.healthy = False
        await mirror.check_upstream()
        assert mirror.source == "live"
        await mirror.check_upstream()
        assert mirror.source == "copy"
        upstream.state.healthy = True
        await mirror.check_upstream()
        assert mirror.source == "live" and mirror.upstream_last_ok


async def test_unreachable_upstream_uses_copy_and_refuses_writes(tmp_path):
    upstream = _upstream()
    upstream.state.healthy = False
    app = create_mirror_app(tmp_path, "http://127.0.0.1:9001",
                            upstream_transport=httpx.ASGITransport(app=upstream))
    async with _client(app) as client:
        response = await client.get("/api/v2/system")
        assert response.status_code == 503 and response.json() == {"detail": "No saved copy yet."}
        current = await _snapshot(tmp_path)
        response = await client.get("/api/v2/system")
        assert response.status_code == 200 and response.json()["saved_copy"] is True
        assert response.headers["x-mrmrktkt-source"] == "copy"
        assert response.headers["x-mrmrktkt-copy-at"] == current["taken_at"]
        assert (await client.get("/api/v2/overview")).status_code == 200
        response = await client.post("/api/v2/pause", json={}, headers={
            "x-control-token": "stale", "origin": "https://unavailable.example",
        })
        assert response.status_code == 503
        assert response.json() == {"detail": COPY_UNAVAILABLE}
        assert (await client.get("/api/mirror/status")).json() == {
            "source": "copy", "copy_at": current["taken_at"],
            "upstream_last_ok": None, "upstream": True,
        }
        broker = app.state.mirror.snapshot.client._transport.app.state.broker
        with pytest.raises(RuntimeError, match="cannot place"):
            await broker.place_order(None)
        with pytest.raises(RuntimeError, match="cannot cancel"):
            await broker.cancel_order("saved")


async def test_copy_serves_saved_hunting_data_without_an_analyst_or_writes(tmp_path, monkeypatch):
    from mrmrktkt.hunt.schema import ThesisProposal
    from mrmrktkt.hunt.store import ThesisStore
    from mrmrktkt.storage.models import EventRecord, Sleeve

    construction_attempts = []

    def live_analyst(*args, **kwargs):
        construction_attempts.append(True)
        raise AssertionError("A saved copy must not construct an analyst or an AI client")

    monkeypatch.setattr("mrmrktkt.hunt.judge.Judge", live_analyst)
    monkeypatch.setattr("anthropic.AsyncAnthropic", live_analyst)
    for key in ("MRMRKTKT_ALPACA_API_KEY", "MRMRKTKT_ALPACA_API_SECRET"):
        monkeypatch.delenv(key, raising=False)

    current = await _snapshot(tmp_path)
    with (tmp_path / "config.yaml").open("a") as config:
        config.write("  hunt:\n    enabled: true\n")
    path = tmp_path / "snapshots" / current["db"]
    db = Database(path)
    opened = datetime(2026, 11, 23, 15, tzinfo=UTC)
    report = {"week_end": "2026-11-20", "missed_opportunities": [{"symbol": "BBB", "ret_5d": .1}]}
    try:
        await db.initialize()
        store = ThesisStore(db)
        briefing = {"headline": "Orders are steady.", "mood": "calm", "moving": [],
                    "calendar": [], "watching": [], "caveats": []}
        run_id = await store.record_run(opened, True, .02, {
            "input_tokens": 10, "briefing": briefing, "ideas_proposed": 1,
            "ideas_rejected": 0, "reviews": 0, "web_search_requests": 1, "duration_seconds": 2.5,
        }, None, brief="A saved analyst brief")
        proposal = ThesisProposal(
            kind="enter_now", title="A saved Hunting idea", story="Stored before the copy was made",
            scenarios=[{"name": "base", "description": "The catalyst works",
                        "picks": [{"symbol": "AAA", "reason": "The stored catalyst"}]}],
            trigger="Already observed", deadline="2026-12-15", proven_wrong_if="The catalyst fails",
            conviction="medium", holding_days=10, expected_gain_pct=12, max_loss_pct=5,
        )
        thesis_id = await store.create(proposal, run_id, opened)
        await store.set_status(thesis_id, "open", "Entry filled", opened)
        await store.add_event(thesis_id, "fill", {
            "symbol": "AAA", "side": "buy", "shares": 2, "average_price": 100, "fees": 0,
        }, opened)
        await store.save_weekly_report(report, opened)
        async with db.session() as session:
            account = await session.get(Sleeve, "hunt")
            account.budget = account.cash = account.peak_value = 1000
            session.add(EventRecord(source="v2-monitor", event_type="daily_prices",
                                    headline="hunt:2026-11-26", content_snippet='{"AAA": 105}'))
            await session.commit()
        await SleeveLedger(db).record_fill("hunt", "AAA", "buy", 2, 100, 0, "saved-hunt", opened)
        expected_runs = await store.runs()
    finally:
        await db.close()

    app = create_mirror_app(tmp_path)
    async with _client(app) as client:
        with sqlite3.connect(path) as saved:
            before = tuple(saved.iterdump())
        endpoints = ("/api/theses", f"/api/theses/{thesis_id}", "/api/v2/hunt",
                     "/api/missed-opportunities", "/api/judge-runs")
        payloads = {}
        for endpoint in endpoints:
            response = await client.get(endpoint)
            assert response.status_code == 200
            assert response.headers["x-mrmrktkt-source"] == "copy"
            assert response.headers["x-mrmrktkt-copy-at"] == current["taken_at"]
            payloads[endpoint] = response.json()
        assert len(payloads["/api/theses"]) == 1
        holdings = payloads["/api/v2/hunt"]
        assert holdings["as_of"] == current["taken_at"]
        assert holdings["value"] == 1010 and holdings["cash"] == 800
        assert holdings["invested_value"] == 210 and holdings["cost_basis"] == 200
        assert len(holdings["positions"]) == 1
        assert holdings["positions"][0]["idea_id"] == thesis_id
        assert holdings["positions"][0]["quantity"] == 2
        assert holdings["positions"][0]["last_price"] == 105
        assert holdings["positions"][0]["price_date"] == "2026-11-26"
        for idea in (payloads["/api/theses"][0], payloads[f"/api/theses/{thesis_id}"]):
            assert idea["id"] == thesis_id and idea["proposal"] == proposal.model_dump(mode="json")
            assert idea["status"] == "open" and idea["marked_return_pct"] == pytest.approx(5)
        assert any(event["kind"] == "fill" for event in payloads[f"/api/theses/{thesis_id}"]["events"])
        assert payloads["/api/missed-opportunities"] == report
        assert len(payloads["/api/judge-runs"]) == 1
        assert payloads["/api/judge-runs"][0]["id"] == run_id
        assert payloads["/api/judge-runs"][0]["brief"] == "A saved analyst brief"
        assert payloads["/api/judge-runs"] == expected_runs
        assert payloads["/api/judge-runs"][0]["briefing"] == briefing
        assert payloads["/api/judge-runs"][0]["ideas_opened"] == 1
        reporting = app.state.mirror.snapshot.client._transport.app.state.hunt_reporting
        with pytest.raises(RuntimeError, match="cannot generate Hunting reports"):
            await reporting.stock_list_fn()
        with sqlite3.connect(path) as saved:
            assert tuple(saved.iterdump()) == before
    assert construction_attempts == []


async def test_copy_serves_stock_costs_from_saved_intents_without_prices_or_writes(tmp_path, monkeypatch):
    from mrmrktkt.dashboard.v2_views import costs
    from mrmrktkt.storage.models import EventRecord

    async def no_prices(*args, **kwargs):
        raise AssertionError("Costs must read saved references without requesting market data")

    monkeypatch.setattr("mrmrktkt.dashboard.v2_data.valuation_prices", no_prices)
    monkeypatch.setattr("mrmrktkt.data.alpaca_bars.AlpacaDailyBars.last_prices", no_prices)
    monkeypatch.setattr("mrmrktkt.data.alpaca_bars.AlpacaDailyBars.latest_quotes", no_prices)
    for key in ("MRMRKTKT_ALPACA_API_KEY", "MRMRKTKT_ALPACA_API_SECRET"):
        monkeypatch.delenv(key, raising=False)
    current = await _snapshot(tmp_path)
    path = tmp_path / "snapshots" / current["db"]
    at = datetime(2026, 11, 25, 15, tzinfo=UTC)
    payload = {"symbol": "AAA", "side": "buy", "quantity": 10,
               "filled_quantity": 2, "filled_price": 100.5, "status": "OrderStatus.CANCELLED",
               "ref": {"bid": 99.5, "ask": 100.5, "mid": 100, "usable": True,
                       "quote_at": at.isoformat()}}
    db = Database(path)
    try:
        await db.initialize()
        async with db.session() as session:
            session.add(EventRecord(source="v2-hold", event_type="order_intent", headline="saved-order",
                                    content_snippet=json.dumps(payload), created_at=at, acted_on=True))
            await session.commit()
    finally:
        await db.close()
    expected = costs([{"source": "v2-hold", "event_type": "order_intent",
                       "content_snippet": payload, "created_at": at}], as_of=current["taken_at"])
    app = create_mirror_app(tmp_path)
    async with _client(app) as client:
        with sqlite3.connect(path) as saved:
            before = tuple(saved.iterdump())
        response = await client.get("/api/v2/costs")
        assert response.status_code == 200 and response.json() == expected
        assert response.headers["x-mrmrktkt-source"] == "copy"
        assert response.headers["x-mrmrktkt-copy-at"] == current["taken_at"]
        assert response.json()["as_of"] == current["taken_at"]
        assert response.json()["summary"]["overall"]["expected_real_cost_usd"] == pytest.approx(1.005)
        assert response.json()["orders"][0]["quantity"] == 2
        with sqlite3.connect(path) as saved:
            assert tuple(saved.iterdump()) == before


async def test_live_estimate_forwards_upstream_and_saved_copy_never_fetches_prices(tmp_path, monkeypatch):
    from mrmrktkt.storage.models import EventRecord, SleeveDaily

    for key in ("MRMRKTKT_ALPACA_API_KEY", "MRMRKTKT_ALPACA_API_SECRET"):
        monkeypatch.delenv(key, raising=False)
    current = await _snapshot(tmp_path)
    path = tmp_path / "snapshots" / current["db"]
    db = Database(path)
    try:
        await db.initialize()
        ledger = SleeveLedger(db)
        for symbol in ("AAA", "BBB"):
            await ledger.record_fill("hold", symbol, "buy", 1, 20, 0,
                                     f"saved-{symbol}", datetime(2026, 11, 25, 15, tzinfo=UTC))
        async with db.session() as session:
            session.add(SleeveDaily(sleeve="hold", date="2026-11-25", value=115,
                                    cash=60, benchmark_index=100))
            # An incomplete close snapshot must not make a saved copy fetch BBB.
            session.add(EventRecord(source="v2-monitor", event_type="daily_prices",
                                    headline="hold:2026-11-25", content_snippet='{"AAA": 25}'))
            await session.commit()
    finally:
        await db.close()

    calls = []
    upstream = _upstream()
    live = {"as_of": "2026-11-26T15:00:00+00:00", "market": "open",
            "total": {"official_value": 135, "live_value": 140,
                      "change_usd": 5, "change_pct": 5 / 135 * 100},
            "note": "live estimate"}

    @upstream.middleware("http")
    async def count_requests(request, call_next):
        calls.append(request.url.path)
        return await call_next(request)

    @upstream.get("/api/v2/live")
    async def live_response():
        return live

    app = create_mirror_app(tmp_path, "http://127.0.0.1:9001",
                            upstream_transport=httpx.ASGITransport(app=upstream))
    async with _client(app) as client:
        forwarded = await client.get("/api/v2/live")
        assert forwarded.json() == live
        assert forwarded.headers["x-mrmrktkt-source"] == "live"
        upstream.state.healthy = False
        await app.state.mirror.check_upstream()
        await app.state.mirror.check_upstream()
        overview = (await client.get("/api/v2/overview")).json()
        expected = {row["name"]: row["value"] for row in overview["sleeves"]}
        assert expected == {"hold": 115, "hunt": 20}

        class NoPrices:
            async def last_prices(self, *args, **kwargs):
                calls.append("forbidden-price-request")
                raise AssertionError("Saved live estimates must not fetch market data")

            valuation_prices = last_prices

        snapshot_app = app.state.mirror.snapshot.client._transport.app
        snapshot_app.state.sleeve_monitor.bars = NoPrices()
        snapshot_app.state.sleeve_monitor.crypto_market = NoPrices()
        calls_before = list(calls)
        with sqlite3.connect(path) as saved:
            before = tuple(saved.iterdump())
        response = await client.get("/api/v2/live")
        assert response.status_code == 200
        payload = response.json()
        assert response.headers["x-mrmrktkt-source"] == "copy"
        assert payload["market"] == "closed" and payload["note"] == "saved copy"
        assert payload["total"]["official_value"] == overview["total"]["value"] == 135
        assert payload["total"]["live_value"] is None
        assert payload["total"]["change_usd"] is None
        for strategy, value in expected.items():
            assert payload["strategies"][strategy]["official_value"] == value
        assert payload["strategies"]["hold"]["live_value"] is None
        assert payload["strategies"]["hunt"]["live_value"] == 20
        today = payload["today"]
        assert today["strategies"]["hold"]["change_usd"] is None
        assert today["strategies"]["hunt"]["change_usd"] is None  # Disabled in the saved config.
        assert today["total"]["start_value"] is None
        assert today["total"]["change_usd"] is None
        assert today["total"]["change_pct"] is None
        for value in (today["total"], *today["strategies"].values()):
            assert value["live_priced"] == 0 and value["estimate"] is False
        assert calls == calls_before
        with sqlite3.connect(path) as saved:
            assert tuple(saved.iterdump()) == before


async def test_connection_lost_mid_request_falls_back_immediately(tmp_path):
    current = await _snapshot(tmp_path)
    upstream = _upstream()
    app = create_mirror_app(tmp_path, "http://127.0.0.1:9001",
                            upstream_transport=httpx.ASGITransport(app=upstream))
    async with _client(app) as client:
        assert (await client.get("/api/mirror/status")).json()["source"] == "live"
        upstream.state.disconnected = True
        response = await client.get("/api/v2/system")
        assert response.status_code == 200 and response.json()["saved_copy"] is True
        assert response.headers["x-mrmrktkt-source"] == "copy"
        assert response.headers["x-mrmrktkt-copy-at"] == current["taken_at"]
        assert (await client.get("/api/mirror/status")).json()["source"] == "copy"
        assert app.state.mirror.failures == 1


async def test_current_change_loads_new_snapshot_and_prunes_to_two(tmp_path):
    await _snapshot(tmp_path, 1, 100)
    app = create_mirror_app(tmp_path)
    async with _client(app) as client:
        response = await client.get("/api/v2/overview")
        assert response.json()["sleeves"][0]["cash"] == 100
        await _snapshot(tmp_path, 2, 200)
        assert (await client.get("/api/v2/overview")).json()["sleeves"][0]["cash"] == 200
        current = await _snapshot(tmp_path, 3, 300)
        response = await client.get("/api/v2/overview")
        assert response.status_code == 200 and response.json()["sleeves"][0]["cash"] == 300
        assert response.headers["x-mrmrktkt-copy-at"] == current["taken_at"]
        files = sorted(path.name for path in (tmp_path / "snapshots").glob("*.db"))
        assert files == ["mrmrktkt-20261126T120002Z.db", "mrmrktkt-20261126T120003Z.db"]
        assert app.state.mirror.snapshot.path.name == current["db"]
        (tmp_path / "current.json").write_text('{"db":"../real.db","taken_at":"bad"}')
        assert (await client.get("/api/v2/system")).headers["x-mrmrktkt-copy-at"] == current["taken_at"]


async def test_publish_rejects_corrupt_download_without_changing_current(tmp_path):
    data = tmp_path / "mirror"
    downloaded = tmp_path / "download.db"
    await _database(downloaded)
    current = publish_snapshot(downloaded, data)
    assert json.loads((data / "current.json").read_text()) == current
    with sqlite3.connect(data / "snapshots" / current["db"]) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a database")
    before = (data / "current.json").read_bytes()
    with pytest.raises(sqlite3.DatabaseError):
        publish_snapshot(corrupt, data)
    assert (data / "current.json").read_bytes() == before
    assert len(list((data / "snapshots").glob("*.db"))) == 1
