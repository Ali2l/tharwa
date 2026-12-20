"""Shared distinction between recorded crypto balances and strategy holdings."""
from mrmrktkt.crypto_swing.amounts import compare_quantity


def is_dust(symbol, quantity, *, mode, assets):
    """Only a known Alpaca minimum can exclude a positive recorded balance."""
    if mode != "alpaca_paper" or quantity is None:
        return False
    asset = (assets or {}).get(symbol)
    return (asset is not None and quantity > 0
            and compare_quantity(quantity, asset.min_order_size, asset.min_trade_increment) < 0)
