"""Pure arithmetic and registered verdict boundaries for the analyst test."""

from datetime import date

import pandas as pd
import pytest


def test_analyst_pick_percentile_exact_window_ties_and_missing_closes():
    from mrmrktkt.hunt.analyst_test import pick_percentile

    start, end = date(2026, 1, 5), date(2026, 1, 7)
    closes = pd.DataFrame({
        "A": [100, 90, 80], "B": [100, 95, 90],
        "C": [100, 100, 100], "D": [100, 110, 120],
        "MISSING": [100, float("nan"), 70],
    }, index=pd.date_range(start, end))
    listed = ["A", "B", "C", "D"]
    result = pick_percentile(closes, listed, start, end, .1, min_comparables=4)
    assert result == {"value": 75, "included": 4, "excluded": 0,
                      "membership": "current", "reason": None}
    assert pick_percentile(closes, listed, start, end, 0,
                           min_comparables=4)["value"] == 62.5
    result = pick_percentile(closes, [*listed, "MISSING"], start, end, .1,
                             min_comparables=4)
    assert result["value"] == 75 and result["included"] == 4 and result["excluded"] == 1
    too_small = pick_percentile(closes, listed, start, end, .1)
    assert too_small["value"] is None and too_small["reason"] == "too_few_comparables"



def test_analyst_excess_after_recorded_and_default_order_costs():
    from mrmrktkt.hunt.analyst_test import excess_after_cost

    # Partial fills share an order ID, but each new share's cost is counted once.
    events = [
        {"id": index, "kind": "fill", "at": f"2026-01-0{day}T16:00:00+00:00",
         "detail": {"symbol": "AAA", "side": side, "shares": shares,
                    "average_price": price, "fees": 0, "client_order_id": order_id}}
        for index, (day, side, shares, price, order_id) in enumerate([
            (5, "buy", 4, 100, "buy"), (5, "buy", 6, 100, "buy"),
            (7, "sell", 10, 110, "sell"),
        ], 1)
    ]
    intents = {"buy": {"cost": {"expected_real_cost_bps": 2}},
               "sell": {"cost": {"expected_real_cost_bps": 3}}}
    assert excess_after_cost(.08, events, intents) == pytest.approx(.08 - .53 / 1000)
    assert excess_after_cost(.08, events, {}) == pytest.approx(.08 - 1.05 / 1000)
    assert excess_after_cost(.08, events, {}, assumed_cost_bps=7) == pytest.approx(.08 - 1.47 / 1000)


def test_analyst_fill_replay_rejects_invalid_sequences_and_uses_utc_completion(tmp_path):
    import copy
    import json
    import sqlite3

    from mrmrktkt.hunt import analyst_test_job as job
    from mrmrktkt.hunt.analyst_test import fill_totals
    from tests.test_analyst_test_job import NOW, closes, fixture_backup

    def event(side, shares, at, price=100):
        return {"kind": "fill", "at": at,
                "detail": {"symbol": "S0", "side": side, "shares": shares,
                           "average_price": price, "fees": 0}}

    buy = event("buy", 1, "2026-11-23T20:00:00+05:00")
    sell = event("sell", 1, "2026-11-23T12:00:00-04:00", 110)
    # Input order and timestamp text order both put the sale before the purchase.
    assert fill_totals([sell, buy]) == (100, 110, {})
    fractional = [event(side, quantity, f"2026-11-23T{hour}:00:00+00:00")
                  for side, quantity, hour in (("buy", .1, 15), ("buy", .2, 16), ("sell", .3, 17))]
    assert fill_totals(fractional) == (30, 30, {})
    without_timestamps = [{key: value for key, value in item.items() if key != "at"}
                          for item in (buy, sell)]
    assert fill_totals(without_timestamps) == (100, 110, {})

    oversold = [buy, event("sell", 10, "2026-11-24T16:00:00+00:00"),
                event("buy", 9, "2026-11-25T16:00:00+00:00")]
    second_round = [buy, sell, event("buy", 1, "2026-11-24T16:00:00+00:00"),
                    event("sell", 1, "2026-11-25T16:00:00+00:00")]
    inflated_tolerance = [event("buy", 1e16, "2026-11-23T15:00:00+00:00"),
                          event("sell", 1e16 - 10, "2026-11-24T15:00:00+00:00"),
                          event("sell", 11, "2026-11-25T15:00:00+00:00")]
    invalid_sequences = [oversold, second_round, inflated_tolerance, [sell], [buy, without_timestamps[1]]]
    for key in ("shares", "average_price"):
        for value in (0, -1, float("nan"), float("inf"), float("-inf")):
            damaged = copy.deepcopy([buy, sell])
            damaged[0]["detail"][key] = value
            invalid_sequences.append(damaged)
    for events in invalid_sequences:
        assert fill_totals(events) == (None, None, {})

    backup = fixture_backup(tmp_path, malformed=False, count=10)

    def winning_closes(symbols, lookback):
        frame = closes(symbols, lookback)
        if "SPY" in frame:
            frame["SPY"] = 100
        return frame

    for events in (oversold, second_round):
        with sqlite3.connect(backup) as db:
            db.execute("DELETE FROM thesis_events WHERE thesis_id=1")
            db.executemany("INSERT INTO thesis_events(thesis_id,kind,detail,at) VALUES(1,?,?,?)",
                           [(item["kind"], json.dumps(item["detail"]), item["at"]) for item in events])
        result, _ = job.run_job(tmp_path, now=NOW, fetch_closes=winning_closes)
        damaged = next(item for item in result["ideas"] if item["id"] == 1)
        assert damaged["pick_comparison"]["reason"] == "malformed_evidence"
        assert all(damaged[key] is None for key in ("return", "invested_usd", "excess_after_cost", "pick_percentile"))
        assert damaged["measurement_window"] == {"start": None, "end": None}
        assert result["facts"]["closed_ideas"] == 10 and result["facts"]["excess_count"] == 9
        assert result["verdict"] == "no_evidence"

    # A completed fill window ends at liquidation even before lifecycle catches up.
    completed = [event("sell", 1, "2026-11-25T03:00:00+08:00", 110), buy]
    with sqlite3.connect(backup) as db:
        db.execute("UPDATE theses SET status='open',closed_at=NULL WHERE id=1")
        db.execute("DELETE FROM thesis_events WHERE thesis_id=1")
        db.executemany("INSERT INTO thesis_events(thesis_id,kind,detail,at) VALUES(1,?,?,?)",
                       [(item["kind"], json.dumps(item["detail"]), item["at"]) for item in completed])
    result, code = job.run_job(tmp_path, now=NOW, fetch_closes=winning_closes)
    measured = next(item for item in result["ideas"] if item["id"] == 1)
    assert code == 0 and measured["provisional"]
    assert measured["return"] == pytest.approx(.1)
    assert measured["measurement_window"] == {"start": "2026-11-23", "end": "2026-11-24"}



def test_analyst_wait_value_after_trigger_and_without_buying():
    from mrmrktkt.hunt.analyst_test import wait_value

    proposed, ended = date(2026, 1, 5), date(2026, 1, 7)
    closes = pd.DataFrame({"AAA": [100, 75, 80], "BBB": [200, 170, 180]},
                          index=pd.date_range(proposed, ended))
    bought_after_sign = wait_value(closes, ["AAA", "BBB"], proposed, ended, .05)
    assert bought_after_sign == {"buy_at_once_return": pytest.approx(-.15),
                                 "actual_return": .05, "wait_value": pytest.approx(.20)}
    never_bought = wait_value(closes, ["AAA", "BBB"], proposed, ended, 0)
    assert never_bought == {"buy_at_once_return": pytest.approx(-.15),
                           "actual_return": 0, "wait_value": pytest.approx(.15)}



def test_analyst_verdict_pre_registered_boundaries_and_summaries():
    from mrmrktkt.hunt.analyst_test import analyst_verdict

    def ideas(count, excess, percentile):
        return [{"excess_after_cost": excess, "pick_percentile": percentile,
                 "wait_value": {"buy_at_once_return": -.02, "actual_return": 0, "wait_value": .02},
                 "invested_usd": 1000} for _ in range(count)]

    for count, excess, percentile, spend, verdict in (
        (9, .01, 55, 10, "too_early"),
        (10, .01, 55, 10, "adds_value"),
        (10, -.01, 44.999, 10, "worse"),
        (10, -.01, 45, 10, "no_evidence"),
        (10, .01, 55, 100, "no_evidence"),  # Earnings must exceed the analyst bill.
        (10, 0, 55, 0, "no_evidence"),
        (10, .01, 54.999, 10, "no_evidence"),
    ):
        result = analyst_verdict(ideas(count, excess, percentile), spend)
        assert result["verdict"] == verdict
        assert result["facts"]["closed_ideas"] == count
        assert result["facts"]["ideas_needed"] == max(0, 10 - count)

    for excess, percentile in ((.01, 55), (-.01, 44)):
        for field in ("excess_after_cost", "pick_percentile", "invested_usd"):
            for invalid in (None, float("nan"), float("inf"), "bad"):
                rows = ideas(10, excess, percentile)
                rows[0][field] = invalid
                assert analyst_verdict(rows, 0)["verdict"] == "no_evidence"
        for invalid in (-1, 101):
            assert analyst_verdict(ideas(10, excess, invalid), 0)["verdict"] == "no_evidence"
    overflowing = ideas(10, 1e308, 100)
    assert analyst_verdict(overflowing, 0)["verdict"] == "no_evidence"
    assert analyst_verdict(overflowing, 0)["facts"]["dollars_above_sp500"] is None
    assert analyst_verdict(ideas(10, .01, 55), None)["verdict"] == "no_evidence"
    assert analyst_verdict(ideas(10, -.01, 44), None)["verdict"] == "worse"

    early = analyst_verdict(ideas(3, 212 / 3000, 61), 18)
    assert early["summary"] == (
        "Too early to say: 3 of the 10 finished ideas needed. So far its picks beat 61% "
        "of the stocks it could have chosen, and it earned $212 more than the S&P 500 "
        "against $18 paid for the analyst."
    )
    assert len(early["summary"]) <= 400
    passed = analyst_verdict(ideas(10, .01, 55), 10)
    assert passed["summary"] == (
        "The analyst adds value: 10 finished ideas. Its picks beat 55% of the stocks it "
        "could have chosen, and it earned $100 more than the S&P 500 against $10 paid for the analyst."
    )
    assert len(passed["summary"]) <= 400
    assert passed["facts"] == {
        "closed_ideas": 10, "ideas_needed": 0, "excess_count": 10, "percentile_count": 10,
        "wait_count": 10, "mean_excess_after_cost": pytest.approx(.01),
        "mean_pick_percentile": 55, "mean_wait_value": pytest.approx(.02),
        "dollars_above_sp500": pytest.approx(100), "api_spend_usd": 10, "net_usd": pytest.approx(90),
    }
    for percentile, prefix in ((44, "The analyst did worse"),
                               (45, "No evidence that the analyst adds value yet")):
        summary = analyst_verdict(ideas(10, -.01, percentile), 10)["summary"]
        assert summary == (
            f"{prefix}: 10 finished ideas. Its picks beat {percentile}% of the stocks it "
            "could have chosen, and it earned $100 less than the S&P 500 against $10 paid for the analyst."
        )
        assert len(summary) <= 400


def test_analyst_summary_without_finished_ideas():
    from mrmrktkt.hunt.analyst_test import analyst_verdict

    for spend, cost in ((.75, " The analyst has cost $0.75 so far."),
                        (None, ""), (1e308, "")):
        summary = analyst_verdict([], spend)["summary"]
        assert summary == "Too early to say: no idea has finished yet (10 are needed)." + cost
        assert len(summary) <= 400


def test_analyst_summary_states_missing_measures():
    from mrmrktkt.hunt.analyst_test import analyst_summary

    for percentile, dollars, spend, detail in (
        (None, 212, 18, "So far its picks could not yet be ranked against the stock list, and "
         "it earned $212 more than the S&P 500 against $18 paid for the analyst."),
        (61.4, None, 18, "So far its picks beat 61% of the stocks it could have chosen, and "
         "no idea could yet be compared with the S&P 500, with $18 paid for the analyst."),
        (None, None, .75, "None of the 3 finished ideas could be measured yet. The analyst has cost $0.75 so far."),
        (None, 1212, None, "So far its picks could not yet be ranked against the stock list, and "
         "it earned $1,212 more than the S&P 500."),
        (None, -.75, 9.5, "So far its picks could not yet be ranked against the stock list, and "
         "it earned $0.75 less than the S&P 500 against $9.50 paid for the analyst."),
        (None, None, None, "None of the 3 finished ideas could be measured yet."),
        (None, 1e308, .75, "So far its picks could not yet be ranked against the stock list, and "
         "3 of 3 ideas were compared with the S&P 500, with $0.75 paid for the analyst."),
    ):
        facts = {"closed_ideas": 3, "mean_pick_percentile": percentile,
                 "dollars_above_sp500": dollars, "api_spend_usd": spend,
                 "percentile_count": 3 if percentile is not None else 0,
                 "excess_count": 3 if dollars is not None else 0}
        summary = analyst_summary("too_early", facts)
        assert summary == "Too early to say: 3 of the 10 finished ideas needed." + (f" {detail}" if detail else "")
        assert len(summary) <= 400


def test_analyst_summary_states_each_partial_measure_coverage():
    from mrmrktkt.hunt.analyst_test import analyst_summary

    for percentile_count, excess_count in ((1, 3), (3, 2), (1, 2)):
        facts = {"closed_ideas": 3, "percentile_count": percentile_count,
                 "excess_count": excess_count, "mean_pick_percentile": 61.4,
                 "dollars_above_sp500": 212, "api_spend_usd": 18}
        percentile_coverage = " (measured for 1 of 3 ideas)" if percentile_count == 1 else ""
        excess_coverage = " (measured for 2 of 3 ideas)" if excess_count == 2 else ""
        assert analyst_summary("too_early", facts) == (
            "Too early to say: 3 of the 10 finished ideas needed. So far its picks beat 61% "
            f"of the stocks it could have chosen{percentile_coverage}, and it earned $212 "
            f"more than the S&P 500{excess_coverage} against $18 paid for the analyst."
        )

    # Coverage belongs to the money clause even when the comparison is zero or negative.
    for dollars, earned in ((0, "it matched the S&P 500"),
                            (-.75, "it earned $0.75 less than the S&P 500")):
        facts.update(percentile_count=0, excess_count=2, dollars_above_sp500=dollars)
        assert analyst_summary("too_early", facts) == (
            "Too early to say: 3 of the 10 finished ideas needed. So far "
            "its picks could not yet be ranked against the stock list, and "
            f"{earned} (measured for 2 of 3 ideas) against $18 paid for the analyst."
        )

    for verdict, prefix in (("adds_value", "The analyst adds value"),
                            ("worse", "The analyst did worse")):
        facts.update(closed_ideas=10, percentile_count=6, excess_count=8,
                     dollars_above_sp500=212)
        assert analyst_summary(verdict, facts) == (
            f"{prefix}: 10 finished ideas. Its picks beat 61% of the stocks it could have "
            "chosen (measured for 6 of 10 ideas), and it earned $212 more than the S&P 500 "
            "(measured for 8 of 10 ideas) against $18 paid for the analyst."
        )


@pytest.mark.parametrize("dollars,mean_excess,comparison", [
    (212, .024, "it earned $212 more than the S&P 500 (measured for 2 of 3 ideas)"),
    (None, .024, "its ideas were ahead of the S&P 500 by 2.4 percentage points on average "
     "(measured for 2 of 3 ideas)"),
    (float("inf"), .024, "its ideas were ahead of the S&P 500 by 2.4 percentage points on average "
     "(measured for 2 of 3 ideas)"),
    (float("nan"), -.024, "its ideas were behind the S&P 500 by 2.4 percentage points on average "
     "(measured for 2 of 3 ideas)"),
    (None, 0, "its ideas were level with the S&P 500 (measured for 2 of 3 ideas)"),
    (None, None, "2 of 3 ideas were compared with the S&P 500, but the result is not available"),
    (None, 1e308, "2 of 3 ideas were compared with the S&P 500"),
])
def test_analyst_summary_reports_partial_benchmark_without_percentiles(dollars, mean_excess, comparison):
    from mrmrktkt.hunt.analyst_test import analyst_summary

    facts = {"closed_ideas": 3, "excess_count": 2, "percentile_count": 0,
             "dollars_above_sp500": dollars, "mean_excess_after_cost": mean_excess,
             "mean_pick_percentile": None}
    assert analyst_summary("too_early", facts) == (
        "Too early to say: 3 of the 10 finished ideas needed. So far "
        "its picks could not yet be ranked against the stock list, and "
        f"{comparison}."
    )


@pytest.mark.parametrize("percentile,ranking", [
    (61.4, "its picks beat 61% of the stocks it could have chosen (measured for 1 of 3 ideas)"),
    (None, "1 of 3 ideas could be ranked against the stock list, but the result is not available"),
])
def test_analyst_summary_reports_partial_ranking_without_benchmark(percentile, ranking):
    from mrmrktkt.hunt.analyst_test import analyst_summary

    facts = {"closed_ideas": 3, "excess_count": 0, "percentile_count": 1,
             "dollars_above_sp500": None, "mean_excess_after_cost": None,
             "mean_pick_percentile": percentile}
    assert analyst_summary("too_early", facts) == (
        f"Too early to say: 3 of the 10 finished ideas needed. So far {ranking}, and "
        "no idea could yet be compared with the S&P 500."
    )


@pytest.mark.parametrize("verdict,count", [
    ("too_early", 3), ("no_evidence", 10), ("adds_value", 10), ("worse", 10),
])
@pytest.mark.parametrize("excess_coverage", [0, "partial", "full", None])
@pytest.mark.parametrize("percentile_coverage", [0, "partial", "full", None])
@pytest.mark.parametrize("dollars_available", [False, True])
@pytest.mark.parametrize("mean_excess_available", [False, True])
@pytest.mark.parametrize("percentile_available", [False, True])
def test_analyst_summary_preserves_measurements_and_partial_coverage(
        verdict, count, excess_coverage, percentile_coverage,
        dollars_available, mean_excess_available, percentile_available):
    from mrmrktkt.hunt.analyst_test import analyst_summary

    excess_count = {"partial": 2, "full": count}.get(excess_coverage, excess_coverage)
    percentile_count = {"partial": 1, "full": count}.get(percentile_coverage, percentile_coverage)
    facts = {"closed_ideas": count, "excess_count": excess_count, "percentile_count": percentile_count,
             "dollars_above_sp500": 212 if dollars_available else None,
             "mean_excess_after_cost": .024 if mean_excess_available else None,
             "mean_pick_percentile": 61.4 if percentile_available else None, "api_spend_usd": 18}
    original = facts.copy()
    summary = analyst_summary(verdict, facts)
    excess_available = dollars_available or mean_excess_available
    has_excess = excess_count != 0 and (excess_count is not None or excess_available)
    has_percentile = percentile_count != 0 and (percentile_count is not None or percentile_available)
    assert (f"None of the {count} finished ideas could be measured yet." in summary) == (
        not has_excess and not has_percentile)
    benchmark = ("it earned $212 more than the S&P 500" if dollars_available else
                 "its ideas were ahead of the S&P 500 by 2.4 percentage points on average")
    for measured, available, present, numeric, action in (
        (excess_count, excess_available, has_excess,
         benchmark, "were compared with the S&P 500"),
        (percentile_count, percentile_available, has_percentile,
         "its picks beat 61% of the stocks it could have chosen", "could be ranked against the stock list"),
    ):
        if present:
            if available:
                clause = numeric
                if measured is None:
                    clause += " (coverage unknown)"
                elif measured < count:
                    clause += f" (measured for {measured} of {count} ideas)"
            else:
                clause = f"{measured} of {count} ideas {action}, but the result is not available"
            assert clause.lower() in summary.lower()
        else:
            assert numeric.lower() not in summary.lower()
    if excess_count == 0 and has_percentile:
        assert "no idea could yet be compared with the S&P 500" in summary
    if percentile_count == 0 and has_excess:
        assert "its picks could not yet be ranked against the stock list" in summary.lower()
    assert len(summary) <= 400
    assert summary.endswith(".")
    assert facts == original


def test_analyst_summary_omits_zero_coverage_even_with_stale_measures():
    from mrmrktkt.hunt.analyst_test import analyst_summary

    facts = {"closed_ideas": 3, "percentile_count": 0, "excess_count": 0,
             "mean_pick_percentile": 61, "dollars_above_sp500": 212, "api_spend_usd": 18}
    assert analyst_summary("too_early", facts) == (
        "Too early to say: 3 of the 10 finished ideas needed. "
        "None of the 3 finished ideas could be measured yet. The analyst has cost $18 so far."
    )
    facts.update(closed_ideas=0)
    assert analyst_summary("too_early", facts) == (
        "Too early to say: no idea has finished yet (10 are needed). The analyst has cost $18 so far."
    )


def test_analyst_summary_explains_missing_evidence_without_inventing_overlap():
    from mrmrktkt.hunt.analyst_test import analyst_verdict

    for missing_percentiles, missing_excesses, missing_money in (
        (range(4), (), ()), ((), range(4), ()),
        (range(4), range(4, 8), ()), ((), (), range(1)),
    ):
        rows = [{"excess_after_cost": .01, "pick_percentile": 61, "invested_usd": 1000}
                for _ in range(10)]
        for field, indices in (("pick_percentile", missing_percentiles),
                               ("excess_after_cost", missing_excesses),
                               ("invested_usd", missing_money)):
            for index in indices:
                rows[index][field] = None
        result = analyst_verdict(rows, 18)
        assert result["verdict"] == "no_evidence"
        assert result["summary"].startswith(
            "No verdict yet: 10 finished ideas, but measurements are incomplete."
        )
        assert "fully measured" not in result["summary"]
        if missing_percentiles:
            assert "(measured for 6 of 10 ideas)" in result["summary"]
        assert len(result["summary"]) <= 400
        assert result["summary"].endswith(".")

    # Optional wait measurements and an unknown analyst bill do not mean comparison gaps.
    rows = [{"excess_after_cost": .01, "pick_percentile": 61, "invested_usd": 1000}
            for _ in range(10)]
    result = analyst_verdict(rows, None)
    assert result["summary"] == (
        "No evidence that the analyst adds value yet: 10 finished ideas. Its picks beat 61% "
        "of the stocks it could have chosen, and it earned $100 more than the S&P 500."
    )


def test_analyst_summary_marks_inconsistent_coverage_unknown():
    from mrmrktkt.hunt.analyst_test import analyst_summary

    for key in ("percentile_count", "excess_count"):
        for invalid in (4, -1, 1.5, "1", True, None, "missing"):
            facts = {"closed_ideas": 3, "percentile_count": 3, "excess_count": 3,
                     "mean_pick_percentile": 61, "dollars_above_sp500": 212, "api_spend_usd": 18}
            if invalid == "missing":
                del facts[key]
            else:
                facts[key] = invalid
            percentile_coverage = " (coverage unknown)" if key == "percentile_count" else ""
            excess_coverage = " (coverage unknown)" if key == "excess_count" else ""
            assert analyst_summary("too_early", facts) == (
                "Too early to say: 3 of the 10 finished ideas needed. So far its picks beat 61% "
                f"of the stocks it could have chosen{percentile_coverage}, and it earned $212 "
                f"more than the S&P 500{excess_coverage} against $18 paid for the analyst."
            )


def test_analyst_summary_handles_unknown_finished_count_and_missing_keys():
    from mrmrktkt.hunt.analyst_test import analyst_summary

    for invalid in (-1, 3.5, "3", True, None, "missing"):
        facts = {"percentile_count": 1, "excess_count": 2, "mean_pick_percentile": 61,
                 "dollars_above_sp500": 212, "api_spend_usd": 18}
        if invalid != "missing":
            facts["closed_ideas"] = invalid
        assert analyst_summary("too_early", facts) == (
            "Too early to say: the number of finished ideas is unknown. So far its picks beat 61% "
            "of the stocks it could have chosen (coverage unknown), and it earned $212 more than "
            "the S&P 500 (coverage unknown) against $18 paid for the analyst."
        )
    assert analyst_summary("no_evidence", {}) == (
        "No verdict yet: the number of finished ideas is unknown."
    )


def test_analyst_summary_shortens_words_without_cutting_amounts_or_coverage():
    from mrmrktkt.hunt.analyst_test import analyst_summary

    count = 10 ** 50
    facts = {"closed_ideas": count, "percentile_count": 1, "excess_count": 2,
             "mean_pick_percentile": 61, "dollars_above_sp500": 212, "api_spend_usd": 18}
    summary = analyst_summary("no_evidence", facts)
    assert summary == (
        f"No verdict yet: {count} finished ideas, but measurements are incomplete. "
        f"Its picks beat 61% of available stocks (measured for 1 of {count} ideas), and "
        f"it earned $212 more than the S&P 500 (measured for 2 of {count} ideas) "
        "against $18 paid for the analyst."
    )
    assert len(summary) <= 400
    for count in (10 ** 350, 10 ** 5000):
        facts["closed_ideas"] = count
        for verdict in ("too_early", "no_evidence", "adds_value", "worse"):
            summary = analyst_summary(verdict, facts)
            assert len(summary) <= 400
            assert summary.endswith(".")


def test_analyst_summary_matches_sp500_when_dollars_are_exactly_zero():
    from mrmrktkt.hunt.analyst_test import analyst_verdict

    for count, beginning, detail_prefix in (
        (3, "Too early to say: 3 of the 10 finished ideas needed.", "So far its"),
        (10, "No evidence that the analyst adds value yet: 10 finished ideas.", "Its"),
    ):
        ideas = [{"excess_after_cost": 0, "pick_percentile": 55, "invested_usd": 1000}
                 for _ in range(count)]
        summary = analyst_verdict(ideas, .75)["summary"]
        assert summary == (
            f"{beginning} {detail_prefix} picks beat 55% of the stocks it could have chosen, "
            "and it matched the S&P 500 against $0.75 paid for the analyst."
        )
        assert len(summary) <= 400

