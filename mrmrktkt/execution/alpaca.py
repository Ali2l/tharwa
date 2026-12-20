"""Alpaca broker implementation.

Implements the Broker protocol for Alpaca Trading API using alpaca-py SDK.
REST calls wrapped in asyncio.to_thread() for async compatibility.
Native bracket orders for SL/TP via order_class=BRACKET.

Requires alpaca-py (pip install alpaca-py) and an Alpaca account.

Mode conventions:
  paper=True  - Alpaca paper trading (default)
  paper=False - Alpaca live trading
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import AsyncIterator

from mrmrktkt.data.base import Quote
from mrmrktkt.execution.base import (
    AccountInfo,
    BrokerOrder,
    BrokerUnavailableError,
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
    PositionInfo,
)
from mrmrktkt.strategy.signals import Action, Instrument

logger = logging.getLogger(__name__)

# Default timeout for Alpaca REST calls (seconds)
_DEFAULT_TIMEOUT = 15.0


def _api_error_status(error: Exception) -> int | None:
    """Read Alpaca's HTTP status, including SDK errors without a response."""
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return status
    try:
        code = str(error.code)
        return int(code[:3]) if len(code) >= 3 else None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _alpaca_available() -> bool:
    """Return True if alpaca-py SDK is installed."""
    try:
        import alpaca  # noqa: F401
        return True
    except ImportError:
        return False


def _map_alpaca_status(status_str: str) -> OrderStatus:
    """Map an Alpaca order status string to the internal OrderStatus enum.

    Alpaca returns status as a string (or enum .value). This covers all
    known Alpaca order lifecycle states including edge cases like
    ``pending_replace`` and ``held``.
    """
    mapping: dict[str, OrderStatus] = {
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


def _map_v2_alpaca_status(status_str: str) -> OrderStatus:
    """Keep potentially live orders active until an explicit terminal status."""
    if status_str in {"done_for_day", "stopped", "suspended"}:
        return OrderStatus.SUBMITTED
    return _map_alpaca_status(status_str)


def _map_order_type_to_alpaca(order_type: OrderType) -> str:
    """Map internal OrderType to Alpaca order type string for display."""
    mapping: dict[OrderType, str] = {
        OrderType.MARKET: "market",
        OrderType.LIMIT: "limit",
        OrderType.STOP: "stop",
        OrderType.STOP_LIMIT: "stop_limit",
    }
    return mapping.get(order_type, "market")


class AlpacaBroker:
    """Alpaca broker for US equities trading.

    Implements the Broker protocol by wrapping alpaca-py's synchronous
    ``TradingClient`` with ``asyncio.to_thread()`` for non-blocking
    async compatibility.

    Supports market, limit, stop, and stop-limit orders. Bracket orders
    (entry + SL + TP) use Alpaca's native ``order_class=BRACKET`` which
    handles OCO behavior server-side.

    Args:
        api_key: Alpaca API key ID.
        api_secret: Alpaca API secret key.
        paper: If True, connect to Alpaca paper trading (default True).
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        paper: bool = True,
        data_dir: Path | None = None,
    ) -> None:
        if not _alpaca_available():
            raise ImportError(
                "alpaca-py is required for AlpacaBroker. "
                "Install with: pip install alpaca-py"
            )

        from alpaca.trading.client import TradingClient

        self._client = TradingClient(
            api_key=api_key,
            secret_key=api_secret,
            paper=paper,
        )
        # Asset listings may contain exchanges newer than the SDK's enum.
        self._asset_client = TradingClient(
            api_key=api_key,
            secret_key=api_secret,
            paper=paper,
            raw_data=True,
        )
        self._paper = paper
        self._connected = False
        self._last_prices: dict[str, float] = {}
        self._fractionable_day: date | None = None
        self._fractionable_assets: dict[str, bool] = {}
        self._fractionable_lock = asyncio.Lock()

        # Bidirectional order ID mapping
        # our_id -> alpaca_id (UUID string)
        self._order_id_map: dict[str, str] = {}
        # alpaca_id -> our_id
        self._alpaca_to_str: dict[str, str] = {}

        # Persistent watermark for check_bracket_fills() so phantom replays
        # cannot happen across process restarts. We track the timestamp of
        # the last fill we've SEEN (regardless of whether the engine acted on
        # it) and only fetch orders filled strictly after that time.
        self._bracket_watermark_path: Path | None = None
        if data_dir is not None:
            self._bracket_watermark_path = Path(data_dir) / "state" / "alpaca_bracket_watermark.json"
        self._bracket_watermark: datetime = self._load_bracket_watermark()

    def _load_bracket_watermark(self) -> datetime:
        """Load the last-seen bracket fill timestamp from disk.

        Defaults to "now" on first run so we don't replay any historical
        fills — reconciliation handles the broker/DB sync at startup.
        """
        if self._bracket_watermark_path is None:
            return datetime.now(timezone.utc)
        try:
            if self._bracket_watermark_path.exists():
                with open(self._bracket_watermark_path) as f:
                    payload = json.load(f)
                ts = datetime.fromisoformat(payload["last_seen"])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                return ts
        except Exception:
            logger.warning(
                "Failed to load bracket watermark from %s; defaulting to now",
                self._bracket_watermark_path,
                exc_info=True,
            )
        return datetime.now(timezone.utc)

    def _save_bracket_watermark(self, ts: datetime) -> None:
        """Persist the bracket-fill watermark atomically."""
        if self._bracket_watermark_path is None:
            return
        try:
            self._bracket_watermark_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._bracket_watermark_path.with_suffix(".tmp")
            with open(tmp, "w") as f:
                json.dump({"last_seen": ts.isoformat()}, f)
            tmp.replace(self._bracket_watermark_path)
        except Exception:
            logger.warning(
                "Failed to save bracket watermark to %s",
                self._bracket_watermark_path,
                exc_info=True,
            )

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    @property
    def connected(self) -> bool:
        """Return True if the broker connection has been verified."""
        return self._connected

    async def connect(self) -> None:
        """Verify connectivity by fetching the Alpaca account.

        Raises if the API credentials are invalid or the service is
        unreachable.
        """
        try:
            account = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_account),
                timeout=_DEFAULT_TIMEOUT,
            )
            self._connected = True
            mode = "paper" if self._paper else "LIVE"
            logger.info(
                "AlpacaBroker connected (%s) — account %s, equity $%s",
                mode,
                account.account_number,
                account.equity,
            )
        except asyncio.TimeoutError:
            logger.error("AlpacaBroker connect timed out after %.0fs", _DEFAULT_TIMEOUT)
            raise ConnectionError("Alpaca connection timed out")
        except Exception:
            logger.exception("Failed to connect AlpacaBroker")
            raise

    async def disconnect(self) -> None:
        """Mark the broker as disconnected.

        The alpaca-py TradingClient is stateless REST, so there is no
        persistent connection to tear down.
        """
        self._connected = False
        logger.info("AlpacaBroker disconnected")

    # ------------------------------------------------------------------ #
    # Broker protocol — Account & Positions
    # ------------------------------------------------------------------ #

    async def read_account_identity(self) -> str:
        """Read a fresh broker identity, propagating lookup failures to callers.

        Account-isolation checks must never use get_account's display fallbacks.
        """
        account = await asyncio.wait_for(
            asyncio.to_thread(self._client.get_account), timeout=_DEFAULT_TIMEOUT,
        )
        identity = getattr(account, "account_number", None)
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError("Alpaca account identity is unavailable")
        return identity

    async def get_account(self) -> AccountInfo:
        """Fetch account summary from Alpaca.

        Maps Alpaca's ``TradeAccount`` fields to the internal
        ``AccountInfo`` dataclass.  Handles missing PnL fields
        gracefully (some account types may not populate them).
        """
        try:
            account = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_account),
                timeout=_DEFAULT_TIMEOUT,
            )

            realized_pnl = 0.0
            if hasattr(account, "realized_pl") and account.realized_pl is not None:
                realized_pnl = float(account.realized_pl)

            return AccountInfo(
                account_id=str(account.account_number),
                buying_power=float(account.buying_power),
                net_liquidation=float(account.equity),
                cash_balance=float(account.cash),
                realized_pnl=realized_pnl,
                last_equity=(
                    float(account.last_equity)
                    if getattr(account, "last_equity", None) is not None else None
                ),
            )

        except asyncio.TimeoutError:
            logger.warning("get_account timed out after %.0fs", _DEFAULT_TIMEOUT)
            return AccountInfo(
                account_id="ALPACA-TIMEOUT",
                buying_power=0.0,
                net_liquidation=0.0,
                cash_balance=0.0,
            )
        except Exception:
            logger.exception("Error fetching Alpaca account info")
            return AccountInfo(
                account_id="ALPACA-ERROR",
                buying_power=0.0,
                net_liquidation=0.0,
                cash_balance=0.0,
            )

    async def get_positions(self) -> list[PositionInfo]:
        """Fetch all open positions from Alpaca.

        Preserve the asset class so stock-only launch flattening cannot
        accidentally submit orders for crypto or options positions.
        """
        try:
            positions = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_all_positions),
                timeout=_DEFAULT_TIMEOUT,
            )

            result: list[PositionInfo] = []
            for pos in positions:
                asset_class = getattr(pos, "asset_class", None)
                asset_class = getattr(asset_class, "value", asset_class)
                # Older adapters omit this typed SDK field. The actual Alpaca
                # Position model always supplies a string-backed AssetClass.
                if not isinstance(asset_class, str):
                    asset_class = "us_equity"
                if asset_class == "us_equity":
                    instrument = Instrument.STOCK
                elif asset_class == "crypto":
                    instrument = Instrument.SPOT
                elif asset_class == "us_option":
                    symbol = str(pos.symbol)
                    if len(symbol) < 9 or symbol[-9] not in {"C", "P"}:
                        raise BrokerUnavailableError("Malformed Alpaca option position symbol")
                    instrument = Instrument.CALL if symbol[-9] == "C" else Instrument.PUT
                else:
                    raise BrokerUnavailableError(f"Unsupported Alpaca asset class: {asset_class}")
                result.append(
                    PositionInfo(
                        symbol=str(pos.symbol),
                        instrument=instrument,
                        quantity=float(pos.qty),
                        avg_cost=float(pos.avg_entry_price),
                        market_value=float(pos.market_value),
                        unrealized_pnl=float(pos.unrealized_pl),
                    )
                )

            return result

        except asyncio.TimeoutError as exc:
            logger.warning("get_positions timed out after %.0fs", _DEFAULT_TIMEOUT)
            raise BrokerUnavailableError("Alpaca position fetch timed out") from exc
        except Exception as exc:
            logger.exception("Error fetching Alpaca positions")
            raise BrokerUnavailableError("Unable to fetch Alpaca positions") from exc

    async def fractionable(self, symbols: list[str]) -> dict[str, bool]:
        """Return fractional-share eligibility, cached in memory per UTC day.

        A complete asset snapshot is shared by both sleeves using this broker.
        Missing symbols are ineligible; a failed refresh never uses stale data.
        """
        if not symbols:
            return {}

        async with self._fractionable_lock:
            today = datetime.now(UTC).date()
            if self._fractionable_day != today:
                try:
                    from alpaca.trading.enums import AssetClass, AssetStatus
                    from alpaca.trading.requests import GetAssetsRequest

                    assets = await asyncio.wait_for(
                        asyncio.to_thread(
                            self._asset_client.get_all_assets,
                            filter=GetAssetsRequest(
                                status=AssetStatus.ACTIVE, asset_class=AssetClass.US_EQUITY,
                            ),
                        ),
                        timeout=_DEFAULT_TIMEOUT,
                    )
                    if not isinstance(assets, list):
                        raise TypeError("Malformed Alpaca asset snapshot")
                    snapshot: dict[str, bool] = {}
                    for asset in assets:
                        if not isinstance(asset, dict):
                            raise TypeError("Malformed Alpaca asset eligibility")
                        symbol = asset.get("symbol")
                        eligible = asset.get("fractionable")
                        if not isinstance(symbol, str) or not symbol or type(eligible) is not bool:
                            raise ValueError("Malformed Alpaca asset eligibility")
                        snapshot[symbol] = eligible
                except Exception as exc:
                    raise BrokerUnavailableError(
                        "Unable to fetch Alpaca fractional-share eligibility"
                    ) from exc
                self._fractionable_assets = snapshot
                self._fractionable_day = today

            return {
                symbol: self._fractionable_assets.get(symbol.replace("-", "."), False)
                for symbol in symbols
            }

    async def get_open_buy_orders(
        self, prices: dict[str, float] | None = None,
    ) -> list[tuple[str, float]]:
        """Return open BUY symbols and estimated remaining notional.

        Market orders use caller-supplied or last-known prices. Missing
        valuations fail closed so pending commitments cannot appear as zero.
        """
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        if prices:
            self._last_prices.update({
                symbol: price for symbol, price in prices.items()
                if math.isfinite(price) and price > 0
            })
        try:
            orders = await asyncio.wait_for(
                asyncio.to_thread(
                    self._client.get_orders,
                    filter=GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=500),
                ),
                timeout=_DEFAULT_TIMEOUT,
            )
            if len(orders) >= 500:
                raise BrokerUnavailableError("Alpaca open order snapshot may be incomplete")

            result: list[tuple[str, float]] = []
            for order in orders:
                side = getattr(order.side, "value", order.side)
                if str(side) != "buy":
                    continue
                symbol = str(order.symbol)
                qty = getattr(order, "qty", None)
                if qty is None:
                    # Notional orders need no price; reserve the full amount
                    # conservatively even if a partial fill has occurred.
                    notional = float(getattr(order, "notional", None) or 0)
                else:
                    remaining_qty = float(qty) - float(order.filled_qty or 0)
                    if remaining_qty <= 0:
                        continue
                    price = float(order.limit_price or self._last_prices.get(symbol, 0))
                    notional = remaining_qty * price
                if not math.isfinite(notional) or notional <= 0:
                    raise BrokerUnavailableError(
                        f"Cannot value pending Alpaca BUY for {symbol}"
                    )
                result.append((symbol, notional))
            return result
        except BrokerUnavailableError:
            raise
        except Exception as exc:
            raise BrokerUnavailableError("Unable to fetch Alpaca open BUY orders") from exc

    # ------------------------------------------------------------------ #
    # Broker protocol — Order Management
    # ------------------------------------------------------------------ #

    def _order_snapshot(self, order) -> BrokerOrder:
        """Validate a broker snapshot before it can affect sleeve accounting."""
        order_id = str(order.id)
        client_order_id = order.client_order_id
        symbol = order.symbol
        side = str(getattr(order.side, "value", order.side))
        raw_status = str(getattr(order.status, "value", order.status))
        filled = float(order.filled_qty or 0)
        price = float(order.filled_avg_price or 0)
        # Existing notional orders still need to be discoverable/cancellable.
        quantity = float(order.qty) if order.qty is not None else filled
        if (
            not order_id or order_id == "None"
            or not isinstance(symbol, str) or not symbol
            or (client_order_id is not None and not isinstance(client_order_id, str))
            or side not in {"buy", "sell"}
            or not raw_status or raw_status == "None"
            or not all(math.isfinite(value) for value in (filled, price, quantity))
            or filled < 0 or quantity < filled or price < 0
            or (filled > 0 and price <= 0)
        ):
            raise BrokerUnavailableError("Malformed Alpaca order snapshot")
        return BrokerOrder(
            order_id=order_id,
            client_order_id=client_order_id,
            symbol=symbol.replace(".", "-"),
            side=side,
            quantity=quantity,
            status=_map_v2_alpaca_status(raw_status),
            filled_quantity=filled,
            filled_price=price,
            message=f"Order {raw_status}",
        )

    async def get_open_orders(self) -> list[BrokerOrder]:
        """Read all open orders with ownership tags, including bracket legs."""
        from alpaca.trading.enums import QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        try:
            orders = await asyncio.wait_for(
                asyncio.to_thread(
                    self._client.get_orders,
                    filter=GetOrdersRequest(
                        status=QueryOrderStatus.OPEN, limit=500, nested=True,
                    ),
                ),
                timeout=_DEFAULT_TIMEOUT,
            )
            if not isinstance(orders, list) or len(orders) >= 500:
                raise BrokerUnavailableError("Alpaca open order snapshot may be incomplete")
            snapshots = {}
            for order in self._flatten_alpaca_orders(orders):
                snapshot = self._order_snapshot(order)
                if snapshot.status not in {
                    OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED,
                }:
                    snapshots[snapshot.order_id] = snapshot
            return list(snapshots.values())
        except BrokerUnavailableError:
            raise
        except Exception as exc:
            raise BrokerUnavailableError("Unable to fetch Alpaca open orders") from exc

    async def get_order_by_client_order_id(self, client_order_id: str) -> BrokerOrder | None:
        """Read cumulative fills by the durable idempotency key; only 404 is absent."""
        from alpaca.common.exceptions import APIError

        try:
            order = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_order_by_client_id, client_order_id),
                timeout=_DEFAULT_TIMEOUT,
            )
            snapshot = self._order_snapshot(order)
            if snapshot.client_order_id != client_order_id:
                raise BrokerUnavailableError("Alpaca returned a different client order ID")
            return snapshot
        except APIError as exc:
            if _api_error_status(exc) == 404:
                return None
            raise BrokerUnavailableError("Unable to fetch Alpaca order by client ID") from exc
        except BrokerUnavailableError:
            raise
        except Exception as exc:
            raise BrokerUnavailableError("Unable to fetch Alpaca order by client ID") from exc

    async def cancel_all_orders(self) -> None:
        """Cancel the complete snapshot, including legacy bracket/OCO children.

        Cancellation is asynchronous at Alpaca; callers must subsequently verify
        that no open orders remain before using account cash or flattening.
        """
        for order in await self.get_open_orders():
            await self.cancel_order(order.order_id)

    async def place_order(self, order: Order) -> OrderResult:
        """Place an order on Alpaca.

        Supports market, limit, stop, and stop-limit orders.  If the
        order includes ``stop_loss`` and/or ``take_profit``, uses
        Alpaca's native bracket order class which handles OCO
        server-side (no manual cancellation needed).

        Args:
            order: The order to place.

        Returns:
            An ``OrderResult`` with the fill status and Alpaca order ID.
        """
        from alpaca.trading.requests import (
            LimitOrderRequest,
            MarketOrderRequest,
            StopLimitOrderRequest,
            StopOrderRequest,
            StopLossRequest,
            TakeProfitRequest,
        )
        from alpaca.trading.enums import (
            OrderClass,
            OrderSide,
            TimeInForce,
        )
        from alpaca.common.exceptions import APIError

        our_id = f"ALPACA-{uuid.uuid4().hex[:12]}"
        side = OrderSide.BUY if order.action == Action.BUY else OrderSide.SELL

        # Preserve existing rounding except for plain fractional stock markets,
        # where rounding down avoids buying more shares than the sleeve planned.
        qty = round(order.quantity, 6)

        # Build bracket kwargs if SL/TP are present
        bracket_kwargs: dict = {}
        has_bracket = (order.stop_loss is not None or order.take_profit is not None)
        if (
            order.instrument == Instrument.STOCK
            and order.order_type == OrderType.MARKET
            and not has_bracket
            and not float(order.quantity).is_integer()
        ):
            qty = float(Decimal(str(order.quantity)).quantize(
                Decimal("0.000001"), rounding=ROUND_DOWN,
            ))

        if has_bracket and order.order_type in (OrderType.MARKET, OrderType.LIMIT):
            bracket_kwargs["order_class"] = OrderClass.BRACKET
            if order.take_profit is not None:
                bracket_kwargs["take_profit"] = TakeProfitRequest(
                    limit_price=round(order.take_profit, 2),
                )
            if order.stop_loss is not None:
                bracket_kwargs["stop_loss"] = StopLossRequest(
                    stop_price=round(order.stop_loss, 2),
                )

        try:
            # Build the appropriate request based on order type
            request = self._build_order_request(
                order=order,
                side=side,
                qty=qty,
                bracket_kwargs=bracket_kwargs,
            )

            # Submit to Alpaca
            alpaca_order = await asyncio.wait_for(
                asyncio.to_thread(self._client.submit_order, request),
                timeout=_DEFAULT_TIMEOUT,
            )

            # Store bidirectional ID mapping
            alpaca_id = str(alpaca_order.id)
            self._order_id_map[our_id] = alpaca_id
            self._alpaca_to_str[alpaca_id] = our_id

            # Map status
            raw_status = str(alpaca_order.status.value) if hasattr(alpaca_order.status, "value") else str(alpaca_order.status)
            status = (
                _map_v2_alpaca_status(raw_status)
                if order.client_order_id and order.client_order_id.startswith("v2-")
                else _map_alpaca_status(raw_status)
            )

            # Extract fill info
            filled_qty = float(alpaca_order.filled_qty or 0)
            filled_price = float(alpaca_order.filled_avg_price or 0.0)

            logger.info(
                "AlpacaBroker order placed: %s %s %.4f %s @ %s — "
                "id=%s alpaca_id=%s status=%s%s",
                side.value,
                order.symbol,
                qty,
                _map_order_type_to_alpaca(order.order_type),
                filled_price or order.limit_price or "market",
                our_id,
                alpaca_id,
                status,
                " [BRACKET]" if has_bracket else "",
            )

            return OrderResult(
                order_id=our_id,
                status=status,
                filled_quantity=filled_qty,
                filled_price=filled_price,
                message=f"Order {status.value}",
            )

        except APIError as e:
            message = str(e).lower()
            if (
                order.client_order_id is not None
                and _api_error_status(e) == 422
                and "client_order_id" in message
                and any(word in message for word in ("unique", "duplicate", "already"))
            ):
                existing = await self.get_order_by_client_order_id(order.client_order_id)
                if existing is None:
                    raise BrokerUnavailableError(
                        f"Duplicate Alpaca order {order.client_order_id} could not be recovered"
                    ) from e
                return existing
            logger.warning(
                "Alpaca API error placing %s %s: %s",
                order.action, order.symbol, e,
            )
            return OrderResult(
                order_id=our_id,
                status=OrderStatus.REJECTED,
                message=f"Alpaca API error: {e}",
            )

        except asyncio.TimeoutError as exc:
            logger.error(
                "place_order timed out for %s %s after %.0fs",
                order.action, order.symbol, _DEFAULT_TIMEOUT,
            )
            if order.client_order_id and order.client_order_id.startswith("v2-"):
                raise BrokerUnavailableError("Alpaca order submission timed out") from exc
            return OrderResult(
                order_id=our_id,
                status=OrderStatus.REJECTED,
                message="Order submission timed out",
            )

        except Exception as exc:
            logger.exception(
                "Unexpected error placing order for %s %s",
                order.action, order.symbol,
            )
            if order.client_order_id and order.client_order_id.startswith("v2-"):
                raise BrokerUnavailableError("Alpaca order submission outcome is unknown") from exc
            return OrderResult(
                order_id=our_id,
                status=OrderStatus.REJECTED,
                message="Unexpected error placing order",
            )

    def _build_order_request(
        self,
        order: Order,
        side,  # OrderSide
        qty: float,
        bracket_kwargs: dict,
    ):
        """Build the alpaca-py order request object for the given order type.

        Separates request construction from submission to keep
        ``place_order`` readable.

        Args:
            order: Internal order dataclass.
            side: Alpaca ``OrderSide`` enum value.
            qty: Rounded quantity.
            bracket_kwargs: Dict with bracket order params (order_class,
                take_profit, stop_loss) if applicable.

        Returns:
            An alpaca-py order request object.
        """
        from alpaca.trading.requests import (
            LimitOrderRequest,
            MarketOrderRequest,
            StopLimitOrderRequest,
            StopOrderRequest,
        )
        from alpaca.trading.enums import TimeInForce

        # Bracket orders must be GTC so SL/TP legs survive past 4 PM.
        # Non-bracket orders stay DAY (intraday intent).
        has_bracket = bool(bracket_kwargs)
        tif = TimeInForce.GTC if has_bracket else TimeInForce.DAY
        client_kwargs = (
            {"client_order_id": order.client_order_id}
            if order.client_order_id is not None else {}
        )
        symbol = (
            order.symbol.replace("-", ".")
            if order.client_order_id and order.client_order_id.startswith("v2-")
            else order.symbol
        )

        if order.order_type == OrderType.MARKET:
            return MarketOrderRequest(
                symbol=symbol,
                qty=qty,
                side=side,
                time_in_force=tif,
                **bracket_kwargs,
                **client_kwargs,
            )

        elif order.order_type == OrderType.LIMIT:
            if order.limit_price is None:
                raise ValueError("Limit order requires limit_price")
            return LimitOrderRequest(
                symbol=symbol,
                qty=qty,
                side=side,
                time_in_force=tif,
                limit_price=round(order.limit_price, 2),
                **bracket_kwargs,
                **client_kwargs,
            )

        elif order.order_type == OrderType.STOP:
            if order.stop_price is None:
                raise ValueError("Stop order requires stop_price")
            # Stop orders cannot be bracket orders on Alpaca
            return StopOrderRequest(
                symbol=symbol,
                qty=qty,
                side=side,
                time_in_force=TimeInForce.DAY,
                stop_price=round(order.stop_price, 2),
                **client_kwargs,
            )

        elif order.order_type == OrderType.STOP_LIMIT:
            if order.stop_price is None or order.limit_price is None:
                raise ValueError(
                    "Stop-limit order requires both stop_price and limit_price"
                )
            return StopLimitOrderRequest(
                symbol=symbol,
                qty=qty,
                side=side,
                time_in_force=TimeInForce.DAY,
                stop_price=round(order.stop_price, 2),
                limit_price=round(order.limit_price, 2),
                **client_kwargs,
            )

        else:
            raise ValueError(f"Unsupported order type: {order.order_type}")

    async def cancel_order(self, order_id: str) -> None:
        """Cancel an open order on Alpaca.

        Looks up the Alpaca UUID from the internal order ID map. If the
        order is not found locally, attempts cancellation directly using
        the provided ID (in case it's a raw Alpaca UUID).

        For bracket orders, Alpaca automatically cancels the child
        SL/TP legs when the parent is cancelled.

        Args:
            order_id: Internal order ID (``ALPACA-...``) or Alpaca UUID.
        """
        from alpaca.common.exceptions import APIError

        alpaca_id = self._order_id_map.get(order_id, order_id)

        try:
            await asyncio.wait_for(
                asyncio.to_thread(
                    self._client.cancel_order_by_id, alpaca_id
                ),
                timeout=_DEFAULT_TIMEOUT,
            )
            logger.info("Cancelled order %s (alpaca_id=%s)", order_id, alpaca_id)

        except APIError as e:
            error_msg = str(e)
            if _api_error_status(e) == 404 or "not cancelable" in error_msg.lower():
                logger.warning(
                    "Order %s not found or not cancelable: %s",
                    order_id, e,
                )
            else:
                logger.error("API error cancelling order %s: %s", order_id, e)
                raise BrokerUnavailableError(f"Unable to cancel Alpaca order {order_id}") from e

        except asyncio.TimeoutError as exc:
            logger.error("cancel_order timed out for %s", order_id)
            raise BrokerUnavailableError(f"Alpaca cancellation timed out: {order_id}") from exc

        except Exception as exc:
            logger.exception("Error cancelling order %s", order_id)
            raise BrokerUnavailableError(f"Unable to cancel Alpaca order {order_id}") from exc

        # Retain mappings: a cancel request can race a fill, and its final fill
        # must still be polled using the original internal ID.

    async def modify_order(self, order_id: str, changes: dict) -> OrderResult:
        """Modify an open order via Alpaca's replace order API.

        Supports changing ``quantity``, ``limit_price``, ``stop_price``,
        and ``time_in_force``. Alpaca handles the replace atomically
        server-side (no cancel-and-resubmit needed).

        Args:
            order_id: Internal order ID (``ALPACA-...``) or Alpaca UUID.
            changes: Dict of fields to modify. Supported keys:
                - ``quantity``: New order quantity.
                - ``limit_price``: New limit price.
                - ``stop_price``: New stop price.
                - ``time_in_force``: New time-in-force value.

        Returns:
            An ``OrderResult`` for the replacement order.
        """
        from alpaca.trading.requests import ReplaceOrderRequest
        from alpaca.trading.enums import TimeInForce
        from alpaca.common.exceptions import APIError

        alpaca_id = self._order_id_map.get(order_id, order_id)

        # Build replace request from changes dict
        replace_kwargs: dict = {}

        if "quantity" in changes:
            replace_kwargs["qty"] = round(float(changes["quantity"]), 6)

        if "limit_price" in changes:
            replace_kwargs["limit_price"] = round(float(changes["limit_price"]), 2)

        if "stop_price" in changes:
            replace_kwargs["stop_price"] = round(float(changes["stop_price"]), 2)

        if "time_in_force" in changes:
            tif_str = str(changes["time_in_force"]).lower()
            tif_mapping = {
                "day": TimeInForce.DAY,
                "gtc": TimeInForce.GTC,
                "ioc": TimeInForce.IOC,
                "fok": TimeInForce.FOK,
            }
            if tif_str in tif_mapping:
                replace_kwargs["time_in_force"] = tif_mapping[tif_str]

        if not replace_kwargs:
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message="No valid changes provided",
            )

        request = ReplaceOrderRequest(**replace_kwargs)

        try:
            replaced_order = await asyncio.wait_for(
                asyncio.to_thread(
                    self._client.replace_order_by_id,
                    alpaca_id,
                    request,
                ),
                timeout=_DEFAULT_TIMEOUT,
            )

            # The replaced order gets a new Alpaca ID
            new_alpaca_id = str(replaced_order.id)
            new_our_id = f"ALPACA-{uuid.uuid4().hex[:12]}"

            # Update mappings: remove old, add new
            self._order_id_map.pop(order_id, None)
            self._alpaca_to_str.pop(alpaca_id, None)
            self._order_id_map[new_our_id] = new_alpaca_id
            self._alpaca_to_str[new_alpaca_id] = new_our_id

            raw_status = str(replaced_order.status.value) if hasattr(replaced_order.status, "value") else str(replaced_order.status)
            status = _map_alpaca_status(raw_status)
            filled_qty = float(replaced_order.filled_qty or 0)
            filled_price = float(replaced_order.filled_avg_price or 0.0)

            logger.info(
                "AlpacaBroker order modified: %s -> %s (alpaca %s -> %s) status=%s",
                order_id, new_our_id, alpaca_id, new_alpaca_id, status,
            )

            return OrderResult(
                order_id=new_our_id,
                status=status,
                filled_quantity=filled_qty,
                filled_price=filled_price,
                message=f"Order modified (replaced {order_id})",
            )

        except APIError as e:
            logger.warning("API error modifying order %s: %s", order_id, e)
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message=f"Alpaca API error: {e}",
            )

        except asyncio.TimeoutError:
            logger.error("modify_order timed out for %s", order_id)
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message="Order modification timed out",
            )

        except Exception:
            logger.exception("Error modifying order %s", order_id)
            return OrderResult(
                order_id=order_id,
                status=OrderStatus.REJECTED,
                message="Error modifying order",
            )

    async def stream_prices(self, symbols: list[str]) -> AsyncIterator[Quote]:
        """No-op async generator. Price streaming not yet implemented.

        Alpaca supports websocket streaming via ``alpaca.data.live``,
        but the main trading loop polls via the data source. This
        placeholder keeps the Broker protocol satisfied.
        """
        return
        yield  # make it an async generator  # type: ignore[misc]

    # ------------------------------------------------------------------ #
    # Non-protocol methods
    # ------------------------------------------------------------------ #

    @staticmethod
    def _flatten_alpaca_orders(orders) -> list:
        """Yield every parent + nested OCO/bracket leg as a flat list.

        With ``nested=True`` on ``GetOrdersRequest``, Alpaca returns parent
        orders with a populated ``legs`` field containing the SL/TP child
        orders. We need access to the children directly so the trailing
        ratchet and bracket-protection code can inspect each leg's
        ``stop_price`` / ``limit_price`` / ``side``. Children of a BRACKET
        or OCO parent only become visible to ``get_orders`` calls when
        ``nested=True`` is passed; without it, the SL leg's stop_price is
        invisible because the parent's ``type`` reports as ``limit``
        (the TP price), not ``stop``.
        """
        flat = []
        for o in orders or []:
            flat.append(o)
            legs = getattr(o, "legs", None)
            if legs:
                flat.extend(legs)
        return flat

    def get_pending_orders(self) -> list[Order]:
        """Fetch all open orders from Alpaca and convert to internal Order objects.

        Non-protocol **synchronous** method used by ``dashboard/routes.py``
        to extract SL/TP levels for display.  The dashboard checks for this
        method via ``hasattr(broker, "get_pending_orders")`` and calls it
        **without** ``await``, so this MUST be a regular ``def`` (matching
        the ``PaperBroker.get_pending_orders`` signature).

        Returns:
            List of internal ``Order`` objects representing open orders,
            with OCO/bracket child legs flattened into the result so each
            SL leg shows up with its own ``stop_price`` and ``action=SELL``.
        """
        from alpaca.trading.requests import GetOrdersRequest
        from alpaca.trading.enums import QueryOrderStatus

        try:
            # nested=True so that bracket/OCO parents include their child
            # legs (SL leg + TP leg). Without this, the parent shows as a
            # single ``limit`` order with stop_price=None and the SL leg
            # is invisible — which silently disables the trailing ratchet.
            request = GetOrdersRequest(status=QueryOrderStatus.OPEN, nested=True)
            alpaca_orders = self._client.get_orders(filter=request)
            alpaca_orders = self._flatten_alpaca_orders(alpaca_orders)

            orders: list[Order] = []
            for ao in alpaca_orders:
                # Map Alpaca side to Action
                side_str = str(ao.side.value) if hasattr(ao.side, "value") else str(ao.side)
                action = Action.BUY if side_str.lower() == "buy" else Action.SELL

                # Map Alpaca order type to internal OrderType
                type_str = str(ao.type.value) if hasattr(ao.type, "value") else str(ao.type)
                order_type = self._map_alpaca_order_type(type_str)

                # Extract prices
                limit_price = float(ao.limit_price) if ao.limit_price is not None else None
                stop_price = float(ao.stop_price) if ao.stop_price is not None else None

                orders.append(
                    Order(
                        symbol=str(ao.symbol),
                        action=action,
                        instrument=Instrument.STOCK,
                        order_type=order_type,
                        quantity=float(ao.qty or 0),
                        limit_price=limit_price,
                        stop_price=stop_price,
                        stop_loss=None,
                        take_profit=None,
                        created_at=ao.created_at or datetime.now(timezone.utc),
                    )
                )

            return orders

        except Exception:
            logger.debug("Could not fetch pending orders from Alpaca")
            return []

    async def check_bracket_fills(self) -> list[tuple[str, OrderResult]]:
        """Poll Alpaca for recently filled SELL orders (bracket SL/TP legs).

        Uses a persistent watermark (``_bracket_watermark``) so each fill is
        emitted exactly once across the lifetime of this installation —
        process restarts cannot replay history. The watermark advances to
        the latest ``filled_at`` we've observed and is fsynced to disk
        before this method returns.

        Returns:
            List of ``(symbol, OrderResult)`` tuples for filled SELL orders.
            The ``order_id`` is the FULL Alpaca UUID (no truncation) prefixed
            with ``ALPACA-BRACKET-`` so the trading engine can dedup safely
            within a single cycle.
        """
        from alpaca.trading.requests import GetOrdersRequest
        from alpaca.trading.enums import QueryOrderStatus

        try:
            # Always look back at least 30 minutes from watermark to catch
            # any fills that came in just before the watermark was saved
            # (rare race condition during shutdown).
            since = self._bracket_watermark - timedelta(minutes=30)
            request = GetOrdersRequest(
                status=QueryOrderStatus.CLOSED,
                limit=100,
                after=since,
            )
            closed_orders = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_orders, filter=request),
                timeout=_DEFAULT_TIMEOUT,
            )

            fills: list[tuple[str, OrderResult]] = []
            new_watermark = self._bracket_watermark
            for order in closed_orders:
                side_str = str(order.side.value) if hasattr(order.side, "value") else str(order.side)
                status_str = str(order.status.value) if hasattr(order.status, "value") else str(order.status)

                # Only care about filled SELL orders (bracket SL/TP legs)
                if side_str.lower() != "sell" or status_str.lower() != "filled":
                    continue

                filled_qty = float(order.filled_qty or 0)
                filled_price = float(order.filled_avg_price or 0.0)
                if filled_qty <= 0:
                    continue

                # Skip anything filled at or before our watermark — already
                # processed in a prior cycle (or before the last restart).
                filled_at = getattr(order, "filled_at", None)
                if filled_at is not None and filled_at.tzinfo is None:
                    filled_at = filled_at.replace(tzinfo=timezone.utc)
                if filled_at is not None and filled_at <= self._bracket_watermark:
                    continue

                # Determine exit type from order type
                otype = str(order.type.value) if hasattr(order.type, "value") else str(order.type)
                if otype in ("stop", "stop_limit"):
                    exit_type = "sl_hit"
                elif otype == "limit":
                    exit_type = "tp_hit"
                else:
                    exit_type = "signal"

                order_id = str(order.id)  # full Alpaca UUID
                fills.append((
                    str(order.symbol),
                    OrderResult(
                        order_id=f"ALPACA-BRACKET-{order_id}",
                        status=OrderStatus.FILLED,
                        filled_quantity=filled_qty,
                        filled_price=filled_price,
                        message=exit_type,
                    ),
                ))

                if filled_at is not None and filled_at > new_watermark:
                    new_watermark = filled_at

            # Advance watermark to the latest fill we just emitted.
            # We persist BEFORE returning so a crash inside the engine while
            # processing fills cannot cause a replay (the orphan-SELL guard
            # in persistence.py handles unprocessed fills idempotently).
            if new_watermark > self._bracket_watermark:
                self._bracket_watermark = new_watermark
                self._save_bracket_watermark(new_watermark)

            return fills

        except Exception:
            logger.debug("Could not check bracket fills from Alpaca", exc_info=True)
            return []

    async def get_order_by_id(self, order_id: str) -> OrderResult | None:
        """Fetch a single order's current status from Alpaca.

        Useful for polling fill status on submitted orders.

        Args:
            order_id: Internal order ID (``ALPACA-...``) or Alpaca UUID.

        Returns:
            An ``OrderResult`` with current status, or None if not found.
        """
        from alpaca.common.exceptions import APIError

        alpaca_id = self._order_id_map.get(order_id, order_id)

        try:
            alpaca_order = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_order_by_id, alpaca_id),
                timeout=_DEFAULT_TIMEOUT,
            )

            raw_status = str(alpaca_order.status.value) if hasattr(alpaca_order.status, "value") else str(alpaca_order.status)
            client_order_id = getattr(alpaca_order, "client_order_id", None)
            status = (
                _map_v2_alpaca_status(raw_status)
                if isinstance(client_order_id, str) and client_order_id.startswith("v2-")
                else _map_alpaca_status(raw_status)
            )
            filled_qty = float(alpaca_order.filled_qty or 0)
            filled_price = float(alpaca_order.filled_avg_price or 0.0)
            if (
                not all(math.isfinite(value) for value in (filled_qty, filled_price))
                or filled_qty < 0 or filled_price < 0
                or (filled_qty > 0 and filled_price <= 0)
            ):
                raise BrokerUnavailableError("Malformed Alpaca order fill snapshot")

            # Use our internal ID if available
            our_id = self._alpaca_to_str.get(alpaca_id, order_id)

            return OrderResult(
                order_id=our_id,
                status=status,
                filled_quantity=filled_qty,
                filled_price=filled_price,
                message=f"Order {status.value}",
            )

        except APIError as e:
            if _api_error_status(e) == 404:
                logger.debug("Order %s not found on Alpaca", order_id)
                return None
            logger.warning("API error fetching order %s: %s", order_id, e)
            raise BrokerUnavailableError(f"Unable to fetch Alpaca order {order_id}") from e

        except asyncio.TimeoutError as exc:
            logger.warning("get_order_by_id timed out for %s", order_id)
            raise BrokerUnavailableError(f"Alpaca order fetch timed out: {order_id}") from exc

        except Exception as exc:
            logger.exception("Error fetching order %s", order_id)
            raise BrokerUnavailableError(f"Unable to fetch Alpaca order {order_id}") from exc

    async def ratchet_trailing_stops(
        self,
        highest_prices: dict[str, float],
        trailing_atr: dict[str, float],
        atr_multiplier: float = 1.5,
        reward_ratio: float = 2.0,
        min_profit_pct: float = 1.0,
    ) -> list[dict]:
        """Ratchet SL/TP upward for profitable positions to lock in gains.

        For each position in profit above *min_profit_pct*:

        1. Calculate ``new_sl = highest_price - (trailing_atr * atr_multiplier)``
        2. Calculate ``new_tp = new_sl + (trailing_atr * atr_multiplier * reward_ratio)``
        3. If ``new_sl > current_sl``: cancel existing orders, place new OCO

        The *highest_prices* dict is **mutated in-place** so the caller can
        persist the high-water mark across cycles.

        Args:
            highest_prices: symbol -> highest price seen since entry
                (maintained by caller, updated in-place here).
            trailing_atr: symbol -> ATR value for trailing distance.
            atr_multiplier: Multiplier for trailing distance (default 1.5).
            reward_ratio: TP distance as multiple of SL distance (default 2.0).
            min_profit_pct: Minimum profit % before ratcheting starts.

        Returns:
            List of action dicts:
            ``{symbol, action, old_sl, new_sl, old_tp, new_tp}``
        """
        from alpaca.trading.requests import (
            GetOrdersRequest,
            LimitOrderRequest,
            StopLossRequest,
            TakeProfitRequest,
        )
        from alpaca.trading.enums import (
            QueryOrderStatus,
            OrderSide,
            TimeInForce,
            OrderClass,
        )
        from alpaca.common.exceptions import APIError

        actions: list[dict] = []

        try:
            try:
                positions = await asyncio.wait_for(
                    asyncio.to_thread(self._client.get_all_positions),
                    timeout=_DEFAULT_TIMEOUT,
                )
            except Exception as exc:
                raise BrokerUnavailableError("Unable to fetch Alpaca positions for ratchet") from exc
            # nested=True so bracket/OCO child legs (the actual SL stop
            # orders) are visible — without this the trailing ratchet
            # silently no-ops because every parent reports type=limit.
            open_orders_req = GetOrdersRequest(status=QueryOrderStatus.OPEN, nested=True)
            open_orders = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_orders, filter=open_orders_req),
                timeout=_DEFAULT_TIMEOUT,
            )
            open_orders = self._flatten_alpaca_orders(open_orders)

            # Categorize open orders per symbol
            stop_orders: dict[str, list] = {}
            tp_orders: dict[str, list] = {}
            all_sell_orders: dict[str, list] = {}
            for order in open_orders:
                otype = str(order.type.value) if hasattr(order.type, "value") else str(order.type)
                side = str(order.side.value) if hasattr(order.side, "value") else str(order.side)
                sym = order.symbol
                if side == "sell":
                    all_sell_orders.setdefault(sym, []).append(order)
                if otype in ("stop", "stop_limit"):
                    stop_orders.setdefault(sym, []).append(order)
                elif otype == "limit" and side == "sell":
                    tp_orders.setdefault(sym, []).append(order)

            for pos in positions:
                sym = pos.symbol
                qty = float(pos.qty)
                avg_entry = float(pos.avg_entry_price)
                current_price = float(pos.current_price)

                # Skip if we have no ATR or high-water-mark data
                if sym not in trailing_atr or sym not in highest_prices:
                    logger.info(
                        "Trailing ratchet skip %s: no seed data (atr=%s, hp=%s)",
                        sym, sym in trailing_atr, sym in highest_prices,
                    )
                    continue

                # Update high-water mark in-place
                if current_price > highest_prices.get(sym, 0):
                    highest_prices[sym] = current_price

                profit_pct = (current_price - avg_entry) / avg_entry * 100
                if profit_pct < min_profit_pct:
                    continue

                # Calculate new trailing levels
                trail_distance = trailing_atr[sym] * atr_multiplier
                new_sl = round(highest_prices[sym] - trail_distance, 2)
                new_tp = round(new_sl + trail_distance * reward_ratio, 2)

                # Floor: never set SL below entry once sufficiently in profit
                if profit_pct >= 2.0:
                    new_sl = max(new_sl, round(avg_entry * 1.001, 2))

                # Find current SL from existing stop orders
                current_sl: float | None = None
                for order in stop_orders.get(sym, []):
                    sp = float(getattr(order, "stop_price", 0) or 0)
                    if sp > 0:
                        current_sl = sp
                        break

                if current_sl is None:
                    # No existing protection — ensure_bracket_protection handles this
                    logger.info(
                        "Trailing ratchet skip %s: no current SL leg found in open orders "
                        "(profit=%.2f%%, %d open SELLs categorized: %d stop + %d limit)",
                        sym, profit_pct,
                        len(all_sell_orders.get(sym, [])),
                        len(stop_orders.get(sym, [])),
                        len(tp_orders.get(sym, [])),
                    )
                    continue

                # Only ratchet UP
                if new_sl <= current_sl:
                    logger.info(
                        "Trailing ratchet skip %s: new_sl $%.2f <= current_sl $%.2f "
                        "(profit=%.2f%%, highest=$%.2f, trail=%.4f)",
                        sym, new_sl, current_sl, profit_pct,
                        highest_prices[sym], trail_distance,
                    )
                    continue

                # Find current TP for logging
                current_tp: float | None = None
                for order in tp_orders.get(sym, []):
                    lp = float(getattr(order, "limit_price", 0) or 0)
                    if lp > 0:
                        current_tp = lp
                        break

                # Cancel ALL existing sell orders for this symbol
                cancel_verified = True
                existing_sells = all_sell_orders.get(sym, [])
                if existing_sells:
                    for old_order in existing_sells:
                        try:
                            oid = str(old_order.id)
                            otype = str(getattr(old_order.type, "value", old_order.type))
                            await asyncio.wait_for(
                                asyncio.to_thread(self._client.cancel_order_by_id, oid),
                                timeout=_DEFAULT_TIMEOUT,
                            )
                            logger.info(
                                "Trailing ratchet: cancelled %s order %s for %s",
                                otype, oid, sym,
                            )
                            # Poll until cancel confirmed (up to 5s)
                            confirmed = False
                            for _attempt in range(10):
                                await asyncio.sleep(0.5)
                                try:
                                    check = await asyncio.wait_for(
                                        asyncio.to_thread(self._client.get_order_by_id, oid),
                                        timeout=_DEFAULT_TIMEOUT,
                                    )
                                    status_val = str(getattr(check, "status", ""))
                                    if "cancel" in status_val.lower():
                                        confirmed = True
                                        break
                                except Exception:
                                    # Order gone / not found means cancelled
                                    confirmed = True
                                    break
                            if not confirmed:
                                logger.warning(
                                    "Trailing ratchet: cancel not confirmed for %s %s on %s after 5s, skipping OCO",
                                    otype, oid, sym,
                                )
                                cancel_verified = False
                        except Exception:
                            logger.warning(
                                "Trailing ratchet: could not cancel order for %s",
                                sym, exc_info=True,
                            )
                            cancel_verified = False

                if not cancel_verified:
                    actions.append({
                        "symbol": sym,
                        "action": "oco_skipped",
                        "error": "cancel not confirmed within timeout",
                    })
                    continue

                # Place new OCO order with ratcheted SL/TP
                try:
                    oco_req = LimitOrderRequest(
                        symbol=sym,
                        qty=qty,
                        side=OrderSide.SELL,
                        time_in_force=TimeInForce.GTC,
                        limit_price=new_tp,
                        order_class=OrderClass.OCO,
                        stop_loss=StopLossRequest(stop_price=new_sl),
                        take_profit=TakeProfitRequest(limit_price=new_tp),
                    )
                    await asyncio.wait_for(
                        asyncio.to_thread(self._client.submit_order, oco_req),
                        timeout=_DEFAULT_TIMEOUT,
                    )
                    logger.info(
                        "Trailing ratchet: %s SL $%.2f -> $%.2f, TP $%.2f -> $%.2f "
                        "(price=$%.2f, profit=%.1f%%)",
                        sym, current_sl, new_sl, current_tp or 0, new_tp,
                        current_price, profit_pct,
                    )
                    actions.append({
                        "symbol": sym,
                        "action": "ratcheted",
                        "old_sl": current_sl,
                        "new_sl": new_sl,
                        "old_tp": current_tp,
                        "new_tp": new_tp,
                    })
                except APIError as e:
                    error_msg = str(e)
                    logger.error(
                        "Trailing ratchet: FAILED OCO for %s: %s", sym, error_msg,
                    )
                    actions.append({
                        "symbol": sym,
                        "action": "oco_failed",
                        "error": error_msg,
                    })
                except Exception:
                    logger.error(
                        "Trailing ratchet: FAILED OCO for %s", sym, exc_info=True,
                    )
                    actions.append({
                        "symbol": sym,
                        "action": "oco_failed",
                        "error": "unexpected error",
                    })

        except BrokerUnavailableError:
            raise
        except Exception:
            logger.error("Trailing ratchet check failed", exc_info=True)

        return actions

    async def ensure_bracket_protection(self, db=None) -> list[dict]:
        """Check all positions for missing SL/TP and place OCO orders.

        Uses Alpaca's OCO (One-Cancels-Other) order class so that both
        a stop loss and take profit exist as a single paired order.
        When one leg fills, the other is automatically cancelled.

        For positions with only a stop (no TP), the stop is cancelled
        and replaced with a full OCO order.

        This is intended to be called at startup and after any bracket-order
        expiry event to ensure positions are never left unprotected overnight.

        Args:
            db: Optional async database for looking up original SL/TP.

        Returns:
            List of action dicts with keys: symbol, action, sl_price, tp_price, qty.
        """
        from alpaca.trading.requests import (
            GetOrdersRequest,
            LimitOrderRequest,
            StopLossRequest,
            TakeProfitRequest,
        )
        from alpaca.trading.enums import (
            QueryOrderStatus,
            OrderSide,
            TimeInForce,
            OrderClass,
        )
        from alpaca.common.exceptions import APIError

        actions: list[dict] = []

        try:
            try:
                positions = await asyncio.wait_for(
                    asyncio.to_thread(self._client.get_all_positions),
                    timeout=_DEFAULT_TIMEOUT,
                )
            except Exception as exc:
                raise BrokerUnavailableError("Unable to fetch Alpaca positions for protection") from exc
            # nested=True so OCO/bracket parents expose their child legs
            # (see _flatten_alpaca_orders for why this matters).
            open_orders_req = GetOrdersRequest(status=QueryOrderStatus.OPEN, nested=True)
            open_orders = await asyncio.wait_for(
                asyncio.to_thread(self._client.get_orders, filter=open_orders_req),
                timeout=_DEFAULT_TIMEOUT,
            )
            open_orders = self._flatten_alpaca_orders(open_orders)

            # Categorize open orders per symbol
            stop_orders: dict[str, list] = {}   # symbol -> [order, ...]
            tp_orders: dict[str, list] = {}     # symbol -> [order, ...]
            all_sell_orders: dict[str, list] = {}  # ALL sell orders per symbol
            for order in open_orders:
                otype = str(order.type.value) if hasattr(order.type, "value") else str(order.type)
                side = str(order.side.value) if hasattr(order.side, "value") else str(order.side)
                sym = order.symbol
                if side == "sell":
                    all_sell_orders.setdefault(sym, []).append(order)
                if otype in ("stop", "stop_limit"):
                    stop_orders.setdefault(sym, []).append(order)
                elif otype == "limit" and side == "sell":
                    tp_orders.setdefault(sym, []).append(order)
                else:
                    logger.debug(
                        "Bracket health: order %s for %s has type=%s side=%s",
                        order.id, sym, otype, side,
                    )

            for pos in positions:
                sym = pos.symbol
                qty = float(pos.qty)
                avg_entry = float(pos.avg_entry_price)

                has_stop = sym in stop_orders
                has_tp = sym in tp_orders

                if has_stop and has_tp:
                    continue  # fully protected

                # Look up SL/TP from DB
                db_sl = None
                db_tp = None
                if db is not None:
                    try:
                        from mrmrktkt.storage.models import Position as DBPosition
                        from sqlalchemy import select

                        async with db.session() as session:
                            result = await session.execute(
                                select(DBPosition).where(
                                    DBPosition.symbol == sym,
                                    DBPosition.status == "open",
                                )
                            )
                            db_pos = result.scalar_one_or_none()
                            if db_pos:
                                if db_pos.stop_loss and db_pos.stop_loss > 0:
                                    db_sl = round(db_pos.stop_loss, 2)
                                if db_pos.take_profit and db_pos.take_profit > 0:
                                    db_tp = round(db_pos.take_profit, 2)
                    except Exception:
                        logger.debug("Could not fetch SL/TP from DB for %s", sym)

                # Compute SL and TP
                sl_price = db_sl or round(avg_entry * 0.95, 2)
                if db_tp:
                    tp_price = db_tp
                else:
                    risk = avg_entry - sl_price
                    tp_price = round(avg_entry + risk * 2.0, 2)

                # Cancel ALL existing sell orders before placing OCO
                # This handles stops, limit sells, OCO legs, and any other
                # order type that may be holding qty for this symbol.
                cancel_verified = True
                existing_sells = all_sell_orders.get(sym, [])
                if existing_sells:
                    for old_order in existing_sells:
                        try:
                            oid = str(old_order.id)
                            otype = str(getattr(old_order.type, "value", old_order.type))
                            await asyncio.wait_for(
                                asyncio.to_thread(self._client.cancel_order_by_id, oid),
                                timeout=_DEFAULT_TIMEOUT,
                            )
                            logger.info(
                                "Bracket health: cancelled %s order %s for %s",
                                otype, oid, sym,
                            )
                            # Poll until cancel confirmed (up to 5s)
                            confirmed = False
                            for _attempt in range(10):
                                await asyncio.sleep(0.5)
                                try:
                                    check = await asyncio.wait_for(
                                        asyncio.to_thread(self._client.get_order_by_id, oid),
                                        timeout=_DEFAULT_TIMEOUT,
                                    )
                                    status_val = str(getattr(check, "status", ""))
                                    if "cancel" in status_val.lower():
                                        confirmed = True
                                        break
                                except Exception:
                                    # Order gone / not found means cancelled
                                    confirmed = True
                                    break
                            if not confirmed:
                                logger.warning(
                                    "Bracket health: cancel not confirmed for %s %s on %s after 5s, skipping OCO",
                                    otype, oid, sym,
                                )
                                cancel_verified = False
                        except Exception:
                            logger.warning("Could not cancel order for %s", sym, exc_info=True)
                            cancel_verified = False

                if not cancel_verified:
                    actions.append({
                        "symbol": sym,
                        "action": "oco_skipped",
                        "error": "cancel not confirmed within timeout",
                    })
                    continue

                # Place OCO order (SL + TP combined) with retry
                # Alpaca may not release qty immediately after cancel confirmation,
                # so retry with increasing delay on "insufficient qty" errors.
                oco_placed = False
                for oco_attempt in range(3):
                    if oco_attempt > 0:
                        await asyncio.sleep(2.0 * oco_attempt)  # 2s, 4s
                    try:
                        oco_req = LimitOrderRequest(
                            symbol=sym,
                            qty=qty,
                            side=OrderSide.SELL,
                            time_in_force=TimeInForce.GTC,
                            limit_price=tp_price,
                            order_class=OrderClass.OCO,
                            stop_loss=StopLossRequest(stop_price=sl_price),
                            take_profit=TakeProfitRequest(limit_price=tp_price),
                        )
                        await asyncio.wait_for(
                            asyncio.to_thread(self._client.submit_order, oco_req),
                            timeout=_DEFAULT_TIMEOUT,
                        )
                        actions.append({
                            "symbol": sym,
                            "action": "placed_oco",
                            "sl_price": sl_price,
                            "tp_price": tp_price,
                            "qty": qty,
                        })
                        logger.warning(
                            "Bracket health: placed GTC OCO for %s — SL @ $%.2f / TP @ $%.2f (qty=%.2f)",
                            sym, sl_price, tp_price, qty,
                        )
                        oco_placed = True
                        break
                    except APIError as e:
                        error_msg = str(e)
                        if "insufficient" in error_msg.lower() and oco_attempt < 2:
                            logger.info(
                                "Bracket health: OCO for %s got insufficient qty (attempt %d/3), "
                                "retrying after delay...",
                                sym, oco_attempt + 1,
                            )
                            continue
                        logger.error(
                            "Bracket health: FAILED OCO for %s: %s", sym, error_msg
                        )
                        actions.append({
                            "symbol": sym,
                            "action": "oco_failed",
                            "error": error_msg,
                        })
                        break
                    except Exception:
                        logger.error(
                            "Bracket health: FAILED OCO for %s", sym, exc_info=True
                        )
                        actions.append({
                            "symbol": sym,
                            "action": "oco_failed",
                            "error": "unexpected error",
                        })
                        break

        except BrokerUnavailableError:
            raise
        except Exception:
            logger.error("Bracket health check failed", exc_info=True)

        return actions

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _map_alpaca_order_type(type_str: str) -> OrderType:
        """Map an Alpaca order type string to the internal OrderType enum."""
        mapping: dict[str, OrderType] = {
            "market": OrderType.MARKET,
            "limit": OrderType.LIMIT,
            "stop": OrderType.STOP,
            "stop_limit": OrderType.STOP_LIMIT,
        }
        return mapping.get(type_str.lower(), OrderType.MARKET)
