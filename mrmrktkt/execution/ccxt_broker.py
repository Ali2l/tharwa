"""Crypto broker implementation using ccxt async API.

Implements the Broker protocol for crypto exchanges via ccxt. Defaults
to Binance testnet (sandbox mode) for paper trading crypto pairs.

All balances and positions are denominated against a configurable quote
currency (default USDT). Bracket orders (SL + TP) are placed as separate
child orders after the primary fill, with IDs tracked for cancellation.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any, AsyncIterator

import ccxt.async_support as ccxt_async

from mrmrktkt.data.base import Quote
from mrmrktkt.execution.base import (
    AccountInfo,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
    PositionInfo,
)
from mrmrktkt.strategy.signals import Action, Instrument

logger = logging.getLogger(__name__)


def _map_ccxt_status(ccxt_status: str) -> OrderStatus:
    """Map a ccxt order status string to the internal OrderStatus enum."""
    mapping: dict[str, OrderStatus] = {
        "open": OrderStatus.SUBMITTED,
        "closed": OrderStatus.FILLED,
        "canceled": OrderStatus.CANCELLED,
        "cancelled": OrderStatus.CANCELLED,
        "expired": OrderStatus.CANCELLED,
        "rejected": OrderStatus.REJECTED,
    }
    return mapping.get(ccxt_status, OrderStatus.PENDING)


class CcxtBroker:
    """Crypto broker backed by a ccxt async exchange.

    Implements the Broker protocol. Suitable for Binance testnet paper
    trading or any ccxt-supported exchange.

    Args:
        exchange_id: ccxt exchange identifier (default "binance").
        api_key: Exchange API key. May be None for public-only access.
        api_secret: Exchange API secret.
        sandbox: If True, connect to the exchange's testnet/sandbox.
        quote_currency: Base currency for balance reporting (default "USDT").
        exchange_options: Extra kwargs forwarded to the exchange constructor.
    """

    def __init__(
        self,
        exchange_id: str = "binance",
        api_key: str | None = None,
        api_secret: str | None = None,
        sandbox: bool = True,
        quote_currency: str = "USDT",
        exchange_options: dict[str, Any] | None = None,
    ) -> None:
        cls = getattr(ccxt_async, exchange_id, None)
        if cls is None:
            raise ValueError(f"Unknown ccxt exchange: {exchange_id}")

        opts: dict[str, Any] = {
            "enableRateLimit": True,
            **(exchange_options or {}),
        }
        if api_key:
            opts["apiKey"] = api_key
        if api_secret:
            opts["secret"] = api_secret

        self._exchange: ccxt_async.Exchange = cls(opts)

        if sandbox:
            self._exchange.set_sandbox_mode(True)

        self._exchange_id = exchange_id
        self._sandbox = sandbox
        self._quote_currency = quote_currency
        self._connected = False

        # Track bracket child order IDs keyed by parent order ID
        # Each entry maps parent_id -> list of (child_id, symbol) tuples
        self._bracket_children: dict[str, list[tuple[str, str]]] = {}
        # Map order_id -> symbol for cancel_order lookups
        self._order_symbols: dict[str, str] = {}
        # OCO pairing: maps each bracket child_id -> its sibling's child_id
        # When one fills, we cancel the other to prevent double-selling
        self._bracket_pairs: dict[str, str] = {}

        # Cost basis tracking: symbol -> (avg_cost, quantity)
        # Needed because spot exchanges don't track entry price
        self._cost_basis: dict[str, tuple[float, float]] = {}
        # Last known prices: symbol -> price (updated on fills and position fetches)
        self._last_prices: dict[str, float] = {}

        # Track parent IDs whose bracket children have already triggered this cycle.
        # Prevents double-sell when both SL and TP fill between polling intervals.
        self._filled_bracket_parents: set[str] = set()

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        """Load exchange markets, authenticate, and restore cost basis."""
        try:
            await self._exchange.load_markets()
            self._connected = True
            self._load_cost_basis()
            mode = "sandbox" if self._sandbox else "live"
            logger.info(
                "CcxtBroker connected to %s (%s) — %d markets",
                self._exchange_id,
                mode,
                len(self._exchange.markets),
            )
        except Exception:
            logger.exception("Failed to connect CcxtBroker to %s", self._exchange_id)
            raise

    async def disconnect(self) -> None:
        """Close the underlying exchange connection."""
        try:
            await self._exchange.close()
            self._connected = False
            logger.info("CcxtBroker disconnected from %s", self._exchange_id)
        except Exception:
            logger.exception("Error closing CcxtBroker")

    # ------------------------------------------------------------------ #
    # Broker protocol
    # ------------------------------------------------------------------ #

    async def get_account(self) -> AccountInfo:
        """Fetch account balance from the exchange.

        Computes total portfolio value by fetching tickers for all
        non-dust, non-quote balances in a single batch call.  Falls
        back to USDT-only if the batch ticker fetch fails.
        """
        try:
            balance = await asyncio.wait_for(
                self._exchange.fetch_balance(), timeout=15.0
            )
            quote = self._quote_currency

            free = float(balance.get(quote, {}).get("free", 0.0))
            quote_total = float(balance.get(quote, {}).get("total", 0.0))

            # Collect non-dust, non-quote balances to value
            skip_keys = {quote, "free", "used", "total", "info", "timestamp", "datetime"}
            non_dust: dict[str, float] = {}
            for currency, amounts in balance.items():
                if currency in skip_keys or not isinstance(amounts, dict):
                    continue
                total_qty = float(amounts.get("total", 0.0))
                if total_qty >= 0.01:
                    pair = f"{currency}/{quote}"
                    if pair in self._exchange.markets:
                        non_dust[pair] = total_qty

            # Batch-fetch tickers for all held assets
            holdings_value = 0.0
            tickers: dict[str, Any] = {}
            if non_dust:
                try:
                    tickers = await asyncio.wait_for(
                        self._exchange.fetch_tickers(list(non_dust.keys())),
                        timeout=10.0,
                    )
                    for pair, qty in non_dust.items():
                        ticker = tickers.get(pair)
                        if ticker and ticker.get("last"):
                            holdings_value += qty * float(ticker["last"])
                except Exception:
                    logger.debug("Batch ticker fetch for get_account failed, using USDT only")

            net_liquidation = quote_total + holdings_value

            # Compute unrealized PnL from internal cost basis tracking
            total_unrealized_pnl = 0.0
            prices_updated = False
            for pair, qty in non_dust.items():
                ticker = tickers.get(pair)
                if ticker and ticker.get("last"):
                    current_price = float(ticker["last"])
                    self._last_prices[pair] = current_price
                    prices_updated = True
                    if pair in self._cost_basis:
                        avg_cost, _ = self._cost_basis[pair]
                        total_unrealized_pnl += (current_price - avg_cost) * qty
            if prices_updated:
                self._save_cost_basis()

            return AccountInfo(
                account_id=f"CCXT-{self._exchange_id.upper()}",
                buying_power=free,
                net_liquidation=net_liquidation,
                cash_balance=quote_total,
                unrealized_pnl=total_unrealized_pnl,
                realized_pnl=0.0,
            )

        except asyncio.TimeoutError:
            logger.warning("get_account timed out after 15s, returning defaults")
            return AccountInfo(
                account_id=f"CCXT-{self._exchange_id.upper()}",
                buying_power=0.0,
                net_liquidation=0.0,
                cash_balance=0.0,
            )
        except Exception:
            logger.exception("Error fetching account info")
            return AccountInfo(
                account_id=f"CCXT-{self._exchange_id.upper()}",
                buying_power=0.0,
                net_liquidation=0.0,
                cash_balance=0.0,
            )

    async def reconcile_positions(self) -> dict[str, float]:
        """Return the authoritative live position map (symbol -> quantity).

        This is the crypto source of truth for position sizes, used to
        guard against stale quantities that would otherwise cause spurious
        "Sell qty X exceeds held Y" rejections at SELL validation time.

        Queries the exchange via ``fetch_balance()`` directly and builds
        a dict of ``{symbol: quantity}`` for every non-dust balance that
        maps to a tradeable ``{currency}/{quote}`` pair.  This is cheaper
        than ``get_positions()`` because it skips ticker round-trips.

        Returns an empty dict on any failure — callers should treat an
        empty result as "unknown" and fall back to their cached state
        rather than assuming all positions closed.
        """
        if not self._connected:
            logger.debug("reconcile_positions called before connect(); returning empty map")
            return {}

        try:
            balance = await asyncio.wait_for(
                self._exchange.fetch_balance(), timeout=15.0
            )
        except asyncio.TimeoutError:
            logger.warning("reconcile_positions fetch_balance timed out after 15s")
            return {}
        except Exception:
            logger.exception("Error fetching balance for reconciliation")
            return {}

        quote = self._quote_currency
        skip_keys = {quote, "free", "used", "total", "info", "timestamp", "datetime"}
        live_positions: dict[str, float] = {}

        try:
            for currency, amounts in balance.items():
                if currency in skip_keys or not isinstance(amounts, dict):
                    continue
                total_qty = float(amounts.get("total", 0.0) or 0.0)
                if total_qty <= 0 or total_qty < 0.01:
                    continue  # dust / empty
                pair = f"{currency}/{quote}"
                if pair not in self._exchange.markets:
                    continue  # untradeable
                live_positions[pair] = total_qty
        except Exception:
            logger.warning("reconcile_positions error building live map", exc_info=True)
            return {}

        return live_positions

    async def get_positions(self) -> list[PositionInfo]:
        """Fetch current positions from exchange balances.

        Iterates all non-zero, non-dust balances that have a valid
        ``{currency}/USDT`` market pair on the exchange. This avoids
        depending on a static universe list and naturally discovers any
        held currency.

        Dust balances below 0.01 units are skipped. Positions are capped
        at 20 to bound the number of ticker round-trips.

        Note: ccxt spot balances do not track average entry cost. avg_cost
        is set to 0.0 -- callers should track cost basis externally for
        accurate P&L.
        """
        try:
            balance = await asyncio.wait_for(
                self._exchange.fetch_balance(), timeout=15.0
            )
        except asyncio.TimeoutError:
            logger.warning("get_positions fetch_balance timed out after 15s")
            return []
        except Exception:
            logger.exception("Error fetching balance for positions")
            return []

        quote = self._quote_currency
        positions: list[PositionInfo] = []
        max_positions = 20

        # Skip the quote currency itself and meta-keys ccxt injects
        skip_keys = {quote, "free", "used", "total", "info", "timestamp", "datetime"}

        # Collect non-dust balances with valid market pairs
        asset_pairs: list[tuple[str, float]] = []  # (pair, quantity)
        try:
            for currency, amounts in balance.items():
                if currency in skip_keys:
                    continue
                if not isinstance(amounts, dict):
                    continue

                total_qty = float(amounts.get("total", 0.0))
                if total_qty <= 0 or total_qty < 0.01:
                    continue  # skip zero and dust balances

                pair = f"{currency}/{quote}"
                if pair not in self._exchange.markets:
                    continue  # no tradeable market for this currency

                asset_pairs.append((pair, total_qty))
                if len(asset_pairs) >= max_positions:
                    break
        except Exception:
            logger.warning("get_positions error building asset list")

        if not asset_pairs:
            return positions

        # Batch-fetch tickers for all held assets (single round-trip)
        tickers: dict[str, Any] = {}
        try:
            symbols = [pair for pair, _ in asset_pairs]
            tickers = await asyncio.wait_for(
                self._exchange.fetch_tickers(symbols), timeout=15.0
            )
        except asyncio.TimeoutError:
            logger.warning("get_positions batch fetch_tickers timed out after 15s")
        except Exception:
            logger.debug("get_positions batch fetch_tickers failed, prices will be 0")

        # Build position list from fetched tickers
        prices_updated = False
        for pair, qty in asset_pairs:
            price = 0.0
            ticker = tickers.get(pair)
            if ticker and ticker.get("last"):
                price = float(ticker["last"])
                self._last_prices[pair] = price
                prices_updated = True

            market_value = qty * price

            # Look up internal cost basis for avg_cost and unrealized PnL
            avg_cost = 0.0
            unrealized_pnl = 0.0
            if pair in self._cost_basis:
                avg_cost, _ = self._cost_basis[pair]
                if price > 0.0:
                    unrealized_pnl = (price - avg_cost) * qty

            positions.append(
                PositionInfo(
                    symbol=pair,
                    instrument=Instrument.SPOT,
                    quantity=qty,
                    avg_cost=avg_cost,
                    market_value=market_value,
                    unrealized_pnl=unrealized_pnl,
                )
            )

        if prices_updated:
            self._save_cost_basis()

        return positions

    async def place_order(self, order: Order) -> OrderResult:
        """Place an order on the exchange via ccxt.

        For market and limit orders, creates the order directly. If
        stop_loss and/or take_profit are specified on the order, the
        primary order is placed first, then separate SL (stop-market)
        and TP (limit) sell orders are submitted as bracket children.

        Returns an OrderResult with the primary order's fill status.
        """
        side = "buy" if order.action == Action.BUY else "sell"
        ccxt_type = self._map_order_type(order.order_type)
        price = order.limit_price if order.order_type == OrderType.LIMIT else None

        # For stop orders, ccxt needs the stopPrice parameter
        params: dict[str, Any] = {}
        if order.order_type in (OrderType.STOP, OrderType.STOP_LIMIT):
            if order.stop_price is not None:
                params["stopPrice"] = order.stop_price
            if order.order_type == OrderType.STOP_LIMIT and order.limit_price is not None:
                price = order.limit_price

        try:
            result = await self._exchange.create_order(
                symbol=order.symbol,
                type=ccxt_type,
                side=side,
                amount=order.quantity,
                price=price,
                params=params,
            )

            order_id = str(result.get("id", uuid.uuid4().hex[:12]))
            status = _map_ccxt_status(result.get("status", "open"))
            filled_qty = float(result.get("filled", 0.0) or 0.0)
            filled_price = float(result.get("average", 0.0) or result.get("price", 0.0) or 0.0)

            # Track order_id -> symbol for cancel_order lookups
            self._order_symbols[order_id] = order.symbol

            logger.info(
                "CcxtBroker order placed: %s %s %.6f %s @ %s — id=%s status=%s",
                side,
                order.symbol,
                order.quantity,
                ccxt_type,
                filled_price or "market",
                order_id,
                status,
            )

            # Update cost basis tracking on fills
            if status == OrderStatus.FILLED and filled_qty > 0 and filled_price > 0:
                self._last_prices[order.symbol] = filled_price
                if order.action == Action.BUY:
                    # Weighted average if adding to existing position
                    if order.symbol in self._cost_basis:
                        old_cost, old_qty = self._cost_basis[order.symbol]
                        new_qty = old_qty + filled_qty
                        new_cost = (old_cost * old_qty + filled_price * filled_qty) / new_qty
                        self._cost_basis[order.symbol] = (new_cost, new_qty)
                    else:
                        self._cost_basis[order.symbol] = (filled_price, filled_qty)
                elif order.action == Action.SELL:
                    if order.symbol in self._cost_basis:
                        old_cost, old_qty = self._cost_basis[order.symbol]
                        remaining = old_qty - filled_qty
                        if remaining <= 0:
                            del self._cost_basis[order.symbol]
                        else:
                            self._cost_basis[order.symbol] = (old_cost, remaining)
                self._save_cost_basis()

            # Place bracket child orders (SL and TP) only after primary fill
            if status == OrderStatus.FILLED:
                await self._place_bracket_children(order_id, order, filled_price, filled_qty)

            return OrderResult(
                order_id=order_id,
                status=status,
                filled_quantity=filled_qty,
                filled_price=filled_price,
                message=f"Order {status.value}",
            )

        except ccxt_async.InsufficientFunds as e:
            logger.warning("Insufficient funds for %s %s: %s", side, order.symbol, e)
            return OrderResult(
                order_id=f"REJECTED-{uuid.uuid4().hex[:8]}",
                status=OrderStatus.REJECTED,
                message=f"Insufficient funds: {e}",
            )

        except ccxt_async.InvalidOrder as e:
            logger.warning("Invalid order %s %s: %s", side, order.symbol, e)
            return OrderResult(
                order_id=f"REJECTED-{uuid.uuid4().hex[:8]}",
                status=OrderStatus.REJECTED,
                message=f"Invalid order: {e}",
            )

        except ccxt_async.NetworkError as e:
            logger.error("Network error placing order for %s: %s", order.symbol, e)
            return OrderResult(
                order_id=f"ERROR-{uuid.uuid4().hex[:8]}",
                status=OrderStatus.REJECTED,
                message=f"Network error: {e}",
            )

        except ccxt_async.ExchangeError as e:
            logger.error("Exchange error placing order for %s: %s", order.symbol, e)
            return OrderResult(
                order_id=f"ERROR-{uuid.uuid4().hex[:8]}",
                status=OrderStatus.REJECTED,
                message=f"Exchange error: {e}",
            )

        except Exception:
            logger.exception("Unexpected error placing order for %s", order.symbol)
            return OrderResult(
                order_id=f"ERROR-{uuid.uuid4().hex[:8]}",
                status=OrderStatus.REJECTED,
                message="Unexpected error placing order",
            )

    async def cancel_order(self, order_id: str, symbol: str = "") -> None:
        """Cancel an open order on the exchange.

        Also cancels any bracket child orders (SL/TP) associated
        with the given order ID.

        Args:
            order_id: The exchange order ID to cancel.
            symbol: Trading pair (e.g. "BTC/USDT"). Required by most
                exchanges. Falls back to the internally tracked symbol
                if not provided.
        """
        # Resolve symbol from tracking if not explicitly provided
        sym = symbol or self._order_symbols.get(order_id, "")
        try:
            await self._exchange.cancel_order(order_id, sym)
            logger.info("Cancelled order %s (%s)", order_id, sym)
        except ccxt_async.OrderNotFound:
            logger.warning("Order %s not found for cancellation", order_id)
        except Exception:
            logger.exception("Error cancelling order %s", order_id)

        # Clean up symbol tracking
        self._order_symbols.pop(order_id, None)

        # Cancel bracket children if any
        children = self._bracket_children.pop(order_id, [])
        for child_id, child_sym in children:
            try:
                await self._exchange.cancel_order(child_id, child_sym)
                logger.info("Cancelled bracket child order %s (%s)", child_id, child_sym)
            except ccxt_async.OrderNotFound:
                logger.debug("Bracket child %s already gone", child_id)
            except Exception:
                logger.exception("Error cancelling bracket child %s", child_id)
            self._order_symbols.pop(child_id, None)

    async def modify_order(self, order_id: str, changes: dict) -> OrderResult:
        """Modify an open order via cancel-and-replace.

        Cancels the existing order and places a new one with the
        updated parameters. Returns the new order's result.

        Supported changes:
            - quantity: New order quantity.
            - limit_price: New limit price.
            - stop_price: New stop price.
        """
        # Fetch the existing order to reconstruct it
        try:
            existing = await self._exchange.fetch_order(order_id)
        except ccxt_async.OrderNotFound:
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message="Order not found",
            )
        except Exception:
            logger.exception("Error fetching order %s for modification", order_id)
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message="Error fetching order for modification",
            )

        # Build replacement parameters
        symbol = existing.get("symbol", "")

        # Cancel the old order (pass symbol as required by most exchanges)
        try:
            await self._exchange.cancel_order(order_id, symbol)
        except Exception:
            logger.exception("Error cancelling order %s during modify", order_id)
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message="Failed to cancel existing order",
            )
        side = existing.get("side", "buy")
        order_type = existing.get("type", "limit")
        amount = float(changes.get("quantity", existing.get("amount", 0.0)))
        price = changes.get("limit_price", existing.get("price"))

        params: dict[str, Any] = {}
        stop_price = changes.get("stop_price", existing.get("stopPrice"))
        if stop_price is not None:
            params["stopPrice"] = stop_price

        try:
            result = await self._exchange.create_order(
                symbol=symbol,
                type=order_type,
                side=side,
                amount=amount,
                price=float(price) if price is not None else None,
                params=params,
            )

            new_id = str(result.get("id", uuid.uuid4().hex[:12]))
            status = _map_ccxt_status(result.get("status", "open"))
            filled_qty = float(result.get("filled", 0.0) or 0.0)
            filled_price = float(result.get("average", 0.0) or result.get("price", 0.0) or 0.0)

            logger.info(
                "CcxtBroker order modified: %s -> %s (%s)",
                order_id,
                new_id,
                status,
            )

            return OrderResult(
                order_id=new_id,
                status=status,
                filled_quantity=filled_qty,
                filled_price=filled_price,
                message=f"Order modified (replaced {order_id})",
            )

        except Exception:
            logger.exception("Error placing replacement order for %s", order_id)
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message="Failed to place replacement order",
            )

    async def stream_prices(self, symbols: list[str]) -> AsyncIterator[Quote]:
        """No-op async generator. Use polling via CcxtDataSource instead.

        Crypto price streaming requires websocket support which varies
        by exchange. For now, the main loop polls via the data source.
        """
        return
        yield  # make it an async generator  # type: ignore[misc]

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    async def _place_bracket_children(
        self,
        parent_id: str,
        order: Order,
        filled_price: float,
        filled_qty: float = 0.0,
    ) -> None:
        """Place SL and TP child orders for a bracket order.

        Only creates children for BUY orders (since we don't short).
        Each child is a SELL order — SL as a stop-market and TP as a
        limit sell. Uses actual filled quantity rather than requested
        quantity to handle partial fills correctly.
        """
        if order.action != Action.BUY:
            return
        if order.stop_loss is None and order.take_profit is None:
            return

        # Use actual filled quantity; fall back to requested if unavailable
        child_qty = filled_qty if filled_qty > 0 else order.quantity

        children: list[tuple[str, str]] = []

        # Stop-loss: stop-market sell
        if order.stop_loss is not None:
            try:
                sl_result = await self._exchange.create_order(
                    symbol=order.symbol,
                    type="stop_market" if self._exchange.has.get("createStopMarketOrder") else "stop",
                    side="sell",
                    amount=child_qty,
                    price=None,
                    params={"stopPrice": order.stop_loss},
                )
                sl_id = str(sl_result.get("id", ""))
                if sl_id:
                    children.append((sl_id, order.symbol))
                    self._order_symbols[sl_id] = order.symbol
                    logger.info(
                        "Bracket SL placed for %s: stop=%.6f id=%s",
                        order.symbol,
                        order.stop_loss,
                        sl_id,
                    )
            except Exception:
                logger.exception(
                    "Failed to place bracket SL for %s at %.6f",
                    order.symbol,
                    order.stop_loss,
                )

        # Take-profit: limit sell
        if order.take_profit is not None:
            try:
                tp_result = await self._exchange.create_order(
                    symbol=order.symbol,
                    type="limit",
                    side="sell",
                    amount=child_qty,
                    price=order.take_profit,
                )
                tp_id = str(tp_result.get("id", ""))
                if tp_id:
                    children.append((tp_id, order.symbol))
                    self._order_symbols[tp_id] = order.symbol
                    logger.info(
                        "Bracket TP placed for %s: limit=%.6f id=%s",
                        order.symbol,
                        order.take_profit,
                        tp_id,
                    )
            except Exception:
                logger.exception(
                    "Failed to place bracket TP for %s at %.6f",
                    order.symbol,
                    order.take_profit,
                )

        if children:
            self._bracket_children[parent_id] = children
            # Register OCO pairing: if both SL and TP exist, link them
            if len(children) == 2:
                id_a = children[0][0]
                id_b = children[1][0]
                self._bracket_pairs[id_a] = id_b
                self._bracket_pairs[id_b] = id_a
                logger.info(
                    "OCO bracket pair registered for %s: %s <-> %s",
                    order.symbol, id_a, id_b,
                )

    def _find_parent_for_child(self, child_id: str) -> str | None:
        """Find the parent order ID for a given bracket child order."""
        for parent_id, children in self._bracket_children.items():
            for cid, _ in children:
                if cid == child_id:
                    return parent_id
        return None

    async def _on_bracket_child_filled(self, filled_child_id: str, symbol: str) -> None:
        """Cancel the OCO sibling when a bracket child fills.

        Prevents double-selling: if the TP limit-sell fills, we cancel the
        SL stop-sell (and vice versa). Also guards against both children
        filling in the same polling cycle by tracking which parent brackets
        have already triggered.
        """
        # Guard: check if this bracket group already had a child fill this cycle
        parent_id = self._find_parent_for_child(filled_child_id)
        if parent_id and parent_id in self._filled_bracket_parents:
            logger.warning(
                "OCO guard: bracket parent %s already had a child fill this cycle, "
                "skipping duplicate fill of %s on %s",
                parent_id, filled_child_id, symbol,
            )
            # Clean up this child's tracking data
            self._bracket_pairs.pop(filled_child_id, None)
            self._order_symbols.pop(filled_child_id, None)
            return

        # Mark this parent bracket as having triggered
        if parent_id:
            self._filled_bracket_parents.add(parent_id)

        sibling_id = self._bracket_pairs.get(filled_child_id)
        if sibling_id:
            logger.info(
                "OCO trigger: %s filled on %s, cancelling sibling %s",
                filled_child_id, symbol, sibling_id,
            )
            try:
                sibling_sym = self._order_symbols.get(sibling_id, symbol)
                await self._exchange.cancel_order(sibling_id, sibling_sym)
                logger.info("OCO sibling %s cancelled successfully", sibling_id)
            except ccxt_async.OrderNotFound:
                logger.debug("OCO sibling %s already gone", sibling_id)
            except Exception:
                logger.exception("Error cancelling OCO sibling %s", sibling_id)

            # Clean up both sides of the pairing
            self._bracket_pairs.pop(filled_child_id, None)
            self._bracket_pairs.pop(sibling_id, None)
            self._order_symbols.pop(filled_child_id, None)
            self._order_symbols.pop(sibling_id, None)

    async def check_bracket_orders(self) -> None:
        """Poll all active bracket children and enforce OCO cancellation.

        Should be called periodically (e.g. each cycle) to detect fills
        on SL/TP child orders and cancel the sibling. This is necessary
        because crypto exchanges don't natively support OCO on spot.
        """
        if not self._bracket_children:
            return

        # Reset the per-cycle guard so each polling cycle starts fresh
        self._filled_bracket_parents.clear()

        # Snapshot the bracket state to avoid mutating during iteration
        all_children: list[tuple[str, str]] = []
        for children in self._bracket_children.values():
            all_children.extend(children)

        if not all_children:
            return

        for child_id, symbol in all_children:
            # Skip if already cleaned up by a prior OCO trigger this cycle
            if child_id not in self._order_symbols and child_id not in self._bracket_pairs:
                continue
            try:
                order_info = await self._exchange.fetch_order(child_id, symbol)
                status = order_info.get("status", "")
                if status in ("closed", "filled"):
                    await self._on_bracket_child_filled(child_id, symbol)
            except ccxt_async.OrderNotFound:
                # Order gone (cancelled externally or expired)
                self._bracket_pairs.pop(child_id, None)
                self._order_symbols.pop(child_id, None)
            except Exception:
                logger.debug("Error checking bracket child %s: skipping", child_id)

        # Clean up parent entries whose children are all resolved
        resolved_parents = []
        for parent_id, children in self._bracket_children.items():
            if all(
                cid not in self._order_symbols and cid not in self._bracket_pairs
                for cid, _ in children
            ):
                resolved_parents.append(parent_id)
        for pid in resolved_parents:
            del self._bracket_children[pid]

    @property
    def _cost_basis_path(self) -> Path:
        """Path to the cost basis persistence file, derived from exchange name."""
        home = Path.home()
        return home / ".mrmrktkt" / f"ccxt_cost_basis_{self._exchange_id}.json"

    def _save_cost_basis(self) -> None:
        """Persist cost basis and last prices to disk via atomic write."""
        try:
            data = {
                "cost_basis": {
                    sym: {"avg_cost": cost, "quantity": qty}
                    for sym, (cost, qty) in self._cost_basis.items()
                },
                "last_prices": self._last_prices,
            }
            path = self._cost_basis_path
            path.parent.mkdir(parents=True, exist_ok=True)

            # Atomic write: write to temp file, then rename
            fd, tmp_path = tempfile.mkstemp(
                dir=str(path.parent), suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w") as f:
                    json.dump(data, f, indent=2)
                # On Windows, os.replace handles cross-filesystem atomicity
                os.replace(tmp_path, str(path))
            except Exception:
                # Clean up temp file on failure
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except Exception:
            logger.exception("Failed to save cost basis to disk")

    def _load_cost_basis(self) -> None:
        """Load persisted cost basis and last prices from disk."""
        path = self._cost_basis_path
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text())
            for sym, entry in data.get("cost_basis", {}).items():
                self._cost_basis[sym] = (entry["avg_cost"], entry["quantity"])
            for sym, price in data.get("last_prices", {}).items():
                self._last_prices[sym] = float(price)
            if self._cost_basis:
                logger.info(
                    "Loaded cost basis for %d symbols from %s",
                    len(self._cost_basis), path,
                )
        except Exception:
            logger.exception("Failed to load cost basis from %s", path)

    @staticmethod
    def _map_order_type(order_type: OrderType) -> str:
        """Map the internal OrderType enum to a ccxt order type string."""
        mapping: dict[OrderType, str] = {
            OrderType.MARKET: "market",
            OrderType.LIMIT: "limit",
            OrderType.STOP: "stop",
            OrderType.STOP_LIMIT: "stop_limit",
        }
        return mapping.get(order_type, "market")
