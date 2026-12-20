"""Read-only check: python -m mrmrktkt.crypto_swing.alpaca_check."""
from __future__ import annotations

import os


def main():
    key = os.environ.get("MRMRKTKT_ALPACA_CRYPTO_KEY", "").strip()
    secret = os.environ.get("MRMRKTKT_ALPACA_CRYPTO_SECRET", "").strip()
    if not key or not secret:
        print("Crypto paper account keys are missing.")
        return 1
    try:
        from alpaca.data.historical.crypto import CryptoHistoricalDataClient
        from alpaca.data.requests import CryptoLatestQuoteRequest
        from alpaca.trading.client import TradingClient
        from alpaca.trading.enums import AssetClass, AssetStatus, QueryOrderStatus
        from alpaca.trading.requests import GetAssetsRequest, GetOrdersRequest

        client = TradingClient(key, secret, paper=True)
        account = client.get_account()
        assets = client.get_all_assets(GetAssetsRequest(asset_class=AssetClass.CRYPTO,
                                                         status=AssetStatus.ACTIVE))
        offered = [a for a in assets if a.tradable and a.symbol.endswith("/USD")]
        positions = client.get_all_positions()
        orders = client.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=500))
        quotes = CryptoHistoricalDataClient(key, secret).get_crypto_latest_quote(
            CryptoLatestQuoteRequest(symbol_or_symbols="BTC/USD"))
        quote = quotes["BTC/USD"]
        print(f"Paper account: status={getattr(account.status, 'value', account.status)}, cash={account.cash}")
        print(f"Tradable USD crypto assets: {len(offered)}")
        print(f"Positions: {len(positions)}")
        for p in positions:
            print(f"  {p.symbol}: quantity={p.qty}")
        print(f"Open orders: {len(orders)}")
        for order in orders:
            print(f"  {order.symbol}: {getattr(order.side, 'value', order.side)}, "
                  f"quantity={order.qty}, filled={order.filled_qty}, "
                  f"status={getattr(order.status, 'value', order.status)}")
        print(f"BTC/USD latest quote: bid={quote.bid_price}, ask={quote.ask_price}, time={quote.timestamp}")
        return 0
    except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
        # SDK errors may include request details: never echo credentials or raw errors.
        print("Crypto paper account check failed. Check the keys and account access.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
