"""Decimal comparisons at crypto quantity grids and cash-cent precision."""
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def decimal(value):
    return Decimal(str(value))


def snap_quantity(quantity, increment, *scales):
    """Correct only float-sized noise near a grid point, never ordinary dust.

    The unit-scale floor also covers cancellation such as 1.001 - 1. Floating
    error tolerance is capped at a millionth of one exchange increment.
    """
    value, step = decimal(quantity), decimal(increment)
    nearest = (value / step).to_integral_value(rounding=ROUND_HALF_EVEN) * step
    scale = max(Decimal(1), abs(value), *(abs(decimal(v)) for v in scales))
    tolerance = min(step * Decimal("1e-6"), scale * Decimal("1e-15"))
    return nearest if abs(value - nearest) <= tolerance else value


def quantity_difference(left, right, increment):
    return snap_quantity(snap_quantity(left, increment) - snap_quantity(right, increment),
                         increment, left, right)


def compare_quantity(left, right, increment):
    difference = quantity_difference(left, right, increment)
    return (difference > 0) - (difference < 0)


def floor_quantity(quantity, increment):
    step = decimal(increment)
    return float((snap_quantity(quantity, increment) / step).to_integral_value(
        rounding=ROUND_DOWN) * step)


def floor_money(value):
    return float(decimal(value).quantize(CENT, rounding=ROUND_DOWN))


def buy_reservation(notional, cost_bps):
    return decimal(notional) * (decimal(1) + decimal(cost_bps) / decimal(10000))


def buy_notional(budget, cash, cost_bps, reserved_cash=0):
    """Share the cent-rounded, fee-inclusive cash cap across sizing and execution."""
    available = max(decimal(0), decimal(cash) - decimal(reserved_cash))
    return floor_money(min(decimal(budget), available / buy_reservation(1, cost_bps)))


def money_difference(left, right):
    """Differences below half a cent are zero; half a cent is significant."""
    return (decimal(left) - decimal(right)).quantize(CENT, rounding=ROUND_HALF_UP)
