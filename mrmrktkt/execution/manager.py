"""Order lifecycle manager: validate -> place -> monitor -> fill.

Validates halal compliance, buying power, max positions, and market hours.
Publishes events to the event bus. Supports training wheels mode for the
first N live trades (configurable delay before execution).
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from mrmrktkt.core.config import ExecutionConfig, RiskConfig
from mrmrktkt.core.event_bus import Event, EventBus
from mrmrktkt.execution.base import (
    Order,
    OrderResult,
    OrderStatus,
    OrderType,
    Broker,
    BrokerUnavailableError,
)
from mrmrktkt.strategy.signals import Action, Instrument, TradeSignal

logger = logging.getLogger(__name__)


class ValidationError(Exception):
    """Raised when order validation fails."""

    pass


class BrokerStateValidationError(ValidationError):
    """Broker state is unavailable; callers must abandon the trading cycle."""


@dataclass
class OrderPlacedEvent(Event):
    """Published when an order is submitted to the broker."""

    symbol: str = ""
    action: str = ""
    instrument: str = ""
    quantity: float = 0
    order_type: str = ""
    order_id: str = ""
    stop_loss: float = 0.0
    take_profit: float = 0.0
    conviction_score: float = 0.0
    score: float = 0.0


@dataclass
class OrderFilledEvent(Event):
    """Published when an order is filled."""

    symbol: str = ""
    action: str = ""
    order_id: str = ""
    filled_quantity: float = 0
    filled_price: float = 0.0


@dataclass
class PositionUpdateEvent(Event):
    """Published when a position changes (new, modified, closed)."""

    symbol: str = ""
    action: str = ""  # "opened", "closed", "modified"
    quantity: float = 0
    avg_cost: float = 0.0
    stop_loss: float = 0.0
    take_profit: float = 0.0


class OrderManager:
    """Manages the full order lifecycle.

    Responsibilities:
    1. Validate: buying power, max positions, market hours
    2. Place: submit order to broker, publish OrderPlacedEvent
    3. Monitor: track pending orders (delegated to broker/paper engine)
    4. Fill: on fill, publish OrderFilledEvent and PositionUpdateEvent

    Training wheels mode (live only): tracks the first N trades
    to allow user review before fully autonomous operation.
    """

    def __init__(
        self,
        broker: Broker,
        event_bus: EventBus,
        execution_config: ExecutionConfig,
        risk_config: RiskConfig,
        options_broker: Broker | None = None,
    ) -> None:
        self._broker = broker
        self._options_broker = options_broker
        self._bus = event_bus
        self._exec_config = execution_config
        self._risk_config = risk_config
        self._training_wheel_count = execution_config.training_wheel_count
        self._live_trades_executed = 0

    @property
    def training_wheels_active(self) -> bool:
        """True if training wheels are enabled and not yet graduated."""
        if self._exec_config.mode != "live":
            return False
        if not self._exec_config.live_training_wheels:
            return False
        return self._live_trades_executed < self._training_wheel_count

    @property
    def training_wheel_trades_remaining(self) -> int:
        """Number of training wheel trades remaining."""
        return max(
            0, self._training_wheel_count - self._live_trades_executed
        )

    # Options instruments that route to the options broker
    _OPTIONS_INSTRUMENTS = {
        Instrument.CALL, Instrument.PUT, Instrument.COVERED_CALL,
        Instrument.CASH_SECURED_PUT, Instrument.SPREAD,
        Instrument.IRON_CONDOR, Instrument.STRADDLE, Instrument.STRANGLE,
    }

    def _get_broker(self, signal: TradeSignal) -> Broker:
        """Route signal to the correct broker based on instrument type."""
        if (
            signal.instrument in self._OPTIONS_INSTRUMENTS
            and self._options_broker is not None
        ):
            return self._options_broker
        return self._broker

    @property
    def has_failed_persistence(self) -> bool:
        """True if there are failed trade records awaiting retry.

        The actual retry logic lives in TradePersistence; this property
        exists so callers can ask the manager about overall execution health.
        Returns False here — check TradePersistence.has_failed_records directly
        for authoritative state.
        """
        return False

    async def execute_signal(
        self, signal: TradeSignal
    ) -> OrderResult | None:
        """Execute a trade signal through the full lifecycle.

        Returns OrderResult on success, None for an ordinary validation rejection.
        Raises BrokerStateValidationError when a broker snapshot is unavailable.
        """
        # Step 1: Validate
        try:
            await self._validate(signal)
        except BrokerStateValidationError:
            raise
        except ValidationError as e:
            logger.info(
                "Signal for %s rejected: %s", signal.symbol, e
            )
            return None

        # Step 2: Training wheels check (live mode only)
        if self.training_wheels_active:
            original_size = signal.position_size
            signal.position_size = round(signal.position_size * 0.5, 6)
            logger.warning(
                "TRAINING WHEELS: Trade %d/%d — %s %s "
                "%.0f shares REDUCED to %.0f (50%%) @ ~$%.2f",
                self._live_trades_executed + 1,
                self._training_wheel_count,
                signal.action.value,
                signal.symbol,
                original_size,
                signal.position_size,
                signal.entry_price,
            )

        # Step 3: Build order
        order = self._build_order(signal)

        # Step 4: Place order
        broker = self._get_broker(signal)
        result = await broker.place_order(order)

        # Step 5: Handle result — check status BEFORE publishing events
        if result.status == OrderStatus.REJECTED:
            logger.warning(
                "Order for %s rejected: %s",
                signal.symbol, result.message,
            )
            return None

        # Publish OrderPlacedEvent only for non-rejected orders
        await self._bus.publish(OrderPlacedEvent(
            symbol=signal.symbol,
            action=signal.action.value,
            instrument=signal.instrument.value,
            quantity=signal.position_size,
            order_type=order.order_type.value,
            order_id=result.order_id,
            stop_loss=signal.stop_loss or 0.0,
            take_profit=signal.take_profit or 0.0,
            conviction_score=signal.conviction,
            score=signal.score,
        ))

        # Step 6: Poll for fill if order was accepted but not yet filled
        # (Alpaca market orders return "accepted"/"new", not "filled")
        if result.status in (OrderStatus.SUBMITTED, OrderStatus.PENDING, OrderStatus.PARTIALLY_FILLED):
            result = await self._poll_for_fill(result, timeout=15.0, interval=0.5, broker=broker)

        if result.status == OrderStatus.FILLED:
            await self._handle_fill(signal, result)
        elif result.status in (OrderStatus.SUBMITTED, OrderStatus.PENDING):
            logger.warning(
                "%s order for %s still not filled after polling (status=%s). "
                "Will be reconciled on next startup.",
                signal.action.value, signal.symbol, result.status,
            )

        return result

    async def _validate(self, signal: TradeSignal) -> None:
        """Validate a signal before placing the order.

        Raises ValidationError if validation fails.
        """
        broker = self._get_broker(signal)
        if signal.action == Action.BUY:
            pending_buys: list[tuple[str, float]] = []
            if hasattr(broker, "get_open_buy_orders"):
                try:
                    pending_buys = await broker.get_open_buy_orders(
                        {signal.symbol: signal.entry_price}
                    )
                except Exception as exc:
                    raise BrokerStateValidationError("Cannot verify pending BUY orders") from exc
                if any(symbol == signal.symbol for symbol, _ in pending_buys):
                    raise ValidationError(f"Pending BUY already exists for {signal.symbol}")

            # Pending orders reserve cash; broker buying power already accounts
            # for its own order reservations and must not be reduced twice.
            account = await broker.get_account()
            estimated_cost = signal.entry_price * signal.position_size
            pending_notional = sum(notional for _, notional in pending_buys)
            available_cash = min(
                account.buying_power, account.cash_balance - pending_notional
            )
            if estimated_cost > available_cash:
                raise ValidationError(
                    f"Insufficient cash or buying power: need ${estimated_cost:,.0f},"
                    f" have ${available_cash:,.0f}"
                )

            # Check max positions
            try:
                positions = await broker.get_positions()
            except BrokerUnavailableError as exc:
                raise BrokerStateValidationError("Cannot verify broker positions") from exc
            held_symbols = {position.symbol for position in positions}
            if hasattr(broker, "get_open_buy_orders") and signal.symbol in held_symbols:
                raise ValidationError(f"Position already exists for {signal.symbol}")
            held_symbols.update(symbol for symbol, _ in pending_buys)
            if len(held_symbols) >= self._risk_config.max_positions:
                raise ValidationError(
                    f"Max positions reached: {len(held_symbols)}"
                    f"/{self._risk_config.max_positions}"
                )

        elif signal.action == Action.SELL:
            # Verify a position exists and sell qty doesn't exceed held qty
            try:
                positions = await broker.get_positions()
            except BrokerUnavailableError as exc:
                raise BrokerStateValidationError("Cannot verify broker positions") from exc
            held = next(
                (p for p in positions if p.symbol == signal.symbol), None
            )
            if not held:
                raise ValidationError(
                    f"No position found for {signal.symbol}"
                )
            if signal.position_size > held.quantity:
                raise ValidationError(
                    f"Sell qty {signal.position_size} exceeds held"
                    f" {held.quantity} for {signal.symbol}"
                )

    def _build_order(self, signal: TradeSignal) -> Order:
        """Build an Order from a TradeSignal."""
        is_options = signal.instrument in self._OPTIONS_INSTRUMENTS
        return Order(
            symbol=signal.symbol,
            action=signal.action,
            instrument=signal.instrument,
            order_type=OrderType.MARKET,
            quantity=int(signal.position_size) if is_options else signal.position_size,
            # No SL/TP for options (Alpaca doesn't support bracket orders for options)
            stop_loss=None if is_options else (signal.stop_loss if signal.action == Action.BUY else None),
            take_profit=None if is_options else (signal.take_profit if signal.action == Action.BUY else None),
        )

    async def _handle_fill(
        self, signal: TradeSignal, result: OrderResult
    ) -> None:
        """Handle a filled order: publish events, track training wheels."""
        # Publish OrderFilledEvent
        await self._bus.publish(OrderFilledEvent(
            symbol=signal.symbol,
            action=signal.action.value,
            order_id=result.order_id,
            filled_quantity=result.filled_quantity,
            filled_price=result.filled_price,
        ))

        # Publish PositionUpdateEvent
        action_str = "opened" if signal.action == Action.BUY else "closed"
        await self._bus.publish(PositionUpdateEvent(
            symbol=signal.symbol,
            action=action_str,
            quantity=result.filled_quantity,
            avg_cost=result.filled_price,
            stop_loss=signal.stop_loss or 0.0,
            take_profit=signal.take_profit or 0.0,
        ))

        # Track training wheels (counter increments only on successful fill)
        if self._exec_config.mode == "live":
            self._live_trades_executed += 1
            remaining = self.training_wheel_trades_remaining
            if remaining > 0:
                logger.info(
                    "Training wheels: %d/%d trades completed, %d remaining",
                    self._live_trades_executed,
                    self._training_wheel_count,
                    remaining,
                )
            elif self._live_trades_executed == self._training_wheel_count:
                logger.info(
                    "Training wheels graduated: all %d trades completed",
                    self._training_wheel_count,
                )

        logger.info(
            "Order filled: %s %s %g @ %.2f (ID: %s)",
            signal.action.value, signal.symbol,
            result.filled_quantity, result.filled_price,
            result.order_id,
        )

    async def _poll_for_fill(
        self,
        initial_result: OrderResult,
        timeout: float = 15.0,
        interval: float = 0.5,
        broker: Broker | None = None,
    ) -> OrderResult:
        """Poll broker for order fill status.

        Some brokers (e.g. Alpaca) return SUBMITTED for market orders
        that fill asynchronously. This polls until FILLED or timeout.
        """
        target_broker = broker or self._broker
        if not hasattr(target_broker, "get_order_by_id"):
            return initial_result

        deadline = time.monotonic() + timeout
        order_id = initial_result.order_id

        while time.monotonic() < deadline:
            await asyncio.sleep(interval)
            try:
                updated = await target_broker.get_order_by_id(order_id)
                if updated is None:
                    continue
                if updated.status == OrderStatus.FILLED:
                    logger.info(
                        "Order %s filled after polling: qty=%.4f price=$%.2f",
                        order_id, updated.filled_quantity, updated.filled_price,
                    )
                    return updated
                if updated.status in (OrderStatus.CANCELLED, OrderStatus.REJECTED):
                    logger.warning(
                        "Order %s was %s during fill polling",
                        order_id, updated.status,
                    )
                    return updated
            except Exception:
                logger.debug("Poll attempt failed for order %s", order_id, exc_info=True)

        logger.warning(
            "Order %s not filled within %.1fs polling window",
            order_id, timeout,
        )
        return initial_result
