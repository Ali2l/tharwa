"""Pure, fixed validation, sizing and exit limits for judge-written theses."""

import math
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date

from mrmrktkt.core.config import HuntSleeveConfig
from mrmrktkt.hunt.schema import ThesisProposal, _plain_text, clean_text
from mrmrktkt.sleeves.rebalance import round_quantity_down


@dataclass(frozen=True)
class Rejection:
    item: str
    reason: str
    cause_code: str = field(default="rejection", compare=False)
    symbol: str | None = field(default=None, compare=False)
    idea_id: int | None = field(default=None, compare=False)


def validate_proposal(
    p: ThesisProposal, listed: set[str], today: date, cfg: HuntSleeveConfig,
) -> tuple[ThesisProposal | None, list[Rejection]]:
    rejected = []
    valid = p.model_copy(deep=True)
    valid.title = _plain_text(valid.title, literal_angles=True)
    valid.story = _plain_text(valid.story, 2000, multiline=True)
    valid.trigger = _plain_text(valid.trigger, 500, multiline=True)
    valid.proven_wrong_if = _plain_text(valid.proven_wrong_if, 500, multiline=True)
    for scenario in valid.scenarios:
        scenario.name = clean_text(scenario.name).strip()
        scenario.description = _plain_text(scenario.description, multiline=True)
        picks, seen = [], set()
        for pick in scenario.picks:
            pick.symbol = clean_text(pick.symbol)
            pick.reason = _plain_text(pick.reason, 300)
            if pick.symbol not in listed:
                reason = "not on the stock list"
                code = "not_listed"
            elif pick.symbol in seen:
                reason = "duplicate symbol in scenario"
                code = "duplicate"
            elif len(picks) >= cfg.max_picks_per_scenario:
                reason = "maximum picks per scenario"
                code = "cap_run"
            else:
                seen.add(pick.symbol)
                picks.append(pick)
                continue
            rejected.append(Rejection(pick.symbol, reason, code, pick.symbol))
        scenario.picks = picks

    problems, problem_codes = [], {}
    if not valid.title or len(valid.title) > 120:
        problems.append("title must contain 1 to 120 characters")
    if len(valid.scenarios) > 4:
        problems.append("maximum 4 scenarios per thesis")
    if any(not scenario.name or len(scenario.name) > 60 for scenario in valid.scenarios):
        problems.append("scenario names must contain 1 to 60 characters")
    if any(not scenario.picks for scenario in valid.scenarios):
        problems.append("scenario has no valid picks")
    if ((p.kind == "enter_now" and len(p.scenarios) != 1)
            or (p.kind == "wait_for_trigger" and len(p.scenarios) < 2)):
        problems.append("kind/scenario-count mismatch")
    if p.deadline <= today:
        problem_codes[len(problems)] = "deadline_passed"
        problems.append("deadline must be after today")
    elif (p.deadline - today).days * 5 / 7 > cfg.max_hold_days:
        problem_codes[len(problems)] = "deadline_late"
        problems.append("deadline exceeds maximum holding window")
    if valid.kind == "wait_for_trigger" and not valid.trigger.strip():
        problems.append("wait_for_trigger requires a trigger")
    if not valid.proven_wrong_if.strip():
        problems.append("proven_wrong_if must not be empty")
    if valid.max_loss_pct > valid.expected_gain_pct:
        problem_codes[len(problems)] = "loss_above_gain"
        problems.append("loss limit must not exceed expected gain")
    rejected.extend(Rejection(valid.title, reason, problem_codes.get(index, "rejection"))
                    for index, reason in enumerate(problems))
    return (None if problems else valid), rejected


def _nonnegative(value: float, name: str) -> None:
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and nonnegative")


def size_thesis(
    conviction: str, symbols: list[str], prices: dict[str, float], total_capital: float,
    sleeve_cash: float, exposure_by_symbol: dict[str, float], open_theses: int,
    cfg: HuntSleeveConfig, fractionable: Collection[str] = (),
) -> dict[str, float]:
    if open_theses >= cfg.max_open_theses:
        return {}
    if open_theses < 0:
        raise ValueError("open_theses must be nonnegative")
    symbols = list(dict.fromkeys(symbols))
    if conviction not in cfg.conviction_pct:
        raise ValueError(f"Unknown conviction: {conviction}")
    pct = cfg.conviction_pct[conviction]
    for value, name in ((total_capital, "total_capital"), (sleeve_cash, "sleeve_cash"),
                        (pct, "conviction_pct"), (cfg.max_thesis_pct, "max_thesis_pct"),
                        (cfg.max_stock_pct, "max_stock_pct")):
        _nonnegative(value, name)
    for symbol in symbols:
        price = prices.get(symbol)
        if price is None or not math.isfinite(price) or price <= 0:
            raise ValueError(f"Missing or invalid price for {symbol}")
        _nonnegative(exposure_by_symbol.get(symbol, 0), f"exposure for {symbol}")
    if not symbols:
        return {}
    budget = min(total_capital * pct / 100,
                 total_capital * cfg.max_thesis_pct / 100, sleeve_cash * 0.99)
    stock_cap = total_capital * cfg.max_stock_pct / 100
    if not math.isfinite(budget) or not math.isfinite(stock_cap):
        raise ValueError("Sizing limits must be finite")
    fractionable_set = set(fractionable)
    result = {}
    for symbol in symbols:
        exposure = exposure_by_symbol.get(symbol, 0)
        available = min(budget / len(symbols), max(0, stock_cap - exposure))
        fractional = symbol in fractionable_set
        quantity = round_quantity_down(available / prices[symbol], fractional)
        # Do not round a fraction up across an exposure or per-pick budget cap.
        while quantity and (quantity * prices[symbol] > available
                            or exposure + quantity * prices[symbol] > stock_cap):
            quantity = round_quantity_down(math.nextafter(quantity, 0), fractional)
        if quantity and (not fractional or quantity * prices[symbol] >= 1):
            result[symbol] = quantity
    # Division and multiplication can leave a summed cost just above the budget.
    while math.fsum(qty * prices[symbol] for symbol, qty in result.items()) > budget:
        symbol = next(reversed(result))
        fractional = symbol in fractionable_set
        quantity = round_quantity_down(math.nextafter(result[symbol], 0), fractional)
        if quantity and (not fractional or quantity * prices[symbol] >= 1):
            result[symbol] = quantity
        else:
            del result[symbol]
    return result


def close_allowed(verdict: str, trading_days_held: int, cfg: HuntSleeveConfig) -> bool:
    return verdict == "proven_wrong" or (
        verdict == "close_other" and trading_days_held >= cfg.min_hold_days
    )


def must_close(
    opened: date | None, deadline: date, today: date, trading_days_held: int,
    renewed_until_day: int | None, cfg: HuntSleeveConfig,
) -> str | None:
    if today >= deadline:
        return "deadline"
    limit = cfg.max_hold_days if renewed_until_day is None else renewed_until_day
    if opened is not None and trading_days_held >= limit:
        return "time_limit"
    return None
