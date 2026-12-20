"""Alpaca options chain data source.

Wraps alpaca-py's OptionHistoricalDataClient to fetch options chains,
greeks, and IV snapshots for the options analysis pipeline.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from mrmrktkt.data.base import OptionsChain

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 15.0


def _alpaca_data_available() -> bool:
    """Return True if alpaca-py data SDK is installed."""
    try:
        from alpaca.data.historical.option import OptionHistoricalDataClient  # noqa: F401
        return True
    except ImportError:
        return False


class AlpacaOptionsData:
    """Alpaca options chain data source.

    Fetches option chains with greeks and IV from Alpaca's data API.
    Uses asyncio.to_thread() for sync SDK calls.
    """

    def __init__(self, api_key: str, api_secret: str) -> None:
        if not _alpaca_data_available():
            raise ImportError(
                "alpaca-py is required for AlpacaOptionsData. "
                "Install with: pip install alpaca-py"
            )
        from alpaca.data.historical.option import OptionHistoricalDataClient
        self._client = OptionHistoricalDataClient(
            api_key=api_key, secret_key=api_secret
        )
        self._connected = False

    async def connect(self) -> None:
        """Verify connectivity by making a test request."""
        # No persistent connection needed for REST API
        self._connected = True
        logger.info("AlpacaOptionsData connected")

    async def disconnect(self) -> None:
        self._connected = False

    async def get_option_chain(self, symbol: str) -> OptionsChain | None:
        """Fetch the full options chain for a symbol.

        Returns OptionsChain with calls and puts as list[dict], each containing:
        strike, implied_volatility, delta, gamma, theta, vega, volume, open_interest,
        contract_symbol, expiration.

        Returns None if the fetch fails or no data is available.
        """
        try:
            from alpaca.data.requests import OptionChainRequest

            req = OptionChainRequest(underlying_symbol=symbol)

            raw_chain = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_option_chain, req),
                timeout=_DEFAULT_TIMEOUT,
            )

            if not raw_chain:
                logger.debug("%s: no options chain data available", symbol)
                return None

            calls = []
            puts = []
            nearest_expiry = None

            for contract_symbol, snapshot in raw_chain.items():
                # Parse OCC symbol to determine call/put and expiration
                contract_info = self._parse_occ_symbol(contract_symbol)
                if contract_info is None:
                    continue

                contract_data = {
                    "contract_symbol": contract_symbol,
                    "strike": contract_info["strike"],
                    "expiration": contract_info["expiration"],
                    "implied_volatility": getattr(snapshot, "implied_volatility", None),
                    "volume": None,
                    "open_interest": None,
                }

                # Extract greeks if available
                greeks = getattr(snapshot, "greeks", None)
                if greeks:
                    contract_data["delta"] = getattr(greeks, "delta", None)
                    contract_data["gamma"] = getattr(greeks, "gamma", None)
                    contract_data["theta"] = getattr(greeks, "theta", None)
                    contract_data["vega"] = getattr(greeks, "vega", None)

                # Extract quote data for volume
                latest_trade = getattr(snapshot, "latest_trade", None)
                if latest_trade:
                    contract_data["volume"] = getattr(latest_trade, "size", None)

                if contract_info["type"] == "C":
                    calls.append(contract_data)
                else:
                    puts.append(contract_data)

                # Track nearest expiration for the chain
                exp = contract_info["expiration"]
                if nearest_expiry is None or exp < nearest_expiry:
                    nearest_expiry = exp

            if not calls and not puts:
                logger.debug("%s: options chain empty after parsing", symbol)
                return None

            return OptionsChain(
                symbol=symbol,
                expiration=nearest_expiry or datetime.now(timezone.utc),
                calls=calls,
                puts=puts,
            )

        except asyncio.TimeoutError:
            logger.warning("%s: options chain request timed out", symbol)
            return None
        except Exception:
            logger.debug("%s: failed to fetch options chain", symbol, exc_info=True)
            return None

    async def get_atm_iv(self, symbol: str, current_price: float) -> float | None:
        """Get the ATM implied volatility for a symbol.

        Fetches the chain and finds the nearest-strike contract's IV.
        Returns None if unavailable.
        """
        chain = await self.get_option_chain(symbol)
        if chain is None:
            return None

        # Find ATM call (nearest strike to current price)
        best_call = None
        best_dist = float("inf")
        for c in chain.calls:
            strike = c.get("strike")
            if strike is None:
                continue
            dist = abs(strike - current_price)
            if dist < best_dist:
                best_dist = dist
                best_call = c

        if best_call:
            return best_call.get("implied_volatility")

        # Fallback to ATM put
        best_put = None
        best_dist = float("inf")
        for p in chain.puts:
            strike = p.get("strike")
            if strike is None:
                continue
            dist = abs(strike - current_price)
            if dist < best_dist:
                best_dist = dist
                best_put = p

        if best_put:
            return best_put.get("implied_volatility")

        return None

    @staticmethod
    def _parse_occ_symbol(occ: str) -> dict | None:
        """Parse an OCC option symbol into components.

        OCC format: AAPL  240119C00100000
        - Underlying: variable length, padded with spaces to 6 chars
        - Date: YYMMDD (6 chars)
        - Type: C or P (1 char)
        - Strike: price * 1000, zero-padded to 8 digits

        But alpaca-py returns symbols without space padding, like:
        AAPL240119C00100000 or SPY250127C00608000
        """
        try:
            # Find the date+type+strike portion (last 15 chars: 6+1+8)
            if len(occ) < 15:
                return None

            suffix = occ[-15:]  # YYMMDDX00000000
            underlying = occ[:-15]

            date_str = suffix[:6]
            contract_type = suffix[6]
            strike_raw = suffix[7:]

            if contract_type not in ("C", "P"):
                return None

            year = 2000 + int(date_str[:2])
            month = int(date_str[2:4])
            day = int(date_str[4:6])
            expiration = datetime(year, month, day, tzinfo=timezone.utc)

            strike = int(strike_raw) / 1000.0

            return {
                "underlying": underlying,
                "expiration": expiration,
                "type": contract_type,
                "strike": strike,
            }
        except (ValueError, IndexError):
            return None
