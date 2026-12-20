"""Sleeve accounting uses the real database with isolated temporary SQLite files."""

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from mrmrktkt.sleeves.ledger import (
    SLEEVE_CRYPTO,
    SLEEVE_HOLD,
    SLEEVE_HUNT,
    SleeveLedger,
    SleevePosition,
    make_client_order_id,
    sleeve_of_client_order_id,
)
from mrmrktkt.storage.database import Database


@pytest.fixture
async def ledger(tmp_path: Path):
    db = Database(tmp_path / "sleeves.db")
    await db.initialize()
    try:
        yield SleeveLedger(db)
    finally:
        await db.close()


async def test_initialise_allocates_budgets_once(ledger: SleeveLedger):
    budgets = {SLEEVE_HOLD: 60_000.0, SLEEVE_HUNT: 25_000.0, SLEEVE_CRYPTO: 15_000.0}
    assert not await ledger.is_initialised()
    await ledger.initialise(budgets)
    assert await ledger.is_initialised()
    for sleeve, budget in budgets.items():
        assert await ledger.cash(sleeve) == budget
    with pytest.raises(ValueError, match="already initialised"):
        await ledger.initialise(budgets)


async def test_buy_and_sell_update_cash_quantity_and_average_cost(ledger: SleeveLedger):
    await ledger.initialise({SLEEVE_HOLD: 60_000.0})
    at = datetime.now(UTC)
    await ledger.record_fill(SLEEVE_HOLD, "AAPL", "buy", 10, 100, 1, "buy-1", at)
    assert await ledger.cash(SLEEVE_HOLD) == 58_999.0
    assert await ledger.positions(SLEEVE_HOLD) == [SleevePosition(SLEEVE_HOLD, "AAPL", 10, 100)]

    await ledger.record_fill(SLEEVE_HOLD, "AAPL", "sell", 4, 110, 0, "sell-1", at)
    assert await ledger.cash(SLEEVE_HOLD) == 59_439.0
    assert await ledger.positions(SLEEVE_HOLD) == [SleevePosition(SLEEVE_HOLD, "AAPL", 6, 100)]


async def test_duplicate_fill_is_applied_once_and_limits_are_enforced(ledger: SleeveLedger):
    await ledger.initialise({SLEEVE_HOLD: 1_000.0})
    at = datetime.now(UTC)
    for _ in range(2):
        await ledger.record_fill(SLEEVE_HOLD, "AAPL", "buy", 2, 100, 1, "buy-1", at)
    assert await ledger.cash(SLEEVE_HOLD) == 799.0
    expected = [SleevePosition(SLEEVE_HOLD, "AAPL", 2, 100)]
    assert await ledger.positions(SLEEVE_HOLD) == expected

    with pytest.raises(ValueError, match="holding"):
        await ledger.record_fill(SLEEVE_HOLD, "AAPL", "sell", 3, 100, 0, "sell-1", at)
    with pytest.raises(ValueError, match="cash"):
        await ledger.record_fill(SLEEVE_HOLD, "MSFT", "buy", 8, 100, 0, "buy-2", at)
    assert await ledger.cash(SLEEVE_HOLD) == 799.0
    assert await ledger.positions(SLEEVE_HOLD) == expected


async def test_value_includes_cash_and_requires_all_held_prices(ledger: SleeveLedger):
    await ledger.initialise({SLEEVE_HOLD: 1_000.0})
    await ledger.record_fill(
        SLEEVE_HOLD, "AAPL", "buy", 2, 100, 1, "buy-1", datetime.now(UTC),
    )
    assert await ledger.value(SLEEVE_HOLD, {"AAPL": 110.0}) == 1_019.0
    with pytest.raises(KeyError, match="AAPL"):
        await ledger.value(SLEEVE_HOLD, {})


def test_client_order_id_round_trip_length_and_legacy_ids():
    for sleeve in (SLEEVE_HOLD, SLEEVE_HUNT, SLEEVE_CRYPTO):
        assert make_client_order_id(sleeve, "AAPL", "run1", 2) == f"v2-{sleeve}-run1-2-AAPL"
        for symbol, run_id in (("AAPL", "run1"), ("BRK.B/unsafe", "long/run: " * 20)):
            coid = make_client_order_id(sleeve, symbol, run_id, 2)
            assert sleeve_of_client_order_id(coid) == sleeve
            assert len(coid) <= 48
            assert re.fullmatch(r"[A-Za-z0-9-]+", coid)
            assert make_client_order_id(sleeve, symbol, run_id, 2) == coid
            assert make_client_order_id(sleeve, symbol, run_id + "different", 2) != coid
    assert sleeve_of_client_order_id(None) is None
    assert sleeve_of_client_order_id(str(uuid4())) is None
