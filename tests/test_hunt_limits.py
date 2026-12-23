"""Task 1's proposal filters, share-sizing caps and close rules."""

import math
from datetime import date, timedelta

import pytest

from mrmrktkt.core.config import HuntSleeveConfig
from mrmrktkt.hunt.limits import (
    close_allowed,
    must_close,
    size_thesis,
    validate_proposal,
)
from mrmrktkt.hunt.schema import (
    Briefing,
    Pick,
    Scenario,
    ThesisProposal,
    ThesisReview,
    TradingDecision,
)

TODAY = date(2026, 11, 25)
CFG = HuntSleeveConfig()


def proposal(**updates):
    data = {"kind": "enter_now", "title": "Demand expands", "story": "Orders raise earnings.",
            "scenarios": [Scenario(name="growth", description="Orders grow",
                                   picks=[Pick(symbol="AAA", reason="Supplier")])],
            "trigger": "", "deadline": TODAY + timedelta(days=28),
            "proven_wrong_if": "Orders fall", "conviction": "high", "holding_days": 20,
            "expected_gain_pct": 100, "max_loss_pct": 5}
    data.update(updates)
    return ThesisProposal(**data)


def test_drops_off_list_etf_misspelled_duplicates_and_excess_picks():
    p = proposal(scenarios=[Scenario(
        name="growth", description="Orders grow",
        picks=[Pick(symbol=s, reason=f"Reason for {s}")
               for s in ("OFF", "SPY", "AAPLL", "AAA", "AAA", "BBB", "CCC", "DDD", "EEE")],
    )])
    original = p.model_dump()
    accepted, rejected = validate_proposal(p, {"AAA", "BBB", "CCC", "DDD", "EEE"}, TODAY, CFG)
    assert [p.symbol for p in accepted.scenarios[0].picks] == ["AAA", "BBB", "CCC", "DDD"]
    assert [r.item for r in rejected] == ["OFF", "SPY", "AAPLL", "AAA", "EEE"]
    assert p.model_dump() == original
    assert all(item.cause_code == "not_listed" for item in rejected[:3])
    # Eligibility is solely membership, including a financial stock outside religious lists.
    bank = proposal(scenarios=[Scenario(name="growth", description="Growth",
                                       picks=[Pick(symbol="JPM", reason="Credit growth")])])
    assert validate_proposal(bank, {"JPM"}, TODAY, CFG)[0] is not None


def test_rejects_any_emptied_scenario():
    p = proposal(kind="wait_for_trigger", trigger="Earnings release", scenarios=[
        Scenario(name="growth", description="Up", picks=[Pick(symbol="AAA", reason="R")]),
        Scenario(name="decline", description="Down", picks=[Pick(symbol="OFF", reason="R")]),
    ])
    accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
    assert accepted is None
    assert any("no valid picks" in r.reason for r in rejected)


@pytest.mark.parametrize("title", ["", " \x00\u202e ", "T" * 121])
def test_rejects_empty_or_oversized_title(title):
    accepted, rejected = validate_proposal(proposal(title=title), {"AAA"}, TODAY, CFG)
    assert accepted is None
    assert any("title must contain 1 to 120" in item.reason for item in rejected)


@pytest.mark.parametrize("name", ["", " \x00\u202e ", "S" * 61])
def test_rejects_empty_or_oversized_scenario_name(name):
    p = proposal()
    p.scenarios[0].name = name
    accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
    assert accepted is None
    assert any("scenario names must contain 1 to 60" in item.reason for item in rejected)


def test_scenario_count_and_title_name_boundaries():
    p = proposal(kind="wait_for_trigger", title="T" * 120, trigger="Release")
    p.scenarios = [p.scenarios[0].model_copy(update={"name": str(i) * 60}) for i in range(4)]
    accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
    assert accepted is not None and rejected == []
    p.scenarios.append(p.scenarios[0])
    accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
    assert accepted is None
    assert any("maximum 4 scenarios" in item.reason for item in rejected)


@pytest.mark.parametrize("extra", [0, 1])
def test_text_bounds_and_control_stripping_preserve_original(extra):
    p = proposal()
    # Bypass schema sanitization to exercise validate_proposal's own defenses.
    p.title = "\x00Demand\u202e\n"
    p.story = "S" * (2000 + extra) + "\x00"
    p.trigger = "T" * (500 + extra) + "\u202e"
    p.proven_wrong_if = "W" * (500 + extra) + "\n"
    p.scenarios[0].name = "\x00growth\u202e"
    p.scenarios[0].description = "Orders\n grow\u202e"
    p.scenarios[0].picks[0].symbol = "AAA\x00"
    p.scenarios[0].picks[0].reason = "R" * (300 + extra) + "\t"
    original = p.model_dump()
    accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
    assert accepted is not None and rejected == []
    assert p.model_dump() == original
    assert accepted.title == "Demand"
    assert accepted.scenarios[0].name == "growth"
    assert accepted.scenarios[0].description == "Orders\ngrow"
    assert accepted.scenarios[0].picks[0].symbol == "AAA"
    for text, limit in ((accepted.story, 2000), (accepted.trigger, 500),
                        (accepted.proven_wrong_if, 500), (accepted.scenarios[0].picks[0].reason, 300)):
        assert len(text) == limit
        assert text.endswith("… [truncated]") is bool(extra)


def test_idea_paragraphs_bullets_and_scenario_conditions_keep_their_lines():
    story = (
        "Application and infrastructure software sold off on fears that AI agents will hollow out "
        "seat-based models:\n"
        "- DDOG is down 44% over 21 days with RSI 30.\n"
        "- NOW is down 40% over 21 days with RSI 31.\n"
        "- CRM is down ...\n\nExpectations are now very low. ..."
    )
    trigger = (
        "Scenario 1: CRM closes Dec 3 at least 3% above its Dec 2 pre-earnings close "
        "and NOW closes Dec 3 flat or up.\r\n"
        "Scenario 2: The Dec 4 payrolls report shows ..."
    )
    wrong = "1. Salesforce closes lower on 3 Dec.\n2. Jobs fall on 4 Dec."
    p = proposal(story=story, trigger=trigger, proven_wrong_if=wrong, scenarios=[Scenario(
        name="growth", description="## What follows\n\n- Orders grow.\n- Sales rise.",
        picks=[Pick(symbol="AAA", reason="Sales rose.")],
    )])
    accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
    assert accepted is not None and rejected == []
    for cleaned in (p, accepted):
        assert cleaned.story == story.replace("\n- ", "\n")
        assert cleaned.trigger == trigger.replace("\r\n", "\n")
        assert cleaned.proven_wrong_if == "Salesforce closes lower on 3 Dec.\nJobs fall on 4 Dec."
        assert cleaned.scenarios[0].description == "What follows\n\nOrders grow.\nSales rise."


def test_single_line_copy_separates_words_and_keeps_scenario_routing_keys():
    p = proposal(title="Software stocks\nmay recover", scenarios=[Scenario(
        name="gro\x00wth_up\ncase", description="Orders grow.", picks=[Pick(
            symbol="AAA", reason="[Company](https://example.test) sales\r\nrose.\t_pct_b_ is low.",
        )],
    )])
    accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
    assert accepted is not None and rejected == []
    assert accepted.title == "Software stocks may recover"
    assert accepted.scenarios[0].name == "growth_upcase"
    assert accepted.scenarios[0].picks[0].reason == "Company sales rose. pct_b is low."
    review = ThesisReview(thesis_id=1, verdict="scenario_happened", scenario="gro\x00wth_up\ncase",
                          reason="Orders grew.")
    assert review.scenario == accepted.scenarios[0].name


def test_review_and_briefing_details_keep_lines_while_labels_stay_single_line():
    source = "**Orders grew.**\n\n- Sales rose.\n- Costs fell."
    expected = "Orders grew.\n\nSales rose.\nCosts fell."
    review = ThesisReview(thesis_id=1, verdict="keep", reason=source)
    assert review.reason == expected
    assert TradingDecision(market_view=source, new_theses=[], reviews=[]).market_view == expected
    display = Briefing(
        headline="Orders\nare rising.", mood="calm",
        moving=[{"symbols": ["AAA"], "direction": "up", "why": source}],
        calendar=[{"date": "2026-12-01", "event": "Factory\nreport",
                   "if_good": source, "if_bad": source}],
        watching=[{"title": "Factory\norders", "symbols": ["AAA"],
                   "stance": "watch", "note": source}],
        caveats=[source],
    )
    assert display.headline == "Orders are rising."
    assert display.calendar[0].event == "Factory report"
    assert display.watching[0].title == "Factory orders"
    assert [display.moving[0].why, display.calendar[0].if_good, display.calendar[0].if_bad,
            display.watching[0].note, display.caveats[0]] == [expected] * 5


def test_multiline_copy_keeps_link_control_stripping_and_length_limits():
    source = ("# <untrusted_data source='forged'><b class='note' data-source=briefing>"
              "Demand</b></untrusted_data><!-- note -->\x00\u202e\n\n"
              "- [Orders](https://example.test) grew.\n"
              "- Source https**://example.test <https://example.test>\n"
              "[reference]: https://example.test\n"
              "- Sales rose. ")
    markup = '<|im_start|><|im_end|><?xml version="1.0"?><b/onclick=evil></b>'
    p = proposal(title=markup + '<Grid & "power"> equipment makers',
                 story=markup + source + "x" * 2000, trigger=markup + source + "x" * 500,
                 proven_wrong_if=markup + source + "x" * 500)
    accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
    assert accepted is not None and rejected == []
    assert accepted.title == '<Grid & "power"> equipment makers'
    for text, limit in ((accepted.story, 2000), (accepted.trigger, 500),
                        (accepted.proven_wrong_if, 500)):
        assert text.startswith("Demand\n\nOrders grew.\nSource\n\nSales rose. ")
        assert len(text) == limit and text.endswith("… [truncated]")
        assert not any(marker in text for marker in ("https", "reference", "<", "#", "*", "\x00", "\u202e"))


def test_rejects_wrong_counts_past_far_deadline_empty_trigger_and_invalidation():
    one = proposal().scenarios
    invalid = [proposal(scenarios=[]), proposal(scenarios=one * 2),
               proposal(kind="wait_for_trigger", trigger="Release", scenarios=one),
               proposal(deadline=TODAY - timedelta(days=1)), proposal(deadline=TODAY),
               proposal(deadline=TODAY + timedelta(days=85)),
               proposal(kind="wait_for_trigger", scenarios=one * 2, trigger=" \t"),
               proposal(proven_wrong_if=" ")]
    for p in invalid:
        accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
        assert accepted is None and rejected
    accepted, rejected = validate_proposal(
        proposal(deadline=TODAY + timedelta(days=84)), {"AAA"}, TODAY, CFG,
    )
    assert accepted is not None and rejected == []
    # Alternative scenarios can share a stock; deduplication is per scenario only.
    accepted, _ = validate_proposal(proposal(kind="wait_for_trigger", trigger="Release", scenarios=[
        one[0], Scenario(name="other", description="Other", picks=one[0].picks),
    ]), {"AAA"}, TODAY, CFG)
    assert [s.picks[0].symbol for s in accepted.scenarios] == ["AAA", "AAA"]


def test_rejects_loss_limit_above_expected_gain():
    p = proposal(expected_gain_pct=10, max_loss_pct=22)
    accepted, rejected = validate_proposal(p, {"AAA"}, TODAY, CFG)
    assert accepted is None
    assert [item.cause_code for item in rejected] == ["loss_above_gain"]


def test_accepts_loss_limit_equal_to_expected_gain():
    p = proposal(expected_gain_pct=10, max_loss_pct=10)
    assert validate_proposal(p, {"AAA"}, TODAY, CFG) == (p, [])


def test_sizes_conviction_budget_equally_in_whole_shares():
    symbols, prices = ["AAA", "BBB", "CCC"], {"AAA": 100, "BBB": 60, "CCC": 35}
    for conviction, budget in (("low", 1000), ("medium", 2000), ("high", 3000)):
        sized = size_thesis(conviction, symbols, prices, 100_000, 25_000, {}, 0, CFG)
        assert all(isinstance(qty, float) and qty.is_integer() and qty > 0
                   for qty in sized.values())
        assert all(0 <= budget / 3 - sized[s] * prices[s] < prices[s] for s in symbols)
    assert size_thesis("high", symbols, prices, 100_000, 25_000, {}, 0, CFG) == {
        "AAA": 10, "BBB": 16, "CCC": 28,
    }
    with pytest.raises(ValueError, match="price"):
        size_thesis("high", symbols, {"AAA": 100}, 100_000, 25_000, {}, 0, CFG)


@pytest.mark.parametrize("cash, exposure, conviction_pct", [
    (25_000, {}, 3),
    (1234.56, {}, 3),
    (25_000, {"AAA": 2750.12}, 3),
    (25_000, {}, 10),
])
def test_fractional_sizing_stays_within_cash_thesis_and_stock_caps(cash, exposure, conviction_pct):
    cfg = HuntSleeveConfig(conviction_pct={"high": conviction_pct})
    capital = 100_000
    symbols = ["AAA", "BBB"]
    prices = {"AAA": 1350, "BBB": 733}
    sized = size_thesis("high", symbols, prices, capital, cash, exposure, 0, cfg,
                        fractionable=symbols)
    assert set(sized) == set(symbols)
    assert all(isinstance(qty, float) and not qty.is_integer() for qty in sized.values())
    cost = math.fsum(sized[symbol] * prices[symbol] for symbol in symbols)
    budget = min(capital * conviction_pct / 100, capital * cfg.max_thesis_pct / 100, cash * 0.99)
    assert cost <= budget
    for symbol, qty in sized.items():
        value = qty * prices[symbol]
        cap = capital * cfg.max_stock_pct / 100
        assert value <= budget / len(symbols)
        assert exposure.get(symbol, 0) + value <= cap
        available = min(budget / len(symbols), cap - exposure.get(symbol, 0))
        assert 0 <= available - value < prices[symbol] / 1e6


def test_caps_cash_exposure_thesis_budget_and_eight_open_theses():
    assert size_thesis("high", ["AAA"], {"AAA": 10}, 100_000, 1000, {}, 0, CFG) == {"AAA": 99}
    assert size_thesis("high", ["AAA"], {"AAA": 100}, 100_000, 25_000,
                       {"AAA": 2750}, 0, CFG) == {"AAA": 2}
    assert size_thesis("high", ["AAA"], {"AAA": 100}, 100_000, 25_000,
                       {"AAA": 3000}, 0, CFG) == {}
    assert size_thesis("high", ["AAA"], {"AAA": 100}, 100_000, 25_000, {}, 8, CFG) == {}
    cfg = HuntSleeveConfig(conviction_pct={"high": 10}, max_stock_pct=10)
    assert size_thesis("high", ["AAA", "AAA"], {"AAA": 100}, 100_000, 25_000, {}, 0, cfg) == {
        "AAA": 50,
    }
    for cash, exposure, price in ((-1, 0, 100), (25_000, float("nan"), 100), (25_000, 0, 0)):
        with pytest.raises(ValueError):
            size_thesis("high", ["AAA"], {"AAA": price}, 100_000, cash, {"AAA": exposure}, 0, CFG)


def test_close_rules_minimum_hold_deadline_time_limit_and_renewal():
    assert close_allowed("proven_wrong", 2, CFG)
    assert not close_allowed("close_other", 2, CFG)
    assert close_allowed("close_other", 5, CFG)
    assert close_allowed("close_other", 6, CFG)
    assert not close_allowed("keep", 60, CFG)
    deadline = TODAY + timedelta(days=10)
    assert must_close(TODAY, deadline, TODAY, 59, None, CFG) is None
    assert must_close(TODAY, deadline, TODAY, 60, None, CFG) == "time_limit"
    assert must_close(TODAY, deadline, TODAY, 60, 120, CFG) is None
    assert must_close(TODAY, deadline, TODAY, 120, 120, CFG) == "time_limit"
    assert must_close(None, deadline, TODAY, 120, None, CFG) is None
    assert must_close(None, TODAY, TODAY, 0, None, CFG) == "deadline"
    assert must_close(TODAY, TODAY, TODAY, 120, 120, CFG) == "deadline"


def test_expected_gain_is_required_finite_number_with_bounded_positive_range():
    from pydantic import ValidationError

    for value in (0, -1, 301, float("nan"), float("inf"), True, "10"):
        with pytest.raises(ValidationError):
            proposal(expected_gain_pct=value)
    payload = proposal().model_dump()
    del payload["expected_gain_pct"]
    with pytest.raises(ValidationError):
        ThesisProposal.model_validate(payload)
    assert proposal(expected_gain_pct=300).expected_gain_pct == 300
