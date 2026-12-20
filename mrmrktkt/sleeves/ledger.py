"""Persistent, cash-only accounting for independently funded sleeves."""

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import EventRecord, Sleeve, SleeveTransaction
from mrmrktkt.storage.models import SleevePosition as PositionRow

SLEEVE_HOLD = "hold"
SLEEVE_HUNT = "hunt"
SLEEVE_CRYPTO = "crypto"

_SLEEVES = (SLEEVE_HOLD, SLEEVE_HUNT, SLEEVE_CRYPTO)
_CLIENT_ID = re.compile(r"v2-(hold|hunt|crypto)-[A-Za-z0-9-]+-[0-9]+-[A-Za-z0-9-]+")


@dataclass
class SleeveControl:
    """Only an unsaved pause may override the authoritative database state."""
    paused: bool = False
    reason: str = "manual"


def sleeve_control(ledger, sleeve: str) -> SleeveControl:
    """Share immediate pause visibility and write ordering with entry checks."""
    controls = getattr(ledger, "_controls", None)
    if controls is None:
        ledger._controls = controls = {}
    return controls.setdefault(sleeve, SleeveControl())


def _refused(message: str, code: str) -> ValueError:
    error = ValueError(message)
    error.cause_code = "refused"
    error.refusal_code = code
    return error


def sleeve_state_event(sleeve: str, state: str, reason: str, value: float | None = None):
    """Append inside the transaction that changes the account state."""
    detail = {"sleeve": sleeve, "reason": reason}
    if value is not None:
        detail["value"] = value
    return EventRecord(
        source="v2-controls", event_type="sleeve_paused" if state == "paused" else "sleeve_resumed",
        headline=sleeve, content_snippet=json.dumps(detail), acted_on=True,
    )


def make_client_order_id(sleeve: str, symbol: str, run_id: str, seq: int) -> str:
    """Keep ordinary IDs readable; hash oversized or unsafe order identities."""
    if sleeve not in _SLEEVES:
        raise ValueError(f"Unknown sleeve: {sleeve}")
    if not symbol or not run_id or not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ValueError("symbol and run_id must be nonempty; seq must be a nonnegative integer")
    coid = f"v2-{sleeve}-{run_id}-{seq}-{symbol}"
    if len(coid) <= 48 and _CLIENT_ID.fullmatch(coid):
        return coid

    # Hash the original components so sanitising or truncating cannot alias orders.
    digest = sha256(f"{sleeve}\0{run_id}\0{seq}\0{symbol}".encode()).hexdigest()[:16]
    prefix = f"v2-{sleeve}-{digest}-{seq}-"
    room = 48 - len(prefix)
    if room < 1:
        raise ValueError("seq is too long for a 48-character client_order_id")
    safe_symbol = re.sub(r"[^A-Za-z0-9-]", "-", symbol).strip("-") or "symbol"
    return prefix + safe_symbol[:room]


def sleeve_of_client_order_id(coid: str | None) -> str | None:
    if coid is None or len(coid) > 48:
        return None
    match = _CLIENT_ID.fullmatch(coid)
    return match.group(1) if match else None


@dataclass(frozen=True)
class SleevePosition:
    sleeve: str
    symbol: str
    quantity: float
    avg_cost: float


def _nonnegative(value: float, name: str) -> None:
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and nonnegative")


def _roundoff(*values: float) -> float:
    """Allow only a few representable float steps, not a trading quantity tolerance."""
    return 4 * max(math.ulp(value) for value in values)


async def _sleeve(session: AsyncSession, name: str) -> Sleeve:
    row = await session.get(Sleeve, name)
    if row is None:
        raise KeyError(name)
    return row


class SleeveLedger:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def is_initialised(self) -> bool:
        async with self._db.session() as session:
            return (await session.scalar(select(Sleeve.name).limit(1))) is not None

    async def initialise(self, budgets: dict[str, float]) -> None:
        if not budgets or any(not name for name in budgets):
            raise ValueError("At least one named sleeve budget is required")
        for budget in budgets.values():
            _nonnegative(budget, "budget")
        async with self._db.session() as session:
            # Acquire the SQLite write lock before reading, including across instances.
            await session.execute(text("BEGIN IMMEDIATE"))
            if await session.scalar(select(Sleeve.name).limit(1)) is not None:
                raise ValueError("Sleeve ledger is already initialised")
            for name, budget in budgets.items():
                session.add(Sleeve(
                    name=name, budget=budget, cash=budget, state="active",
                    state_reason="", peak_value=budget,
                ))
            await session.commit()

    async def cash(self, sleeve: str) -> float:
        async with self._db.session() as session:
            return (await _sleeve(session, sleeve)).cash

    async def positions(self, sleeve: str) -> list[SleevePosition]:
        async with self._db.session() as session:
            await _sleeve(session, sleeve)
            rows = await session.scalars(
                select(PositionRow).where(PositionRow.sleeve == sleeve).order_by(PositionRow.symbol)
            )
            return [SleevePosition(row.sleeve, row.symbol, row.quantity, row.avg_cost) for row in rows]

    async def snapshot(self, sleeve: str) -> tuple[float, list[SleevePosition]]:
        """Read cash and holdings from the same statement's database snapshot."""
        async with self._db.session() as session:
            rows = (await session.execute(
                select(Sleeve.cash, PositionRow.symbol, PositionRow.quantity, PositionRow.avg_cost)
                .outerjoin(PositionRow, PositionRow.sleeve == Sleeve.name)
                .where(Sleeve.name == sleeve).order_by(PositionRow.symbol)
            )).all()
            if not rows:
                raise KeyError(sleeve)
            return rows[0][0], [SleevePosition(sleeve, symbol, quantity, avg_cost)
                                for _, symbol, quantity, avg_cost in rows if symbol is not None]

    async def record_fill(
        self, sleeve: str, symbol: str, side: str, quantity: float, price: float,
        fees: float, client_order_id: str, at: datetime, *, _ownership_guard=None,
        _quantity_increment=None,
    ) -> None:
        """Book cumulative quantity, average fill price and fees for one broker order.

        Transactions store only incremental fills. Duplicate or older cumulative
        quantities are ignored, including after restarting with a new ledger instance.
        """
        side = side.lower()
        if side not in ("buy", "sell"):
            raise ValueError("side must be buy or sell")
        if not symbol or not client_order_id:
            raise ValueError("symbol and client_order_id must be nonempty")
        for value, name in ((quantity, "quantity"), (price, "price"), (fees, "fees")):
            _nonnegative(value, name)
        if quantity > 0 and price == 0:
            raise ValueError("A filled order must have a positive price")

        async with self._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            if _ownership_guard is not None:
                await _ownership_guard(session)
            account = await _sleeve(session, sleeve)
            previous = (await session.scalars(
                select(SleeveTransaction).where(
                    SleeveTransaction.client_order_id == client_order_id,
                )
            )).all()
            if any((row.sleeve, row.symbol, row.side) != (sleeve, symbol, side) for row in previous):
                raise _refused("client_order_id already belongs to a different order", "reused")
            filled_before = max((row.filled_qty_total for row in previous), default=0.0)
            crypto_grid = sleeve == SLEEVE_CRYPTO and _quantity_increment is not None
            if crypto_grid:
                from mrmrktkt.crypto_swing.amounts import (
                    compare_quantity,
                    money_difference,
                )

            if (compare_quantity(quantity, filled_before, _quantity_increment) <= 0
                    if crypto_grid else quantity <= filled_before):
                return
            stock_sleeve = sleeve in (SLEEVE_HOLD, SLEEVE_HUNT)
            # Stock quantities arrive as decimal shares; preserve them across fills so
            # binary subtraction/addition cannot create an unsellable microshare.
            delta_qty = (float(Decimal(str(quantity)) - Decimal(str(filled_before)))
                         if stock_sleeve else quantity - filled_before)
            notional = quantity * price - math.fsum(row.quantity * row.price for row in previous)
            delta_fees = fees - math.fsum(row.fees for row in previous)
            negligible_fee = (money_difference(delta_fees, 0) == 0 if crypto_grid else
                              delta_fees >= -_roundoff(fees, *(row.fees for row in previous)))
            if delta_fees < 0 and negligible_fee:
                delta_fees = 0.0
            _nonnegative(notional, "incremental fill notional")
            _nonnegative(delta_fees, "incremental fees")
            if notional == 0:
                raise ValueError("An incremental fill must have a positive price")
            incremental_price = notional / delta_qty
            _nonnegative(incremental_price, "incremental fill price")
            position = await session.get(PositionRow, (sleeve, symbol))
            held = position.quantity if position is not None else 0.0

            if side == "buy":
                new_cash = account.cash - notional - delta_fees
                cash_shortfall = (money_difference(new_cash, 0) < 0 if crypto_grid else
                                  new_cash < -0.01 - _roundoff(account.cash, notional, delta_fees))
                if cash_shortfall:
                    raise _refused("Buy exceeds sleeve cash", "cash")
                new_quantity = (float(Decimal(str(held)) + Decimal(str(delta_qty)))
                                if stock_sleeve else held + delta_qty)
                old_cost = held * position.avg_cost if position is not None else 0.0
                avg_cost = (old_cost + notional) / new_quantity
                if not all(math.isfinite(value) for value in (new_cash, new_quantity, avg_cost)):
                    raise ValueError("Fill exceeds finite ledger values")
                if position is None:
                    session.add(PositionRow(
                        sleeve=sleeve, symbol=symbol, quantity=new_quantity, avg_cost=avg_cost,
                    ))
                else:
                    position.quantity = new_quantity
                    position.avg_cost = avg_cost
            else:
                full_exit = position is not None and (
                    compare_quantity(delta_qty, held, _quantity_increment) == 0 if crypto_grid else
                    abs(delta_qty - held) <= _roundoff(quantity, filled_before, held))
                if delta_qty > held and not full_exit:
                    raise _refused("Sell exceeds sleeve holding", "shares")
                new_cash = account.cash + notional - delta_fees
                if not math.isfinite(new_cash):
                    raise ValueError("Fill exceeds finite ledger values")
                if full_exit:
                    await session.delete(position)
                else:
                    position.quantity = (float(Decimal(str(held)) - Decimal(str(delta_qty)))
                                         if stock_sleeve else held - delta_qty)

            account.cash = new_cash
            session.add(SleeveTransaction(
                sleeve=sleeve, symbol=symbol, side=side, quantity=delta_qty,
                price=incremental_price, fees=delta_fees,
                client_order_id=client_order_id, filled_qty_total=quantity, at=at, note="",
            ))
            await session.commit()

    async def set_quantity(self, sleeve: str, symbol: str, quantity: float, reason: str) -> None:
        """Reconcile a split without moving cash or changing the total cost basis."""
        _nonnegative(quantity, "quantity")
        async with self._db.session() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            await _sleeve(session, sleeve)
            position = await session.get(PositionRow, (sleeve, symbol))
            if position is None:
                if quantity == 0:
                    return
                raise KeyError(symbol)
            old_quantity = position.quantity
            if old_quantity == quantity:
                return
            avg_cost = position.avg_cost * old_quantity / quantity if quantity else 0.0
            _nonnegative(avg_cost, "adjusted average cost")
            if quantity == 0:
                await session.delete(position)
            else:
                position.quantity = quantity
                position.avg_cost = avg_cost
            session.add(SleeveTransaction(
                sleeve=sleeve, symbol=symbol, side="adjustment", quantity=quantity - old_quantity,
                price=avg_cost, fees=0.0, client_order_id=None, filled_qty_total=quantity,
                at=datetime.now(UTC), note=reason,
            ))
            await session.commit()

    async def value(self, sleeve: str, prices: dict[str, float]) -> float:
        async with self._db.session() as session:
            # Read cash and holdings in one statement to avoid mixing fill snapshots.
            rows = (await session.execute(
                select(Sleeve.cash, PositionRow.symbol, PositionRow.quantity)
                .outerjoin(PositionRow, PositionRow.sleeve == Sleeve.name)
                .where(Sleeve.name == sleeve)
            )).all()
            if not rows:
                raise KeyError(sleeve)
            market_values = []
            for _, symbol, quantity in rows:
                if symbol is not None:
                    price = prices[symbol]
                    _nonnegative(price, f"price for {symbol}")
                    market_values.append(quantity * price)
            return rows[0][0] + math.fsum(market_values)

    async def state(self, sleeve: str) -> str:
        control = sleeve_control(self, sleeve)
        if control.paused:
            return "paused"
        async with self._db.session() as session:
            account = await _sleeve(session, sleeve)
            return "paused" if control.paused else account.state

    async def set_state(self, sleeve: str, state: str, reason: str) -> None:
        if state not in ("active", "paused"):
            raise ValueError("state must be active or paused")
        from mrmrktkt.dashboard.controls import TradingControl

        writer = getattr(self, "trading_control", None)
        if writer is None:
            writer = TradingControl(ledger=self)
        if state == "active":
            await writer.start()
        result = await writer.wait(writer.request(
            sleeve, state == "paused", reason=reason, _rebase=False,
        ))
        if result.get("failed"):
            raise ValueError(result["detail"])
