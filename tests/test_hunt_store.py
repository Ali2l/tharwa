"""Task 1's thesis lifecycle and ET daily spend, using real temporary SQLite."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from mrmrktkt.core.config import AppConfig
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.dashboard.app import create_app
from mrmrktkt.hunt.schema import Pick, Scenario, ThesisProposal
from mrmrktkt.hunt.store import ThesisStore
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import ThesisEvent

AT = datetime(2026, 11, 25, 16, tzinfo=UTC)


@pytest.fixture
async def store(tmp_path):
    db = Database(tmp_path / "hunt.db")
    await db.initialize()
    try:
        yield ThesisStore(db)
    finally:
        await db.close()


def proposal(kind="enter_now"):
    scenarios = [Scenario(name="growth", description="Orders grow",
                          picks=[Pick(symbol="AAA", reason="Supplier")])]
    if kind == "wait_for_trigger":
        scenarios.append(Scenario(name="decline", description="Orders shrink",
                                  picks=[Pick(symbol="BBB", reason="Alternative")]))
    return ThesisProposal(kind=kind, title="Demand", story="Full multiline story\nwith details.",
                          scenarios=scenarios, trigger="Earnings release" if kind == "wait_for_trigger" else "",
                          deadline=date(2026, 12, 25), proven_wrong_if="Orders decline",
                          conviction="high", holding_days=20, expected_gain_pct=100, max_loss_pct=5)


async def test_create_get_round_trip_preserves_full_proposal(store):
    p = proposal()
    thesis_id = await store.create(p, run_id=7, at=AT)
    # A fresh instance reads a committed proposal, before any execution exists.
    row = await ThesisStore(store._db).get(thesis_id)
    assert row.proposal == p.model_dump(mode="json")
    assert row.status == "pending_entry" and row.active_scenario == "growth"
    assert row.run_id == 7 and row.created_at == AT
    assert row.opened_at is None and row.closed_at is None and row.renewed_until_day is None
    waiting = await store.create(proposal("wait_for_trigger"), None, AT)
    assert (await store.get(waiting)).status == "waiting"
    assert (await store.get(waiting)).active_scenario is None
    with pytest.raises(KeyError):
        await store.get(999)


async def test_status_transitions_events_and_score_are_durable(store):
    thesis_id = await store.create(proposal("wait_for_trigger"), None, AT)
    with pytest.raises(ValueError, match="transition"):
        await store.set_status(thesis_id, "open", "Cannot bypass waiting", AT)
    with pytest.raises(ValueError, match="field"):
        await store.set_status(thesis_id, "waiting", "Cannot overwrite text", AT, proposal={})
    await store.add_event(thesis_id, "review", {"scenario": "growth", "reason": "Orders grew"}, AT)
    await store.set_status(thesis_id, "pending_entry", "Trigger happened", AT, active_scenario="growth")
    assert [r.id for r in await store.open_and_waiting()] == [thesis_id]
    assert (await store.get(thesis_id)).opened_at is None
    await store.set_status(thesis_id, "open", "Entry filled", AT)
    await store.add_event(thesis_id, "fill", {"symbol": "AAA", "shares": 10, "price": 100}, AT)
    await store.set_status(thesis_id, "open", "Renewed on evidence", AT + timedelta(days=30),
                           renewed_until_day=120)
    await store.set_status(thesis_id, "closing", "Proven wrong", AT + timedelta(days=31))
    assert (await store.open_and_waiting())[0].status == "closing"
    await store.set_status(thesis_id, "closed", "Exit filled", AT + timedelta(days=31))
    await store.record_score(thesis_id, {"return": -0.05, "excess": -0.06}, AT + timedelta(days=31))
    row = await store.get(thesis_id)
    assert row.opened_at == AT and row.closed_at == AT + timedelta(days=31)
    assert row.renewed_until_day == 120 and row.score["return"] == -0.05
    assert row.proposal == proposal("wait_for_trigger").model_dump(mode="json")
    assert await store.open_and_waiting() == []
    async with store._db.session() as session:
        events = list(await session.scalars(select(ThesisEvent).where(
            ThesisEvent.thesis_id == thesis_id,
        ).order_by(ThesisEvent.id)))
    assert [e.kind for e in events] == ["created", "review", "status", "status", "fill",
                                       "status", "renewed", "status", "status", "score"]
    assert events[1].detail["reason"] == "Orders grew"
    assert events[6].detail["until_day"] == 120
    rejected = await store.create(proposal(), None, AT)
    await store.set_status(rejected, "rejected", "Could not be sized", AT)
    assert (await store.get(rejected)).opened_at is None
    assert await store.open_and_waiting() == []


async def test_spend_today_sums_only_et_day_runs_including_billed_failure(store):
    # Fall DST transition gives November 1 a 25-hour ET day, 04:00Z to 05:00Z.
    start = datetime(2026, 11, 1, 4, tzinfo=UTC)
    end = datetime(2026, 11, 2, 5, tzinfo=UTC)
    await store.record_run(start - timedelta(microseconds=1), True, 9, {}, None)
    first = await store.record_run(start, True, 1.25, {"input_tokens": 10}, None)
    second = await store.record_run(end - timedelta(microseconds=1), False, 0.75, {}, "api_error")
    await store.record_run(end, True, 8, {}, None)
    assert second > first
    assert await store.spend_today(date(2026, 11, 1)) == 2.0
    assert await store.spend_today(date(2026, 11, 2)) == 8.0
    assert await store.spend_today(date(2026, 11, 3)) == 0.0


async def test_runs_api_preserves_brief_and_counts_actual_idea_outcomes(store):
    brief = "# Raw research\n**Orders improve.** https://example.test/source"
    briefing = {"headline": "Orders are improving, but risks remain.", "mood": "mixed",
                "moving": [{"symbols": [{"symbol": "AAA", "listed": True}],
                            "direction": "up", "why": "More customers placed orders."}],
                "calendar": [{"date": "2026-12-01", "event": "Factory report",
                              "if_good": "Stronger orders may support shares.",
                              "if_bad": "Slower orders may weigh on shares."}],
                "watching": [{"title": "Factory demand", "symbols": [], "stance": "watch",
                              "note": "Waiting for the report."}],
                "caveats": ["The latest report is not available."]}
    old_id = await store.record_run(AT - timedelta(days=1), True, .01, {"input_tokens": 7}, None,
                                    brief="Old raw notes")
    run_id = await store.record_run(AT, True, .12, {
        "briefing": briefing, "briefing_error": None, "ideas_proposed": 5,
        "ideas_rejected": 1, "reviews": 2, "web_search_requests": 3, "duration_seconds": 1.25,
    }, None, brief=brief)
    opened = await store.create(proposal(), run_id, AT)
    await store.set_status(opened, "open", "Entry filled", AT)
    await store.set_status(opened, "closing", "Target reached", AT + timedelta(hours=1))
    await store.set_status(opened, "closed", "Exit filled", AT + timedelta(hours=1))
    await store.create(proposal("wait_for_trigger"), run_id, AT)
    rejected = await store.create(proposal(), run_id, AT)
    await store.set_status(rejected, "rejected", "Could not be sized", AT)
    await store.record_run_declined(run_id, 1)
    await store.record_run_declined(run_id, 1)  # Saving the outcome again must not double count it.

    config = AppConfig()
    config.v2.enabled = config.v2.hunt.enabled = True
    app = create_app(EventBus(), store._db, config=config)
    app.state.hunt_reporting = SimpleNamespace(enabled=True, store=ThesisStore(store._db))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 0)),
        base_url="http://127.0.0.1",
    ) as client:
        response = await client.get("/api/judge-runs")
    assert response.status_code == 200
    current, old = response.json()
    assert current["id"] == run_id and current["briefing"] == briefing and current["brief"] == brief
    assert {name: current[name] for name in (
        "ideas_proposed", "ideas_opened", "ideas_rejected", "reviews", "web_searches",
        "cost_usd", "duration_seconds", "error_class", "briefing_error",
    )} == {"ideas_proposed": 5, "ideas_opened": 1, "ideas_rejected": 3, "reviews": 2,
           "web_searches": 3, "cost_usd": .12, "duration_seconds": 1.25,
           "error_class": None, "briefing_error": None}
    assert old["id"] == old_id and old["brief"] == "Old raw notes"
    assert all(old[name] is None for name in (
        "briefing", "briefing_error", "ideas_proposed", "ideas_opened", "ideas_rejected",
        "reviews", "web_searches", "duration_seconds", "error_class",
    ))
    assert [row["id"] for row in await store.runs(start=AT, end=AT + timedelta(seconds=1))] == [run_id]


def test_gain_state_reads_empty_and_old_store_without_expected_target():
    from mrmrktkt.hunt.store import thesis_gain_state

    assert thesis_gain_state({}, []) == {"expected_gain_pct": None, "target_reached": False,
                                          "target_reached_symbols": [], "position_gains": []}
    events = [{"id": 1, "at": AT.isoformat(), "kind": "fill", "detail": {
        "symbol": "AAA", "side": "buy", "shares": 2, "average_price": 100}}]
    state = thesis_gain_state({}, events, {"AAA": 150})
    assert state["expected_gain_pct"] is None and not state["target_reached"]
    assert state["position_gains"][0]["highest_gain_pct"] == 50
