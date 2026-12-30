"""Pure factor ranking and hysteresis for the stock hold sleeve."""

from dataclasses import dataclass
from math import isfinite

import pandas as pd

from mrmrktkt.core.config import HoldSleeveConfig
from mrmrktkt.data.sec_fundamentals import RoeResult


@dataclass(frozen=True)
class Candidate:
    symbol: str
    weight_pct: float
    roe: float | None
    momentum: float | None
    rank: int | None
    flags: tuple[str, ...]
    quality_better_than_pct: float | None = None
    trend_better_than_pct: float | None = None


@dataclass(frozen=True)
class Selection:
    targets: list[str]
    candidates: list[Candidate]
    exits_off_list: list[str]
    notes: list[str]


def factor_percentiles(
    roe_values: dict[str, float | None],
    momentum_values: dict[str, float | None],
) -> tuple[dict[str, float], dict[str, float]]:
    """Return average percentile ranks as fractions for each usable factor."""
    def ranks(values: dict[str, float | None]) -> dict[str, float]:
        usable = {
            symbol: value for symbol, value in values.items()
            if value is not None and isfinite(value)
        }
        return pd.Series(usable, dtype=float).rank(method="average", pct=True).to_dict()

    return ranks(roe_values), ranks(momentum_values)


def momentum_12_1(
    closes: pd.DataFrame, lookback: int, skip: int,
) -> dict[str, float]:
    """Compute the specified return using each symbol's available closes."""
    if lookback <= 0 or skip < 0:
        raise ValueError("lookback must be positive and skip nonnegative")
    result = {}
    for symbol in closes:
        history = closes[symbol].dropna()
        if len(history) < lookback + skip + 1:
            continue
        start = float(history.iloc[-1 - skip - lookback])
        end = float(history.iloc[-1 - skip])
        if isfinite(start) and isfinite(end) and start > 0 and end > 0:
            result[symbol] = end / start - 1
    return result


def ranking_group(
    halal_ranked: list[tuple[str, float]],
    held: list[str],
    cfg: HoldSleeveConfig,
) -> dict[str, float]:
    """Include held stocks through the wider size cutoff in halal list order."""
    held_symbols = set(held)
    return {
        symbol: weight
        for position, (symbol, weight) in enumerate(halal_ranked[:cfg.keep_size_rank], 1)
        if position <= cfg.size_group or symbol in held_symbols
    }


def select_holdings(
    halal_ranked: list[tuple[str, float]],
    roe: dict[str, RoeResult],
    momentum: dict[str, float],
    held: list[str],
    cfg: HoldSleeveConfig,
) -> Selection:
    if not halal_ranked:
        return Selection(list(held), [], [], ["halal list unavailable"])

    group = ranking_group(halal_ranked, held, cfg)
    roe_values = {
        symbol: roe[symbol].roe for symbol in group
        if symbol in roe and roe[symbol].roe is not None and isfinite(roe[symbol].roe)
    }
    momentum_values = {
        symbol: momentum[symbol] for symbol in group
        if symbol in momentum and isfinite(momentum[symbol])
    }
    roe_ranks, momentum_ranks = factor_percentiles(roe_values, momentum_values)
    scores = {
        symbol: (momentum_ranks[symbol] + roe_ranks[symbol]) / 2
        if symbol in roe_values else momentum_ranks[symbol]
        for symbol in momentum_values
    }
    ranked = sorted(scores, key=lambda symbol: (-scores[symbol], -group[symbol], symbol))
    ranks = {symbol: rank for rank, symbol in enumerate(ranked, 1)}
    candidates = [
        Candidate(
            symbol, group[symbol], roe_values.get(symbol), momentum_values.get(symbol),
            ranks.get(symbol),
            tuple(flag for flag, present in (
                ("no_roe", symbol in roe_values),
                ("no_momentum", symbol in momentum_values),
            ) if not present),
            roe_ranks[symbol] * 100 if symbol in roe_ranks else None,
            momentum_ranks[symbol] * 100 if symbol in momentum_ranks else None,
        )
        for symbol in ranked + sorted(
            group.keys() - ranks.keys(), key=lambda symbol: (-group[symbol], symbol),
        )
    ]
    targets = list(dict.fromkeys(
        symbol for symbol in held if symbol in ranks and ranks[symbol] <= cfg.keep_rank
    ))
    kept = set(targets)
    for symbol in ranked:
        if len(targets) >= cfg.holdings:
            break
        if symbol not in kept:
            targets.append(symbol)
            kept.add(symbol)

    listed = {symbol for symbol, _ in halal_ranked}
    return Selection(targets, candidates, [symbol for symbol in held if symbol not in listed], [])
