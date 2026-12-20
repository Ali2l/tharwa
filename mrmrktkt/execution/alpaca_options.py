"""Alpaca options broker implementation.

Implements the Broker protocol for Alpaca Options Trading API.
Handles single-leg options orders (calls, puts, covered calls, protective puts).
Uses a separate Alpaca account dedicated to options trading.

REST calls wrapped in asyncio.to_thread() for async compatibility.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone, timedelta
from typing import AsyncIterator

from mrmrktkt.data.base import Quote
from mrmrktkt.execution.base import (
    AccountInfo, Order, OrderResult, OrderStatus, OrderType, PositionInfo,
)
from mrmrktkt.strategy.signals import Action, Instrument

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 15.0

# Options instruments that this broker handles
OPTIONS_INSTRUMENTS = {
    Instrument.CALL, Instrument.PUT, Instrument.COVERED_CALL,
    Instrument.CASH_SECURED_PUT, Instrument.SPREAD, Instrument.IRON_CONDOR,
    Instrument.STRADDLE, Instrument.STRANGLE,
}


def _map_alpaca_status(status_str: str) -> OrderStatus:
    """Map Alpaca order status string to internal OrderStatus."""
    mapping = {
        "new": OrderStatus.SUBMITTED,
        "partially_filled": OrderStatus.PARTIALLY_FILLED,
        "filled": OrderStatus.FILLED,
        "done_for_day": OrderStatus.FILLED,
        "canceled": OrderStatus.CANCELLED,
        "expired": OrderStatus.CANCELLED,
        "replaced": OrderStatus.CANCELLED,
        "pending_cancel": OrderStatus.SUBMITTED,
        "pending_replace": OrderStatus.SUBMITTED,
        "pending_new": OrderStatus.PENDING,
        "accepted": OrderStatus.SUBMITTED,
        "accepted_without_timestamp": OrderStatus.SUBMITTED,
        "stopped": OrderStatus.FILLED,
        "rejected": OrderStatus.REJECTED,
        "suspended": OrderStatus.REJECTED,
        "calculated": OrderStatus.SUBMITTED,
        "held": OrderStatus.SUBMITTED,
    }
    return mapping.get(status_str, OrderStatus.SUBMITTED)


class AlpacaOptionsBroker:
    """Alpaca broker for options trading.

    Implements the Broker protocol for single-leg options orders.
    Uses a separate Alpaca account dedicated to options paper trading.
    """

    def __init__(self, api_key: str, api_secret: str, paper: bool = True) -> None:
        try:
            from alpaca.trading.client import TradingClient
        except ImportError:
            raise ImportError(
                "alpaca-py is required for AlpacaOptionsBroker. "
                "Install with: pip install alpaca-py"
            )

        self._client = TradingClient(
            api_key=api_key, secret_key=api_secret, paper=paper,
        )
        self._paper = paper
        self._connected = False

        # Bidirectional order ID mapping (same pattern as AlpacaBroker)
        self._order_id_map: dict[str, str] = {}
        self._alpaca_to_str: dict[str, str] = {}

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        """Verify connectivity by fetching account info."""
        try:
            await asyncio.wait_for(
                asyncio.to_thread(self._client.get_account),
                timeout=_DEFAULT_TIMEOUT,
            )
            self._connected = True
            logger.info("AlpacaOptionsBroker connected (paper=%s)", self._paper)
        except Exception:
            self._connected = False
            raise

    async def disconnect(self) -> None:
        self._connected = False
        logger.info("AlpacaOptionsBroker disconnected")

    async def get_account(self) -> AccountInfo:
        """Get account info from the options trading account."""
        acct = await asyncio.wait_for(
            asyncio.to_thread(self._client.get_account),
            timeout=_DEFAULT_TIMEOUT,
        )
        return AccountInfo(
            account_id=str(acct.id),
            buying_power=float(acct.buying_power),
            net_liquidation=float(acct.equity),
            cash_balance=float(acct.cash),
            unrealized_pnl=float(getattr(acct, "unrealized_pl", 0) or 0),
            realized_pnl=float(getattr(acct, "realized_pl", 0) or 0),
        )

    async def get_positions(self) -> list[PositionInfo]:
        """Get all positions from the options account."""
        positions = await asyncio.wait_for(
            asyncio.to_thread(self._client.get_all_positions),
            timeout=_DEFAULT_TIMEOUT,
        )
        result = []
        for pos in positions:
            # Determine instrument type from asset class
            asset_class = getattr(pos, "asset_class", "us_option")
            if asset_class == "us_option":
                # Parse OCC symbol to determine call vs put
                sym = str(pos.symbol)
                instrument = self._instrument_from_occ(sym)
            else:
                instrument = Instrument.STOCK

            result.append(PositionInfo(
                symbol=str(pos.symbol),
                instrument=instrument,
                quantity=float(pos.qty),
                avg_cost=float(pos.avg_entry_price),
                market_value=float(pos.market_value),
                unrealized_pnl=float(pos.unrealized_pl),
            ))
        return result

    async def place_order(self, order: Order) -> OrderResult:
        """Place a single-leg options order.

        The order.symbol must be an OCC contract symbol (e.g., AAPL260417C00200000).
        No bracket orders (SL/TP) for options — Alpaca doesn't support them.
        """
        our_id = f"OPTS-{uuid.uuid4().hex[:12]}"

        try:
            from alpaca.trading.requests import MarketOrderRequest, LimitOrderRequest
            from alpaca.trading.enums import OrderSide, TimeInForce

            side = OrderSide.BUY if order.action == Action.BUY else OrderSide.SELL
            qty = int(order.quantity)  # Options must be whole contracts
            if qty < 1:
                return OrderResult(
                    order_id=our_id,
                    status=OrderStatus.REJECTED,
                    message="Options quantity must be >= 1 contract",
                )

            # Build order request — no bracket orders for options
            if order.order_type == OrderType.LIMIT and order.limit_price:
                request = LimitOrderRequest(
                    symbol=order.symbol,
                    qty=qty,
                    side=side,
                    limit_price=round(order.limit_price, 2),
                    time_in_force=TimeInForce.DAY,
                )
            else:
                request = MarketOrderRequest(
                    symbol=order.symbol,
                    qty=qty,
                    side=side,
                    time_in_force=TimeInForce.DAY,
                )

            alpaca_order = await asyncio.wait_for(
                asyncio.to_thread(self._client.submit_order, request),
                timeout=_DEFAULT_TIMEOUT,
            )

            alpaca_id = str(alpaca_order.id)
            self._order_id_map[our_id] = alpaca_id
            self._alpaca_to_str[alpaca_id] = our_id

            status_str = str(getattr(alpaca_order, "status", "new"))
            status = _map_alpaca_status(status_str)

            filled_qty = float(alpaca_order.filled_qty or 0)
            filled_price = float(alpaca_order.filled_avg_price or 0)

            logger.info(
                "Options order placed: %s %s %d x %s → %s (ID: %s → %s)",
                order.action.value, order.symbol, qty,
                order.order_type.value, status_str, our_id, alpaca_id,
            )

            return OrderResult(
                order_id=our_id,
                status=status,
                filled_quantity=filled_qty,
                filled_price=filled_price,
            )

        except Exception as exc:
            logger.error("Options order failed: %s", exc)
            return OrderResult(
                order_id=our_id,
                status=OrderStatus.REJECTED,
                message=str(exc),
            )

    async def cancel_order(self, order_id: str) -> None:
        """Cancel an options order."""
        alpaca_id = self._order_id_map.get(order_id)
        if not alpaca_id:
            logger.warning("Cannot cancel unknown order %s", order_id)
            return

        try:
            await asyncio.wait_for(
                asyncio.to_thread(self._client.cancel_order_by_id, alpaca_id),
                timeout=_DEFAULT_TIMEOUT,
            )
            logger.info("Cancelled options order %s (alpaca: %s)", order_id, alpaca_id)
        except Exception:
            logger.warning("Failed to cancel options order %s", order_id, exc_info=True)

    async def modify_order(self, order_id: str, changes: dict) -> OrderResult:
        """Modify an options order (replace with new parameters)."""
        alpaca_id = self._order_id_map.get(order_id)
        if not alpaca_id:
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message=f"Unknown order ID: {order_id}",
            )

        try:
            from alpaca.trading.requests import ReplaceOrderRequest

            replace_req = ReplaceOrderRequest()
            if "quantity" in changes:
                replace_req.qty = int(changes["quantity"])
            if "limit_price" in changes:
                replace_req.limit_price = round(changes["limit_price"], 2)

            new_order = await asyncio.wait_for(
                asyncio.to_thread(
                    self._client.replace_order_by_id, alpaca_id, replace_req
                ),
                timeout=_DEFAULT_TIMEOUT,
            )

            new_alpaca_id = str(new_order.id)
            # Update mapping: Alpaca issues new ID for replaced orders
            self._alpaca_to_str.pop(alpaca_id, None)
            self._order_id_map[order_id] = new_alpaca_id
            self._alpaca_to_str[new_alpaca_id] = order_id

            status_str = str(getattr(new_order, "status", "new"))
            return OrderResult(
                order_id=order_id,
                status=_map_alpaca_status(status_str),
                filled_quantity=float(new_order.filled_qty or 0),
                filled_price=float(new_order.filled_avg_price or 0),
            )
        except Exception as exc:
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message=str(exc),
            )

    async def stream_prices(self, symbols: list[str]) -> AsyncIterator[Quote]:
        """Not implemented for options broker."""
        return
        yield  # make this an async generator

    async def get_order_by_id(self, order_id: str) -> OrderResult | None:
        """Get order status by internal ID. Used for fill polling."""
        alpaca_id = self._order_id_map.get(order_id)
        if not alpaca_id:
            return None

        try:
            order = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_order_by_id, alpaca_id),
                timeout=_DEFAULT_TIMEOUT,
            )

            status_str = str(getattr(order, "status", "new"))
            return OrderResult(
                order_id=order_id,
                status=_map_alpaca_status(status_str),
                filled_quantity=float(order.filled_qty or 0),
                filled_price=float(order.filled_avg_price or 0),
            )
        except Exception:
            logger.debug("Failed to get order %s", order_id, exc_info=True)
            return None

    def get_pending_orders(self) -> list[Order]:
        """Get pending options orders (sync, for dashboard)."""
        try:
            from alpaca.trading.enums import QueryOrderStatus
            orders = self._client.get_orders(
                filter=QueryOrderStatus.OPEN,
            )
            result = []
            for o in orders:
                sym = str(o.symbol)
                instrument = self._instrument_from_occ(sym)
                action = Action.BUY if str(o.side) == "buy" else Action.SELL
                result.append(Order(
                    symbol=sym,
                    action=action,
                    instrument=instrument,
                    order_type=OrderType.MARKET,
                    quantity=float(o.qty or 0),
                ))
            return result
        except Exception:
            logger.debug("Failed to get pending options orders", exc_info=True)
            return []

    async def find_contract(
        self,
        underlying: str,
        contract_type: str,
        target_dte: int,
        strike: float,
    ) -> str | None:
        """Find the best options contract matching criteria.

        Args:
            underlying: Stock symbol (e.g., "AAPL")
            contract_type: "call" or "put"
            target_dte: Target days to expiration
            strike: Target strike price (ATM = current price)

        Returns:
            OCC contract symbol string, or None if no suitable contract found.
        """
        try:
            from alpaca.trading.requests import GetOptionContractsRequest
            from alpaca.trading.enums import AssetStatus, ContractType

            # Target expiration window: target_dte ± 7 days
            now = datetime.now(timezone.utc)
            min_exp = now + timedelta(days=max(1, target_dte - 7))
            max_exp = now + timedelta(days=target_dte + 7)

            ct = ContractType.CALL if contract_type.lower() == "call" else ContractType.PUT

            req = GetOptionContractsRequest(
                underlying_symbols=[underlying],
                status=AssetStatus.ACTIVE,
                expiration_date_gte=min_exp.strftime("%Y-%m-%d"),
                expiration_date_lte=max_exp.strftime("%Y-%m-%d"),
                type=ct,
                limit=100,
            )

            contracts = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_option_contracts, req),
                timeout=_DEFAULT_TIMEOUT,
            )

            if not contracts or not hasattr(contracts, "option_contracts"):
                return None

            contract_list = contracts.option_contracts
            if not contract_list:
                return None

            # Find contract with strike nearest to target
            best = None
            best_dist = float("inf")
            for c in contract_list:
                c_strike = float(c.strike_price)
                dist = abs(c_strike - strike)
                if dist < best_dist:
                    best_dist = dist
                    best = c

            if best:
                symbol = str(best.symbol)
                logger.info(
                    "Found options contract: %s (strike=%.2f, exp=%s) for %s target_dte=%d",
                    symbol, float(best.strike_price),
                    best.expiration_date, underlying, target_dte,
                )
                return symbol

            return None

        except Exception:
            logger.debug(
                "Failed to find contract for %s %s dte=%d strike=%.2f",
                underlying, contract_type, target_dte, strike,
                exc_info=True,
            )
            return None

    @staticmethod
    def _instrument_from_occ(occ_symbol: str) -> Instrument:
        """Determine Instrument type from OCC symbol."""
        try:
            if len(occ_symbol) >= 15:
                type_char = occ_symbol[-15 + 6]  # The C/P character
                if type_char == "C":
                    return Instrument.CALL
                elif type_char == "P":
                    return Instrument.PUT
        except (IndexError, ValueError):
            pass
        return Instrument.CALL  # default
