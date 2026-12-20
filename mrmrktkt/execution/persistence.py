"""Persists trades and positions to the database via event bus subscriptions."""
import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select, update

from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.execution.manager import OrderPlacedEvent, OrderFilledEvent, PositionUpdateEvent
from mrmrktkt.storage.database import Database
from mrmrktkt.storage.models import AnalysisSnapshot, Trade, Position

logger = logging.getLogger(__name__)

_MAX_PERSIST_RETRIES = 3
_PERSIST_RETRY_DELAY = 1.0  # seconds


class TradePersistence:
    """Subscribes to order events and writes Trade/Position records to DB.

    Retry logic: each handler attempts up to _MAX_PERSIST_RETRIES times
    before logging a CRITICAL error and buffering the record for later retry
    via retry_failed_trades() / retry_failed_positions().
    """

    def __init__(self, event_bus: EventBus, db: Database) -> None:
        self._bus = event_bus
        self._db = db
        # Cache order details per order_id from OrderPlacedEvent
        self._order_details: dict[str, dict] = {}
        # Buffers for records that failed all retry attempts
        self._failed_trades: list[dict] = []
        self._failed_positions: list[dict] = []

    def subscribe(self) -> None:
        self._bus.subscribe(OrderPlacedEvent, self._on_order_placed)
        self._bus.subscribe(OrderFilledEvent, self._on_order_filled)
        self._bus.subscribe(PositionUpdateEvent, self._on_position_update)
        logger.info("TradePersistence subscribed to event bus")

    async def _on_order_placed(self, event: OrderPlacedEvent) -> None:
        """Cache instrument type, SL/TP, and conviction from placed orders for use at fill time."""
        self._order_details[event.order_id] = {
            "instrument": event.instrument or "STOCK",
            "order_type": getattr(event, "order_type", None),
            "stop_loss": event.stop_loss if event.stop_loss else None,
            "take_profit": event.take_profit if event.take_profit else None,
            "conviction_score": getattr(event, "conviction_score", None),
            "score": getattr(event, "score", None),
        }

    def _determine_exit_type(self, order_id: str, details: dict) -> str:
        """Determine exit type for a SELL fill.

        Uses order_id naming convention (paper broker: PAPER-SL-*, PAPER-TP-*)
        and cached order_type from OrderPlacedEvent as signals.
        Falls back to 'signal' for regular analysis-driven sells.
        """
        # Paper broker bracket children use predictable prefixes
        if order_id.startswith("PAPER-SL-"):
            return "sl_hit"
        if order_id.startswith("PAPER-TP-"):
            return "tp_hit"

        # Check cached order_type from OrderPlacedEvent (covers live brokers)
        cached_order_type = details.get("order_type", "")
        if cached_order_type:
            ot = cached_order_type.upper()
            if ot in ("STOP", "STOP_LIMIT"):
                return "sl_hit"
            if ot == "LIMIT":
                return "tp_hit"

        # Regular sell from analysis signal
        return "signal"

    async def _on_order_filled(self, event: OrderFilledEvent) -> None:
        """Persist trade record with retry on failure."""
        # Pop order details early so we don't lose them across retries
        details = self._order_details.pop(event.order_id, {"instrument": "STOCK"})
        # Always uppercase so DB is consistent regardless of enum value casing
        instrument_type = details.get("instrument", "STOCK").upper()
        # Resolve instrument type from symbol if generic default
        if instrument_type == "STOCK" and "/" in event.symbol:
            instrument_type = "CRYPTO"
        sl = details.get("stop_loss")
        tp = details.get("take_profit")

        for attempt in range(1, _MAX_PERSIST_RETRIES + 1):
            try:
                now = datetime.now(timezone.utc)
                is_buy = event.action == "BUY"

                if is_buy:
                    async with self._db.session() as session:
                        # Find the most recent analysis snapshot for this symbol
                        snapshot = await session.execute(
                            select(AnalysisSnapshot.id)
                            .where(AnalysisSnapshot.symbol == event.symbol)
                            .order_by(AnalysisSnapshot.timestamp.desc())
                            .limit(1)
                        )
                        snapshot_id = snapshot.scalar_one_or_none()

                        trade = Trade(
                            symbol=event.symbol,
                            instrument_type=instrument_type,
                            action=event.action,
                            quantity=event.filled_quantity,
                            entry_price=event.filled_price,
                            stop_loss=sl,
                            take_profit=tp,
                            entry_time=now,
                            status="open",
                            conviction_score=details.get("conviction_score"),
                            score=details.get("score"),
                            analysis_snapshot_id=snapshot_id,
                        )
                        session.add(trade)
                        await session.commit()
                else:
                    # SELL: find and close the matching open trade
                    exit_type = self._determine_exit_type(event.order_id, details)
                    async with self._db.session() as session:
                        result = await session.execute(
                            select(Trade).where(
                                Trade.symbol == event.symbol,
                                Trade.status == "open",
                            ).order_by(Trade.entry_time.desc()).limit(1)
                        )
                        open_trade = result.scalar_one_or_none()
                        if open_trade:
                            open_trade.exit_price = event.filled_price
                            open_trade.exit_time = now
                            open_trade.status = "closed"
                            open_trade.action = "BUY→SELL"
                            open_trade.exit_type = exit_type
                            if open_trade.entry_price:
                                open_trade.pnl_dollars = (
                                    (event.filled_price - open_trade.entry_price)
                                    * event.filled_quantity
                                )
                                open_trade.pnl_percent = (
                                    (event.filled_price - open_trade.entry_price)
                                    / open_trade.entry_price
                                ) * 100
                            entry_time = open_trade.entry_time
                            if entry_time is not None:
                                # SQLite strips tzinfo on round-trip; strip from now
                                # too so both are naive UTC for consistent subtraction
                                now_naive = now.replace(tzinfo=None) if now.tzinfo else now
                                entry_naive = entry_time.replace(tzinfo=None) if entry_time.tzinfo else entry_time
                                open_trade.hold_duration = str(now_naive - entry_naive)
                            else:
                                open_trade.hold_duration = None
                            await session.commit()
                        else:
                            # No matching open trade. Try to attach to an open
                            # Position so we can still record P&L for the close.
                            pos_result = await session.execute(
                                select(Position).where(
                                    Position.symbol == event.symbol,
                                    Position.status == "open",
                                ).order_by(Position.opened_at.desc()).limit(1)
                            )
                            open_position = pos_result.scalar_one_or_none()

                            if open_position is None:
                                # No open trade AND no open position — this is
                                # a stray SELL fill, almost certainly a replay
                                # from check_bracket_fills() for an order we
                                # already accounted for. Refusing to create a
                                # phantom row here is what protects the DB
                                # from accumulating duplicates on restart.
                                logger.warning(
                                    "SELL for %s with no matching open trade or "
                                    "open position — dropping (likely replay of "
                                    "an already-closed bracket fill, order_id=%s)",
                                    event.symbol, event.order_id,
                                )
                                return

                            entry_price = open_position.entry_price
                            pos_instrument = (open_position.instrument_type or instrument_type).upper()
                            pnl_dollars = None
                            pnl_percent = None
                            hold_duration = None

                            if entry_price and entry_price > 0:
                                pnl_dollars = (
                                    (event.filled_price - entry_price)
                                    * event.filled_quantity
                                )
                                pnl_percent = (
                                    (event.filled_price - entry_price)
                                    / entry_price
                                ) * 100
                            if open_position.opened_at is not None:
                                now_naive = now.replace(tzinfo=None) if now.tzinfo else now
                                opened_naive = (
                                    open_position.opened_at.replace(tzinfo=None)
                                    if open_position.opened_at.tzinfo
                                    else open_position.opened_at
                                )
                                hold_duration = str(now_naive - opened_naive)

                            logger.warning(
                                "SELL for %s but no matching open trade found "
                                "(using position entry_price for P&L)",
                                event.symbol,
                            )
                            trade = Trade(
                                symbol=event.symbol,
                                instrument_type=pos_instrument,
                                action="BUY→SELL",
                                quantity=event.filled_quantity,
                                entry_price=entry_price,
                                exit_price=event.filled_price,
                                exit_time=now,
                                status="closed",
                                pnl_dollars=pnl_dollars,
                                pnl_percent=pnl_percent,
                                hold_duration=hold_duration,
                                exit_type=exit_type,
                                strategy_name="crypto_spot" if "/" in event.symbol else "unknown",
                            )
                            session.add(trade)
                            await session.commit()

                logger.debug("Trade persisted: %s %s", event.action, event.symbol)
                return  # success
            except Exception:
                if attempt < _MAX_PERSIST_RETRIES:
                    logger.warning(
                        "Failed to persist trade for %s (attempt %d/%d), retrying...",
                        event.symbol, attempt, _MAX_PERSIST_RETRIES,
                    )
                    await asyncio.sleep(_PERSIST_RETRY_DELAY)
                else:
                    logger.critical(
                        "CRITICAL: Failed to persist trade for %s after %d attempts! "
                        "Position exists but no DB record.",
                        event.symbol, _MAX_PERSIST_RETRIES,
                    )
                    self._failed_trades.append({
                        "symbol": event.symbol,
                        "instrument_type": instrument_type,
                        "action": event.action,
                        "order_id": event.order_id,
                        "quantity": event.filled_quantity,
                        "price": event.filled_price,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })

    def _detect_instrument_type(self, symbol: str, order_id: str | None = None) -> str:
        """Determine the instrument type for a symbol.

        Checks the cached order details first (from OrderPlacedEvent).
        Falls back to symbol convention: symbols containing '/' are
        crypto (e.g. BTC/USDT), otherwise STOCK.
        """
        # Check cached order details for instrument info
        if order_id and order_id in self._order_details:
            cached_instrument = self._order_details[order_id].get("instrument", "")
            if cached_instrument:
                # Map instrument enum values to DB instrument_type
                instrument_lower = cached_instrument.lower()
                if instrument_lower in ("spot", "crypto"):
                    return "CRYPTO"
                elif instrument_lower in ("stock",):
                    return "STOCK"
                elif instrument_lower in ("call", "put", "spread", "iron_condor",
                                          "straddle", "strangle", "covered_call",
                                          "cash_secured_put"):
                    return "OPTIONS"
                return cached_instrument.upper()
        # Heuristic: crypto pairs use '/' (e.g., BTC/USDT, ETH/BTC)
        if "/" in symbol:
            return "CRYPTO"
        return "STOCK"

    async def _on_position_update(self, event: PositionUpdateEvent) -> None:
        """Persist position record with retry on failure."""
        # Determine instrument type from cached order details or symbol convention
        instrument_type = self._detect_instrument_type(event.symbol)

        for attempt in range(1, _MAX_PERSIST_RETRIES + 1):
            try:
                async with self._db.session() as session:
                    if event.action == "opened":
                        # Check for existing open position to avoid duplicates
                        result = await session.execute(
                            select(Position).where(
                                Position.symbol == event.symbol,
                                Position.status == "open",
                            ).limit(1)
                        )
                        existing = result.scalar_one_or_none()
                        if existing:
                            # Update existing open position instead of creating duplicate
                            existing.quantity = event.quantity
                            existing.entry_price = event.avg_cost
                            existing.current_price = event.avg_cost
                            existing.stop_loss = event.stop_loss if event.stop_loss else None
                            existing.take_profit = event.take_profit if event.take_profit else None
                            existing.unrealized_pnl = 0.0
                            existing.instrument_type = instrument_type
                            existing.last_updated = datetime.now(timezone.utc)
                            logger.debug("Updated existing open position for %s", event.symbol)
                        else:
                            pos = Position(
                                symbol=event.symbol,
                                instrument_type=instrument_type,
                                quantity=event.quantity,
                                entry_price=event.avg_cost,
                                current_price=event.avg_cost,
                                stop_loss=event.stop_loss if event.stop_loss else None,
                                take_profit=event.take_profit if event.take_profit else None,
                                unrealized_pnl=0.0,
                                status="open",
                            )
                            session.add(pos)
                    elif event.action == "closed":
                        await session.execute(
                            update(Position)
                            .where(
                                Position.symbol == event.symbol,
                                Position.status == "open",
                            )
                            .values(
                                status="closed",
                                last_updated=datetime.now(timezone.utc),
                            )
                        )
                    await session.commit()
                logger.debug("Position persisted: %s %s", event.action, event.symbol)
                return  # success
            except Exception:
                if attempt < _MAX_PERSIST_RETRIES:
                    logger.warning(
                        "Failed to persist position for %s (attempt %d/%d), retrying...",
                        event.symbol, attempt, _MAX_PERSIST_RETRIES,
                    )
                    await asyncio.sleep(_PERSIST_RETRY_DELAY)
                else:
                    logger.critical(
                        "CRITICAL: Failed to persist position for %s after %d attempts! "
                        "Position state may be inconsistent.",
                        event.symbol, _MAX_PERSIST_RETRIES,
                    )
                    self._failed_positions.append({
                        "symbol": event.symbol,
                        "action": event.action,
                        "quantity": event.quantity,
                        "avg_cost": event.avg_cost,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })

    async def reconcile_positions(self, broker_positions: list, asset_class: str = "stock") -> dict:
        """Compare broker positions against DB positions.

        Args:
            broker_positions: list of positions from the broker.
            asset_class: "stock" or "crypto". When "stock", only DB positions
                whose symbol does NOT contain "/" are considered. When "crypto",
                only DB positions whose symbol contains "/" are considered.
                This prevents stock reconciliation from closing crypto positions
                and vice versa.

        Returns dict with:
            - matched: positions in both broker and DB
            - broker_only: positions in broker but not DB (creates tracking records)
            - db_only: positions in DB but not broker (stale — auto-closed)
        """
        async with self._db.session() as session:
            query = select(Position).where(Position.status == "open")
            if asset_class == "stock":
                # Exclude crypto symbols (contain "/")
                query = query.where(~Position.symbol.like("%/%"))
            elif asset_class == "crypto":
                # Only crypto symbols (contain "/")
                query = query.where(Position.symbol.like("%/%"))
            result = await session.execute(query)
            db_positions = {p.symbol: p for p in result.scalars().all()}

        broker_symbols = {p.symbol for p in broker_positions}
        db_symbols = set(db_positions.keys())

        matched = broker_symbols & db_symbols
        broker_only = broker_symbols - db_symbols
        db_only = db_symbols - broker_symbols

        if broker_only:
            logger.warning(
                "RECONCILIATION [%s]: Positions in broker but NOT in DB: %s. "
                "Creating tracking records.",
                asset_class,
                broker_only,
            )
            # Create Position AND Trade records so sells can find a matching trade
            for pos in broker_positions:
                if pos.symbol not in broker_only:
                    continue
                try:
                    now = datetime.now(timezone.utc)
                    instr = "CRYPTO" if "/" in pos.symbol else "STOCK"
                    async with self._db.session() as session:
                        new_pos = Position(
                            symbol=pos.symbol,
                            instrument_type=instr,
                            quantity=pos.quantity,
                            entry_price=pos.avg_cost,
                            current_price=(
                                pos.market_value / pos.quantity
                                if pos.quantity > 0
                                else pos.avg_cost
                            ),
                            status="open",
                        )
                        session.add(new_pos)
                        # Also create a matching open Trade so that future SELL
                        # events can find and close it properly
                        new_trade = Trade(
                            symbol=pos.symbol,
                            instrument_type=instr,
                            action="BUY",
                            quantity=pos.quantity,
                            entry_price=pos.avg_cost,
                            entry_time=now,
                            status="open",
                            strategy_name="reconciled",
                        )
                        session.add(new_trade)
                        await session.commit()
                    logger.info(
                        "Reconciliation [%s]: created Position + Trade for %s "
                        "(qty=%.6f, cost=%.4f)",
                        asset_class,
                        pos.symbol,
                        pos.quantity,
                        pos.avg_cost,
                    )
                except Exception:
                    logger.warning(
                        "Reconciliation [%s]: failed to create records for %s",
                        asset_class,
                        pos.symbol,
                    )

        if db_only:
            if not broker_symbols:
                # Broker returned zero positions — likely a fresh connection
                # (e.g. switching from PaperBroker to IBKR, or IBKR restart).
                # Do NOT close DB positions; they may still be valid.
                logger.warning(
                    "RECONCILIATION [%s]: Broker has NO positions but DB has %s. "
                    "Skipping closure — broker may have just connected fresh.",
                    asset_class,
                    db_only,
                )
            else:
                # Broker has real positions but these DB positions are missing
                # from the broker — they were closed server-side (e.g. Alpaca
                # bracket SL/TP filled) without the system knowing. Close them.
                logger.warning(
                    "RECONCILIATION [%s]: Positions in DB but NOT in broker: %s. "
                    "Closing stale DB records (broker has %d other positions).",
                    asset_class,
                    db_only,
                    len(broker_symbols),
                )
                for sym in db_only:
                    try:
                        async with self._db.session() as session:
                            await session.execute(
                                update(Position)
                                .where(
                                    Position.symbol == sym,
                                    Position.status == "open",
                                )
                                .values(
                                    status="closed",
                                    last_updated=datetime.now(timezone.utc),
                                )
                            )
                            # Also close matching open trades
                            from mrmrktkt.storage.models import Trade
                            await session.execute(
                                update(Trade)
                                .where(
                                    Trade.symbol == sym,
                                    Trade.status == "open",
                                )
                                .values(
                                    status="closed",
                                    exit_type="reconciled",
                                )
                            )
                            await session.commit()
                        logger.info(
                            "Reconciliation [%s]: closed stale position for %s",
                            asset_class, sym,
                        )
                    except Exception:
                        logger.warning(
                            "Reconciliation [%s]: failed to close stale position for %s",
                            asset_class, sym, exc_info=True,
                        )

        return {
            "matched": list(matched),
            "broker_only": list(broker_only),
            "db_only": list(db_only),
        }

    async def retry_failed_trades(self) -> int:
        """Retry persisting any trades that failed all attempts earlier.

        Returns number of successfully retried trades.
        """
        if not self._failed_trades:
            return 0

        retried = 0
        remaining: list[dict] = []
        for trade_data in self._failed_trades:
            try:
                is_buy = trade_data["action"] == "BUY"
                async with self._db.session() as session:
                    trade = Trade(
                        symbol=trade_data["symbol"],
                        instrument_type=trade_data.get("instrument_type", "STOCK"),
                        action=trade_data["action"],
                        quantity=trade_data["quantity"],
                        entry_price=trade_data["price"] if is_buy else None,
                        exit_price=trade_data["price"] if not is_buy else None,
                        status="open" if is_buy else "closed",
                    )
                    session.add(trade)
                    await session.commit()
                retried += 1
            except Exception:
                remaining.append(trade_data)

        self._failed_trades = remaining
        if retried:
            logger.info("Retried %d failed trade records successfully", retried)
        if remaining:
            logger.warning(
                "%d failed trade(s) still could not be persisted", len(remaining)
            )
        return retried

    async def retry_failed_positions(self) -> int:
        """Retry persisting any positions that failed all attempts earlier.

        Returns number of successfully retried positions.
        """
        if not self._failed_positions:
            return 0

        retried = 0
        remaining: list[dict] = []
        for pos_data in self._failed_positions:
            try:
                async with self._db.session() as session:
                    if pos_data["action"] == "opened":
                        pos = Position(
                            symbol=pos_data["symbol"],
                            instrument_type="STOCK",
                            quantity=pos_data["quantity"],
                            entry_price=pos_data["avg_cost"],
                            current_price=pos_data["avg_cost"],
                            status="open",
                        )
                        session.add(pos)
                    elif pos_data["action"] == "closed":
                        await session.execute(
                            update(Position)
                            .where(
                                Position.symbol == pos_data["symbol"],
                                Position.status == "open",
                            )
                            .values(
                                status="closed",
                                last_updated=datetime.now(timezone.utc),
                            )
                        )
                    await session.commit()
                retried += 1
            except Exception:
                remaining.append(pos_data)

        self._failed_positions = remaining
        if retried:
            logger.info("Retried %d failed position records successfully", retried)
        if remaining:
            logger.warning(
                "%d failed position(s) still could not be persisted", len(remaining)
            )
        return retried

    @property
    def has_failed_records(self) -> bool:
        """True if there are any records that failed persistence and await retry."""
        return bool(self._failed_trades or self._failed_positions)
