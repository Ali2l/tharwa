"""Offline examples for hold-sleeve ranking and retention."""

import pandas as pd
import pytest

from mrmrktkt.core.config import HoldSleeveConfig
from mrmrktkt.data.sec_fundamentals import RoeResult
from mrmrktkt.sleeves.hold_selection import (
    factor_percentiles,
    momentum_12_1,
    select_holdings,
)


def _universe(count):
    symbols = [f"S{index:02d}" for index in range(1, count + 1)]
    ranked = [(symbol, count - index) for index, symbol in enumerate(symbols)]
    roe = {
        symbol: RoeResult(symbol, 1 / index, None, None, "ok")
        for index, symbol in enumerate(symbols, 1)
    }
    momentum = {symbol: 1 / index for index, symbol in enumerate(symbols, 1)}
    return symbols, ranked, roe, momentum


def test_best_25_of_first_60_by_weight():
    symbols, ranked, roe, momentum = _universe(70)
    # The 61st symbol would outrank everyone if allowed into the size group.
    roe[symbols[60]] = RoeResult(symbols[60], 100, None, None, "ok")
    momentum[symbols[60]] = 100
    original = (list(ranked), dict(roe), dict(momentum))
    result = select_holdings(ranked, roe, momentum, [], HoldSleeveConfig())
    assert result.targets == symbols[:25]
    assert [candidate.symbol for candidate in result.candidates] == symbols[:60]
    assert [candidate.rank for candidate in result.candidates] == list(range(1, 61))
    assert symbols[60] not in result.targets
    assert (ranked, roe, momentum) == original


def test_hysteresis_keeps_rank_33_and_replaces_rank_45():
    symbols, ranked, roe, momentum = _universe(70)
    held = symbols[:23] + [symbols[32], symbols[44], symbols[60]]
    result = select_holdings(ranked, roe, momentum, held, HoldSleeveConfig())
    assert len(result.targets) == 25
    assert symbols[32] in result.targets
    assert symbols[44] not in result.targets
    assert symbols[25] not in result.targets
    # Still halal but ranked below the retention cutoff.
    assert symbols[60] not in result.targets
    assert result.exits_off_list == []
    assert held == symbols[:23] + [symbols[32], symbols[44], symbols[60]]


@pytest.mark.parametrize("rank,kept", [(40, True), (41, False)])
def test_held_stock_at_size_61_still_uses_keep_rank(rank, kept):
    symbols, ranked, roe, momentum = _universe(70)
    stock = symbols[60]
    # Place both factors between the stocks just above and below the desired rank.
    factor = 1 / (rank - 0.5)
    roe[stock] = RoeResult(stock, factor, None, None, "ok")
    momentum[stock] = factor
    result = select_holdings(ranked, roe, momentum, [stock], HoldSleeveConfig())
    ranks = {candidate.symbol: candidate.rank for candidate in result.candidates}
    assert ranks[stock] == rank
    assert (stock in result.targets) is kept


def test_held_stock_at_size_81_and_unheld_stock_at_size_61_are_outside_ranking():
    symbols, ranked, roe, momentum = _universe(81)
    stock = symbols[80]
    result = select_holdings(ranked, roe, momentum, [stock], HoldSleeveConfig())
    candidates = {candidate.symbol for candidate in result.candidates}
    assert stock not in candidates
    assert stock not in result.targets
    assert stock not in result.exits_off_list
    assert symbols[60] not in candidates


def test_missing_roe_uses_momentum_and_missing_momentum_is_unranked():
    ranked = [("NO_ROE", 30), ("COMPLETE", 20), ("NO_MOMENTUM", 10)]
    roe = {
        "NO_ROE": RoeResult("NO_ROE", None, None, None, "stale"),
        "COMPLETE": RoeResult("COMPLETE", 0.1, None, None, "ok"),
        "NO_MOMENTUM": RoeResult("NO_MOMENTUM", 0.2, None, None, "ok"),
    }
    result = select_holdings(
        ranked, roe, {"NO_ROE": 0.9, "COMPLETE": 0.1}, [], HoldSleeveConfig(),
    )
    assert result.targets == ["NO_ROE", "COMPLETE"]
    assert [candidate.symbol for candidate in result.candidates] == [
        "NO_ROE", "COMPLETE", "NO_MOMENTUM",
    ]
    assert result.candidates[0].rank == 1
    assert result.candidates[0].roe is None
    assert result.candidates[0].flags == ("no_roe",)
    assert result.candidates[-1].rank is None
    assert result.candidates[-1].flags == ("no_momentum",)


def test_held_symbol_absent_from_halal_list_is_off_list_exit():
    symbols, ranked, roe, momentum = _universe(30)
    result = select_holdings(ranked, roe, momentum, ["REMOVED"], HoldSleeveConfig())
    assert result.exits_off_list == ["REMOVED"]
    assert "REMOVED" not in result.targets
    assert result.targets == symbols[:25]


def test_unavailable_list_preserves_holdings_and_short_list_is_not_padded():
    held = ["A", "B"]
    result = select_holdings([], {}, {}, held, HoldSleeveConfig())
    assert result.targets == held
    assert result.targets is not held
    assert result.exits_off_list == []
    assert "halal list unavailable" in result.notes
    symbols, ranked, roe, momentum = _universe(12)
    result = select_holdings(ranked, roe, momentum, [], HoldSleeveConfig())
    assert result.targets == symbols
    assert len(result.targets) == 12


def test_momentum_uses_hand_computed_offsets_and_omits_short_history():
    closes = pd.DataFrame({
        "LONG": [10, 12, 15, 18, 20, 100],
        "SHORT": [None, None, None, 10, 12, 14],
        "LATER": [None, 5, 6, 7, 10, 100],
    })
    original = closes.copy(deep=True)
    result = momentum_12_1(closes, lookback=3, skip=1)
    assert result == {"LONG": pytest.approx(20 / 12 - 1), "LATER": pytest.approx(10 / 5 - 1)}
    assert "SHORT" not in result
    pd.testing.assert_frame_equal(closes, original)


def test_factor_percentiles_match_selection_with_ties_and_missing_factors():
    ranked = [("A", 50), ("B", 40), ("NO_QUALITY", 30), ("NO_TREND", 20), ("INVALID", 10)]
    quality = {
        "A": 0.1, "B": 0.1, "NO_QUALITY": None, "NO_TREND": 0.3, "INVALID": float("nan"),
    }
    trend = {
        "A": 0.2, "B": 0.4, "NO_QUALITY": 0.6, "NO_TREND": None, "INVALID": float("inf"),
    }
    expected_quality = pd.Series({"A": 0.1, "B": 0.1, "NO_TREND": 0.3}).rank(
        method="average", pct=True,
    ).to_dict()
    expected_trend = pd.Series({"A": 0.2, "B": 0.4, "NO_QUALITY": 0.6}).rank(
        method="average", pct=True,
    ).to_dict()
    quality_ranks, trend_ranks = factor_percentiles(quality, trend)
    assert quality_ranks == expected_quality
    assert trend_ranks == expected_trend
    result = select_holdings(
        ranked,
        {symbol: RoeResult(symbol, value, None, None, "ok") for symbol, value in quality.items()},
        {symbol: value for symbol, value in trend.items() if value is not None},
        [], HoldSleeveConfig(),
    )
    scores = {
        symbol: (value + expected_quality[symbol]) / 2 if symbol in expected_quality else value
        for symbol, value in expected_trend.items()
    }
    weights = dict(ranked)
    expected_order = sorted(scores, key=lambda symbol: (-scores[symbol], -weights[symbol], symbol))
    assert result.targets == expected_order
    for candidate in result.candidates:
        assert candidate.rank == (
            expected_order.index(candidate.symbol) + 1 if candidate.symbol in scores else None
        )
        assert candidate.quality_better_than_pct == (
            expected_quality[candidate.symbol] * 100 if candidate.symbol in expected_quality else None
        )
        assert candidate.trend_better_than_pct == (
            expected_trend[candidate.symbol] * 100 if candidate.symbol in expected_trend else None
        )
