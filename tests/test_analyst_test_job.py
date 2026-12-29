"""Offline integration coverage for the separate backup-only measurement command."""
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from mrmrktkt.hunt import analyst_test_job as job
from mrmrktkt.hunt.analyst_test_result import validate_result
from mrmrktkt.ops import main

NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)
OPEN = "2026-11-23T15:00:00+00:00"
CLOSE = "2026-11-25T20:00:00+00:00"
MEMBERS = [f"S{index}" for index in range(100)]


def fixture_backup(tmp_path, *, malformed=True, count=1):
    backup = tmp_path / "backups" / "mrmrktkt-20261128.db"
    backup.parent.mkdir()
    with sqlite3.connect(backup) as db:
        db.executescript("""
        CREATE TABLE theses(id INTEGER PRIMARY KEY, proposal TEXT, status TEXT,
          opened_at TEXT, closed_at TEXT, created_at TEXT, score TEXT, run_id INTEGER);
        CREATE TABLE thesis_events(id INTEGER PRIMARY KEY, thesis_id INTEGER, kind TEXT, detail TEXT, at TEXT);
        CREATE TABLE events(id INTEGER PRIMARY KEY, source TEXT, event_type TEXT, headline TEXT, content_snippet TEXT);
        CREATE TABLE judge_runs(id INTEGER PRIMARY KEY, cost_usd REAL, usage TEXT, at TEXT);
        """)
        for identity in range(1, count + 1):
            db.execute("INSERT INTO theses VALUES(?,?,?,?,?,?,?,NULL)", (
                identity, json.dumps({"title": "QQQ-benchmarked idea", "kind": "enter_now", "benchmark": "QQQ"}),
                "closed", OPEN, CLOSE, OPEN,
                json.dumps({"return": .1, "excess": .08}),
            ))
            for side, price, at in (("buy", 100, OPEN), ("sell", 110, CLOSE)):
                order = f"{identity}-{side}"
                fill = {"symbol": "S0", "side": side, "shares": 10, "average_price": price,
                        "client_order_id": order, "fees": 0}
                db.execute("INSERT INTO thesis_events(thesis_id,kind,detail,at) VALUES(?,?,?,?)",
                           (identity, "fill", json.dumps(fill), at))
                db.execute("INSERT INTO events(source,event_type,headline,content_snippet) VALUES(?,?,?,?)",
                           ("v2-hunt", "order_intent", order, json.dumps({"cost": {"expected_real_cost_bps": 5}})))
        if malformed:
            db.execute("INSERT INTO theses VALUES(?,?,?,?,?,?,?,NULL)",
                       (count + 1, "{broken", "broken_status", OPEN, CLOSE, OPEN, None))
        db.execute("INSERT INTO judge_runs VALUES(1,2.5,'{}',?)", (OPEN,))
    membership = tmp_path / "analyst_test" / "membership"
    membership.mkdir(parents=True)
    (membership / "2026-11-23.json").write_text(json.dumps({"at": "2026-11-23T14:00:00+00:00", "symbols": MEMBERS}))
    cache = {"version": 2, "indexes": {"sp500": {"symbols": MEMBERS, "fetched_at": NOW.timestamp()}}}
    (tmp_path / "stock_universe.json").write_text(json.dumps(cache))
    return backup


def closes(symbols, lookback):
    assert 1 <= lookback <= job.MAX_HISTORY_DAYS
    prices = {symbol: ([100, 110, 130] if symbol == "SPY" else [100, 101, 102]) for symbol in symbols}
    return pd.DataFrame(prices, index=pd.to_datetime(["2026-11-23", "2026-11-24", "2026-11-25"]))


def test_backup_job_measures_spy_keeps_damage_caches_and_publishes_atomically(tmp_path, monkeypatch):
    backup = fixture_backup(tmp_path)
    before = backup.read_bytes()
    published = []
    replace = os.replace

    def observed_replace(source, destination, **kwargs):
        assert kwargs["src_dir_fd"] == kwargs["dst_dir_fd"]
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=kwargs["src_dir_fd"])) as stream:
            assert json.load(stream)
            assert os.fstat(stream.fileno()).st_mode & 0o777 == 0o640
        published.append(destination)
        replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", observed_replace)
    result, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    assert code == 0
    idea, damaged = result["ideas"]
    assert idea["return"] == pytest.approx(.1)
    assert idea["excess_after_cost"] == pytest.approx(-.20105)
    assert idea["pick_percentile"] == 100
    assert idea["measurement_window"] == {"start": "2026-11-23", "end": "2026-11-25"}
    assert damaged["pick_comparison"]["reason"] == "malformed_evidence"
    assert result["facts"]["closed_ideas"] == 2
    assert result["facts"]["excess_count"] == 1
    assert result["facts"]["dollars_above_sp500"] is None
    assert result["source_backup"] == {"file": backup.name, "date": "2026-11-28"}
    assert result["job"]["ideas_measured"] == 2
    assert published[-1] == "result.json"
    assert not list((tmp_path / "analyst_test").rglob(".analyst-*"))
    assert json.loads((tmp_path / "analyst_test/result.json").read_text()) == result
    assert backup.read_bytes() == before

    def unexpected_fetch(*_):
        pytest.fail("A finalized idea must reuse its saved measures")

    second, code = job.run_job(tmp_path, now=NOW, fetch_closes=unexpected_fetch)
    assert code == 0 and second["job"]["ideas_reused"] == 1
    assert second["ideas"][0] == idea
    assert second["facts"] == result["facts"]
    # Invalid finite/range/window caches must be recomputed, never blindly reused.
    cache_path = tmp_path / "analyst_test/ideas/1.json"
    for key, value in (("pick_percentile", 101), ("title", []),
                       ("measurement_window", {"start": "2026-11-24", "end": "2026-11-25"}),
                       ("excess_after_cost", float("nan"))):
        cache = json.loads(cache_path.read_text())
        cache["idea"][key] = value
        cache_path.write_text(json.dumps(cache))
        third, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
        assert code == 0 and third["job"]["ideas_reused"] == 0
        assert third["ideas"][0]["pick_percentile"] == 100
    cache = json.loads(cache_path.read_text())
    cache["membership"]["at"] = "2026-11-23T16:00:00+00:00"
    cache_path.write_text(json.dumps(cache))
    repaired, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    assert code == 0 and repaired["job"]["ideas_reused"] == 0
    # Retention removes source membership, but its validated cache proof survives.
    historical, code = job.run_job(tmp_path, now=NOW + timedelta(days=401), fetch_closes=unexpected_fetch)
    assert code == 0 and historical["job"]["ideas_reused"] == 1
    assert historical["ideas"][0] == idea
    assert historical["facts"] == result["facts"]
    assert not (tmp_path / "analyst_test/membership/2026-11-23.json").exists()
    with sqlite3.connect(backup) as db:
        db.execute("UPDATE theses SET opened_at=? WHERE id=2", ("9999-12-31T23:00:00-10:00",))
    damaged_dates, code = job.run_job(tmp_path, now=NOW + timedelta(days=401), fetch_closes=unexpected_fetch)
    assert code == 0 and damaged_dates["facts"]["closed_ideas"] == 2
    assert damaged_dates["ideas"][1]["opened"] is None
    assert damaged_dates["ideas"][1]["pick_comparison"]["reason"] == "malformed_evidence"

    # Copied damaged titles remain serializable and reusable, at the reader cap.
    with sqlite3.connect(backup) as db:
        db.execute("UPDATE theses SET proposal=? WHERE id=1", (json.dumps({
            "title": "Damaged\ud800\n\x00\u200b title " + "word " * 100, "kind": "enter_now"}),))
    repaired_title, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    title = repaired_title["ideas"][0]["title"]
    assert code == 0 and len(title) <= 200
    assert not any(character in title for character in ("\ud800", "\n", "\x00", "\u200b"))
    json.dumps(repaired_title, ensure_ascii=False).encode("utf-8", errors="strict")
    cached_title, code = job.run_job(tmp_path, now=NOW, fetch_closes=unexpected_fetch)
    assert code == 0 and cached_title["job"]["ideas_reused"] == 1
    assert cached_title["ideas"][0]["title"] == title

    verdict = job.analyst_verdict
    monkeypatch.setattr(job, "analyst_verdict", lambda *args: {
        **verdict(*args), "summary": "First complete sentence. " + "long word " * 100})
    short_summary, code = job.run_job(tmp_path, now=NOW, fetch_closes=unexpected_fetch)
    assert code == 0 and short_summary["summary"] == "First complete sentence."
    assert len(job._truncate_text("longword " * 100, 400)) <= 400


def test_cohorts_split_originating_runs_and_spend_without_changing_pooled_score(tmp_path):
    backup = fixture_backup(tmp_path, malformed=False, count=10)
    early = "2026-11-20T15:00:00+00:00"
    with sqlite3.connect(backup) as db:
        db.executemany("INSERT INTO judge_runs VALUES(?,?,?,?)", [
            (2, 1.0, '{"context_version":5}', early),
            (3, .5, '{"context_version":6}', OPEN),
            (4, 2.0, '{"context_version":6}', OPEN),
            (5, 1.5, '{}', CLOSE),
        ])
        db.execute("UPDATE theses SET run_id=id WHERE id<=4")
        db.execute("UPDATE theses SET run_id=4 WHERE id=5")
        db.execute("UPDATE theses SET run_id=99 WHERE id=6")
    pooled, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    assert code == 0 and pooled["facts"]["api_spend_usd"] == 7.5
    assert pooled["facts"]["closed_ideas"] == 10
    assert pooled["cohorts"][0]["facts"] == pooled["facts"]
    empty = pooled["cohorts"][1]
    assert empty["first_run_at"] is None and empty["verdict"] == "too_early"
    assert empty["facts"]["closed_ideas"] == empty["facts"]["total_closed_ideas"] == 0
    assert empty["facts"]["api_spend_usd"] == 0

    # Run 4 proposed two ideas, run 5 proposed none. Both costs count once.
    with sqlite3.connect(backup) as db:
        db.execute("UPDATE judge_runs SET usage=? WHERE id=4", ('{"context_version":7}',))
        db.execute("UPDATE judge_runs SET usage=? WHERE id=5", ('{"context_version":8}',))
    split, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    assert code == 0
    for key in ("facts", "verdict", "summary", "rule"):
        assert split[key] == pooled[key]
    assert [idea["cohort"] for idea in split["ideas"]] == [1, 1, 1, 2, 2, 1, 1, 1, 1, 1]
    old, new = split["cohorts"]
    assert (old["from_version"], old["to_version"], old["first_run_at"]) == (1, 6, early)
    assert (new["from_version"], new["to_version"], new["first_run_at"]) == (7, None, OPEN)
    assert old["facts"]["closed_ideas"] == 8 and old["facts"]["api_spend_usd"] == 4
    assert new["facts"]["closed_ideas"] == 2 and new["facts"]["api_spend_usd"] == 3.5
    assert old["verdict"] == new["verdict"] == "too_early"


def test_stored_result_before_cohorts_still_validates(tmp_path):
    fixture_backup(tmp_path, malformed=False)
    job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    legacy = json.loads((tmp_path / "analyst_test/result.json").read_text())
    del legacy["cohorts"]
    for idea in legacy["ideas"]:
        del idea["cohort"]
    assert validate_result(legacy)


def test_ten_qqq_benchmarked_ideas_do_not_pass_against_spy(tmp_path):
    fixture_backup(tmp_path, malformed=False, count=10)
    result, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    assert code == 0
    assert result["facts"]["closed_ideas"] == 10
    assert result["facts"]["mean_excess_after_cost"] == pytest.approx(-.20105)
    assert result["verdict"] == "no_evidence"

    # Missing applicable wait evidence cannot establish either decisive verdict.
    waiting_dir = tmp_path / "waiting"
    waiting_dir.mkdir()
    backup = fixture_backup(waiting_dir, malformed=False, count=10)
    with sqlite3.connect(backup) as db:
        proposal = {"title": "Waited before buying", "kind": "wait_for_trigger",
                    "scenarios": [{"picks": [{"symbol": "S0"}]}]}
        db.execute("UPDATE theses SET proposal=?,created_at=? WHERE id=1",
                   (json.dumps(proposal), "2026-11-20T15:00:00+00:00"))

    def winning_closes(symbols, lookback):
        frame = closes(symbols, lookback)
        if "SPY" in frame:
            frame["SPY"] = 100
        return frame

    waiting, code = job.run_job(waiting_dir, now=NOW, fetch_closes=winning_closes)
    assert code == 1 and waiting["verdict"] == "no_evidence"
    assert waiting["facts"]["mean_excess_after_cost"] > 0
    assert waiting["facts"]["mean_pick_percentile"] == 100
    assert waiting["facts"]["dollars_above_sp500"] > waiting["facts"]["api_spend_usd"]
    assert waiting["ideas"][0]["wait_value"]["wait_value"] is None

    # The response retains only recent ideas; every closed idea still votes.
    many_dir = tmp_path / "many"
    many_dir.mkdir()
    backup = fixture_backup(many_dir, malformed=False, count=501)
    with sqlite3.connect(backup) as db:
        db.execute("UPDATE theses SET closed_at=? WHERE id=501", ("2026-11-24T20:00:00+00:00",))
        db.execute("UPDATE theses SET proposal=? WHERE id=501", (json.dumps({"title": "Damaged", "kind": None}),))
    many, code = job.run_job(many_dir, now=NOW, fetch_closes=winning_closes)
    assert code == 0 and many["ideas_truncated"] is True and len(many["ideas"]) == 500
    assert {idea["id"] for idea in many["ideas"]} == set(range(1, 501))
    assert many["facts"]["closed_ideas"] == 501 and many["facts"]["excess_count"] == 500
    assert many["verdict"] == "no_evidence"  # Omitted damaged evidence still blocks a decisive verdict.


@pytest.mark.parametrize("at", ["2026-11-23T16:00:00+00:00", "2026-11-15T14:00:00+00:00"])
def test_membership_after_purchase_or_over_seven_days_old_cannot_create_percentile(tmp_path, at):
    fixture_backup(tmp_path, malformed=False)
    folder = tmp_path / "analyst_test/membership"
    (folder / "2026-11-23.json").unlink()
    (folder / f"{at[:10]}.json").write_text(json.dumps({"at": at, "symbols": MEMBERS}))
    result, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    idea = result["ideas"][0]
    assert code == 0 and idea["pick_percentile"] is None
    assert idea["pick_comparison"]["reason"] == "no_membership_at_open"
    assert result["facts"]["percentile_count"] == 0
    (folder / "2026-11-23.json").write_text(json.dumps({"at": "2026-11-23T14:00:00+00:00", "symbols": MEMBERS}))
    corrected, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    assert code == 0 and corrected["job"]["ideas_reused"] == 0
    assert corrected["ideas"][0]["pick_percentile"] == 100


def test_market_failure_writes_null_partial_result_and_cli_exits_nonzero(tmp_path, monkeypatch, capsys):
    fixture_backup(tmp_path)

    def unavailable(*_):
        raise TimeoutError("SECRET_API_KEY should never be logged")

    result, code = job.run_job(tmp_path, now=NOW, fetch_closes=unavailable)
    assert code == 1
    assert result["ideas"][0]["excess_after_cost"] is None
    assert result["ideas"][0]["pick_comparison"]["reason"] == "market_data_unavailable"
    assert json.loads((tmp_path / "analyst_test/result.json").read_text()) == result
    assert "SECRET" not in capsys.readouterr().err
    actual = job.run_job
    monkeypatch.setattr(job, "run_job", lambda directory, db_path: actual(directory, db_path, now=NOW, fetch_closes=unavailable))
    assert main(["analyst-test", "run", "--data-dir", str(tmp_path)]) == 1
    assert "SECRET" not in capsys.readouterr().err
    monkeypatch.setattr(job, "run_job", actual)

    # One failed population batch must not turn the surviving 100 stocks into
    # a selectively favorable percentile, even when SPY data is available.
    partial_dir = tmp_path / "partial"
    partial_dir.mkdir()
    fixture_backup(partial_dir, malformed=False, count=10)
    members = [f"S{index}" for index in range(200)]
    (partial_dir / "analyst_test/membership/2026-11-23.json").write_text(
        json.dumps({"at": "2026-11-23T14:00:00+00:00", "symbols": members}))

    def partial_failure(symbols, lookback):
        if "S0" in symbols:
            raise TimeoutError("SECRET_API_KEY must remain absent")
        frame = closes(symbols, lookback)
        if "SPY" in frame:
            frame["SPY"] = 100
        return frame

    partial, code = job.run_job(partial_dir, now=NOW, fetch_closes=partial_failure)
    assert code == 1 and partial["verdict"] == "no_evidence"
    assert partial["facts"]["mean_excess_after_cost"] > 0
    assert partial["facts"]["percentile_count"] == 0
    assert all(idea["pick_percentile"] is None and idea["pick_comparison"]["included"] >= 100
               and idea["pick_comparison"]["reason"] == "market_data_unavailable" for idea in partial["ideas"])
    assert "SECRET" not in capsys.readouterr().err


def test_live_path_aliases_are_refused_and_latest_backup_is_read_only(tmp_path, monkeypatch):
    newest = fixture_backup(tmp_path, malformed=False)
    live = tmp_path / "mrmrktkt.db"
    live.write_bytes(newest.read_bytes())
    alias = tmp_path / "live-alias.db"
    alias.symlink_to(live)
    hardlink = tmp_path / "live-hardlink.db"
    os.link(live, hardlink)
    for path in (live, alias, hardlink):
        with pytest.raises(ValueError, match="Live database refused"):
            job.run_job(tmp_path, path, now=NOW, fetch_closes=closes)
    old = newest.with_name("mrmrktkt-20261127.db")
    old.write_bytes(b"not a database")
    connect = sqlite3.connect
    seen = []

    def observed_connect(database, **kwargs):
        seen.append(database)
        assert "mode=ro&immutable=1" in database and kwargs["uri"] is True
        return connect(database, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", observed_connect)
    result, code = job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    assert code == 0 and result["source_backup"]["file"] == newest.name
    assert len(seen) == 1


def test_membership_freshness_retention_and_first_observation(tmp_path):
    fixture_backup(tmp_path, malformed=False)
    folder = tmp_path / "analyst_test/membership"
    old = folder / f"{(NOW - timedelta(days=400)).date()}.json"
    old.write_text("{}")
    unrelated = folder / "notes.json"
    unrelated.write_text("{}")
    (folder / "2026-11-24.json").write_text(json.dumps({"at": "9999-12-31T23:00:00-10:00", "symbols": MEMBERS}))
    job.run_job(tmp_path, now=NOW, fetch_closes=closes)
    today = folder / "2026-11-28.json"
    first = today.read_bytes()
    assert not old.exists() and unrelated.exists()
    job.run_job(tmp_path, now=NOW + timedelta(hours=1), fetch_closes=closes)
    assert today.read_bytes() == first
    tomorrow = NOW + timedelta(days=4)
    result, code = job.run_job(tmp_path, now=tomorrow, fetch_closes=closes)
    assert code == 0 and "membership_unavailable" in result["job"]["errors"]
    assert not (folder / f"{tomorrow.date()}.json").exists()


def _blocked_market_worker(*_):
    time.sleep(60)


def _confinement_market_worker(*_):
    raise SystemExit(2)


def test_market_process_imports_only_data_code_and_has_hard_wall_timeout(tmp_path, monkeypatch):
    probe = subprocess.run([sys.executable, "-c", """
import sys
from mrmrktkt.ops import _parser
_parser().parse_args(['analyst-test', 'run'])
from mrmrktkt.hunt.analyst_test_job import _market_bars_class
_market_bars_class()
for name in sys.modules:
    assert not name.startswith(('mrmrktkt.execution', 'mrmrktkt.strategy', 'mrmrktkt.analysis', 'xgboost')), name
    assert name not in {'alpaca.trading.client', 'alpaca.trading.stream', 'alpaca.trading.requests'}, name
assert 'mrmrktkt.data.alpaca_bars' in sys.modules
assert 'alpaca.data.historical.stock' in sys.modules
"""], capture_output=True, text=True, timeout=30)
    assert probe.returncode == 0, probe.stderr
    monkeypatch.setattr(job, "_market_worker", _blocked_market_worker)
    started = time.monotonic()
    with job._OutputFiles(tmp_path) as output, pytest.raises(TimeoutError):
        job._fetch_batch(["SPY"], 30, .1, output)
    assert time.monotonic() - started < 3
    assert not list((tmp_path / "analyst_test").glob(".market-*"))


def test_output_confinement_rejects_symlink_directories_and_files_before_writes(tmp_path, capsys, monkeypatch):
    for attack in ("output", "membership", "ideas", "result", "temporary", "retained_membership"):
        data_dir = tmp_path / attack
        data_dir.mkdir()
        fixture_backup(data_dir, malformed=False)
        output = data_dir / "analyst_test"
        outside = tmp_path / f"outside-{attack}"
        outside.mkdir()
        victim = outside / "2020-01-01.json"
        victim.write_bytes(b"outside-must-survive")
        if attack == "output":
            output.rename(outside / "original-output")
            output.symlink_to(outside, target_is_directory=True)
        elif attack == "membership":
            (output / "membership").rename(outside / "original-membership")
            (output / "membership").symlink_to(outside, target_is_directory=True)
        elif attack == "ideas":
            (output / "ideas").symlink_to(outside, target_is_directory=True)
        else:
            target = {"result": output / "result.json", "temporary": output / (".analyst-" + "a" * 32 + ".tmp"),
                      "retained_membership": output / "membership/2020-01-01.json"}[attack]
            target.symlink_to(victim)
        before = {str(path.relative_to(tmp_path)): path.read_bytes() for path in tmp_path.rglob("*")
                  if path.is_file() and not path.is_symlink()}
        assert main(["analyst-test", "run", "--data-dir", str(data_dir)]) == 1
        assert capsys.readouterr().err.strip() == "output_confinement"
        after = {str(path.relative_to(tmp_path)): path.read_bytes() for path in tmp_path.rglob("*")
                 if path.is_file() and not path.is_symlink()}
        assert after == before
        assert victim.read_bytes() == b"outside-must-survive"
        assert not list(outside.glob(".analyst-*"))

    # A child-detected violation must escape the market-data fallback in the parent.
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    fixture_backup(child_dir, malformed=False)
    monkeypatch.setattr(job, "_market_worker", _confinement_market_worker)
    with pytest.raises(job.OutputConfinementError):
        job.run_job(child_dir, now=NOW)
    assert not (child_dir / "analyst_test/result.json").exists()
    assert not list((child_dir / "analyst_test").glob(".market-*"))

    # Replacing the created temporary file cannot turn the published result into a symlink.
    race_dir = tmp_path / "temporary-swap"
    race_dir.mkdir()
    outside = tmp_path / "outside-temporary-swap"
    outside.write_bytes(b"outside-must-survive")
    fsync = os.fsync
    with job._OutputFiles(race_dir) as output:
        def swap_temporary(descriptor):
            fsync(descriptor)
            temporary = next((race_dir / "analyst_test").glob(".analyst-*"))
            temporary.unlink()
            temporary.symlink_to(outside)

        monkeypatch.setattr(os, "fsync", swap_temporary)
        with pytest.raises(job.OutputConfinementError):
            job._atomic_write(output, "", "result.json", {"safe": True})
        assert not (race_dir / "analyst_test/result.json").exists()
        assert outside.read_bytes() == b"outside-must-survive"


def test_missing_or_unknown_proposal_kind_keeps_closed_idea_but_blocks_verdict(tmp_path):
    backup = fixture_backup(tmp_path, malformed=False, count=10)

    def winning_closes(symbols, lookback):
        frame = closes(symbols, lookback)
        if "SPY" in frame:
            frame["SPY"] = 100
        return frame

    valid, code = job.run_job(tmp_path, now=NOW, fetch_closes=winning_closes)
    assert code == 0 and valid["verdict"] == "adds_value"
    for proposal in ({"title": "Missing kind"}, {"title": "Unknown kind", "kind": "buy_now"},
                     {"title": "Wrong kind type", "kind": ["enter_now"]}):
        with sqlite3.connect(backup) as db:
            db.execute("UPDATE theses SET proposal=? WHERE id=1", (json.dumps(proposal),))
        result, code = job.run_job(tmp_path, now=NOW, fetch_closes=winning_closes)
        damaged = result["ideas"][0]
        assert code == 0 and result["verdict"] == "no_evidence"
        assert result["facts"]["closed_ideas"] == 10 and result["facts"]["excess_count"] == 9
        assert damaged["pick_comparison"]["reason"] == "malformed_evidence"
        assert all(damaged[field] is None for field in ("return", "excess_after_cost", "pick_percentile", "wait_value"))
