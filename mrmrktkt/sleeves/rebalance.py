"""Pure, cash-limited rebalance planning with optional fractional buys."""

from collections.abc import Collection
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from math import floor, fsum, isfinite, nextafter

from mrmrktkt.core.config import HoldSleeveConfig


@dataclass(frozen=True)
class PlannedOrder:
    symbol: str
    side: str
    quantity: float
    est_price: float
    reason: str


def round_quantity_down(quantity: float, fractional: bool) -> float:
    """Floor share quantities without losing a microshare to binary multiplication."""
    if fractional:
        return float(Decimal(str(quantity)).quantize(Decimal("0.000001"), rounding=ROUND_DOWN))
    return float(floor(quantity))


def plan_rebalance(
    positions: dict[str, float],
    targets: list[str],
    prices: dict[str, float],
    cash: float,
    cfg: HoldSleeveConfig,
    slots: int | None = None,
    cash_buffer_pct: float = 1.0,
    off_list: Collection[str] = (),
    fractionable: Collection[str] = (),
) -> list[PlannedOrder]:
    """Estimate sells before buys, preserving exact quantities for full exits."""
    target_symbols = list(dict.fromkeys(targets))
    for symbol in positions.keys() | set(target_symbols):
        price = prices.get(symbol)
        if price is None or not isfinite(price) or price <= 0:
            raise ValueError(f"Missing or invalid price for {symbol}")
    if not isfinite(cash) or cash < 0:
        raise ValueError("cash must be finite and nonnegative")
    if any(not isfinite(qty) or qty < 0 for qty in positions.values()):
        raise ValueError("positions must have finite nonnegative quantities")
    slot_count = cfg.holdings if slots is None else slots
    if slot_count <= 0 or not isfinite(cash_buffer_pct) or not 0 <= cash_buffer_pct <= 100:
        raise ValueError("slots must be positive and cash buffer must be between 0 and 100")

    sleeve_value = cash + fsum(qty * prices[symbol] for symbol, qty in positions.items())
    target_value = sleeve_value * (1 - cash_buffer_pct / 100) / slot_count
    target_set = set(target_symbols)
    off_list_set = set(off_list)
    fractionable_set = set(fractionable)
    sells = []
    buys = []
    for symbol, qty in positions.items():
        price = prices[symbol]
        value = qty * price
        if symbol not in target_set:
            quantity = float(qty)
            reason = "exit_off_list" if symbol in off_list_set else "exit_dropped"
        elif value > cfg.drift_high * target_value:
            fractional = symbol in fractionable_set
            quantity = min(round_quantity_down(qty, fractional),
                           round_quantity_down((value - target_value) / price, fractional))
            reason = "trim"
        else:
            continue
        if quantity > 0:
            sells.append(PlannedOrder(symbol, "sell", quantity, price, reason))

    for symbol in target_symbols:
        price = prices[symbol]
        qty = positions.get(symbol, 0)
        value = qty * price
        fractional = symbol in fractionable_set
        if qty == 0:
            quantity = round_quantity_down(target_value / price, fractional)
            reason = "new"
        elif value < cfg.drift_low * target_value:
            quantity = round_quantity_down((target_value - value) / price, fractional)
            reason = "top_up"
        else:
            continue
        if quantity > 0 and (not fractional or quantity * price >= 1):
            buys.append(PlannedOrder(symbol, "buy", quantity, price, reason))

    available = cash + fsum(order.quantity * order.est_price for order in sells)
    cost = fsum(order.quantity * order.est_price for order in buys)
    if cost > available:
        factor = available / cost
        quantities = [round_quantity_down(order.quantity * factor,
                                          order.symbol in fractionable_set) for order in buys]
        while fsum(qty * order.est_price for qty, order in zip(quantities, buys)) > available:
            factor = nextafter(factor, 0)
            quantities = [round_quantity_down(order.quantity * factor,
                                              order.symbol in fractionable_set) for order in buys]
        buys = [
            PlannedOrder(order.symbol, order.side, qty, order.est_price, order.reason)
            for order, qty in zip(buys, quantities)
            if qty > 0 and (order.symbol not in fractionable_set or qty * order.est_price >= 1)
        ]
    return sells + buys
