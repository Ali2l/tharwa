# mrmrktkt/dashboard/telegram.py
"""Telegram bot for real-time trade alerts and command handling.

Subscribes to the event bus for OrderFilledEvent and PositionUpdateEvent.
Sends formatted alerts to the configured Telegram chat. Supports
commands: /status, /today, /positions, /pause, /resume, /help,
/crypto, /signals, /performance, /health.
"""
from __future__ import annotations

import asyncio
import html as _html
import logging
import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from mrmrktkt.core.circuit_breaker import CircuitBreaker
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.core.health import HealthAlertEvent
from mrmrktkt.execution.manager import OrderFilledEvent, PositionUpdateEvent

logger = logging.getLogger(__name__)


def _h(value: Any) -> str:
    """Escape a value for safe inclusion in Telegram HTML messages."""
    return _html.escape(str(value))


_HTML_TOKEN = re.compile(
    r'''<(?:[^>"']|"[^"]*"|'[^']*')*>|&(?:[a-zA-Z][a-zA-Z0-9]*|\#[0-9]+|\#[xX][0-9a-fA-F]+);|.''',
    re.DOTALL,
)
_HTML_TAG = re.compile(r"<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9-]*)")
_TRUNCATED = "\n[truncated]"


def _message_length(text: str) -> int:
    # Telegram counts entity offsets in UTF-16 units. Counting raw markup too
    # leaves a conservative margin beneath its parsed-text length limit.
    return sum(2 if ord(character) > 0xFFFF else 1 for character in text)


def _message_parts(text: str, *, keep_remainder: bool = False) -> list[str]:
    """Keep tags/entities whole and formatting balanced in at most five parts."""
    if _message_length(text) <= 4096:
        return [text]
    parts, stack, cursor = [], [], 0
    # Reserve a visible ending even when a single atomic token is too large.
    budget = 4096 - len(_TRUNCATED)
    for _ in range(5):
        pieces = [opening for _, opening in stack]
        size = sum(_message_length(piece) for piece in pieces)
        start, line_break = cursor, None
        while cursor < len(text):
            token = _HTML_TOKEN.match(text, cursor).group()
            next_stack = stack
            tag = _HTML_TAG.match(token) if token.startswith("<") else None
            if tag:
                closing, name = tag.groups()
                name = name.lower()
                if closing and stack and stack[-1][0] == name:
                    next_stack = stack[:-1]
                elif not closing and not token.endswith("/>"):
                    next_stack = [*stack, (name, token)]
            closing_size = sum(len(name) + 3 for name, _ in next_stack)
            token_size = _message_length(token)
            if size + token_size + closing_size > budget:
                break
            pieces.append(token)
            size += token_size
            cursor += len(token)
            stack = next_stack
            if token == "\n":
                line_break = cursor, len(pieces), stack
        if cursor < len(text) and line_break is not None:
            cursor, piece_count, stack = line_break
            pieces = pieces[:piece_count]
        part = "".join(pieces) + "".join(f"</{name}>" for name, _ in reversed(stack))
        if cursor < len(text) and (len(parts) == 4 or cursor == start):
            # Slack can take the rest in one post, including the original closing tags.
            parts.append("".join(pieces) + text[cursor:] if keep_remainder else part + _TRUNCATED)
            break
        parts.append(part)
        if cursor == len(text):
            break
    return parts


try:
    from telegram import Bot
    from telegram.error import BadRequest
    from telegram.ext import Application, CommandHandler, MessageHandler, filters
except ImportError:  # pragma: no cover
    Bot = None  # type: ignore[assignment,misc]
    Application = None  # type: ignore[assignment,misc]
    BadRequest = ()  # type: ignore[assignment,misc]


class AlertType(StrEnum):
    """Types of Telegram alerts."""

    TRADE_EXECUTED = "trade_executed"
    POSITION_CLOSED = "position_closed"
    SL_TP_HIT = "sl_tp_hit"
    HIGH_IMPACT_EVENT = "high_impact_event"
    DAILY_SUMMARY = "daily_summary"
    COMPLIANCE_ALERT = "compliance_alert"
    SYSTEM_STATUS = "system_status"


class TelegramNotifier:
    """Sends alerts to Telegram and handles bot commands.

    If token is empty or None, all operations are silently skipped
    (Telegram is optional -- system works without it).
    """

    def __init__(
        self,
        token: str,
        chat_id: str,
        event_bus: EventBus,
    ) -> None:
        self._token = token
        self._chat_id = chat_id
        self._bus = event_bus
        self._bot: Any = None
        self._enabled = bool(token and chat_id)
        self._mirror = None

        self._circuit = CircuitBreaker(failure_threshold=5, recovery_timeout=120.0)
        self._pending_signal_info: dict[str, dict] = {}  # symbol -> signal details
        self._position_entries: dict[str, dict] = {}  # symbol -> {price, quantity, time}
        self._system_state: dict[str, Any] = {}  # system state for /status
        self._crypto_broker: Any = None  # crypto broker reference
        self._db: Any = None  # database reference
        self._recent_signals: list[dict] = []  # last 20 signals for /signals
        self._last_health_alerts: dict[str, dict] = {}  # check_name -> latest alert info
        self._v2_commands = None
        self._menu_hunting = None
        self._menu_task = None

        if self._enabled:
            if Bot is None:
                logger.warning(
                    "python-telegram-bot not installed, Telegram disabled"
                )
                self._enabled = False
            else:
                self._bot = Bot(token=token)
                logger.info("Telegram bot initialized")

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_mirror(self, mirror) -> None:
        self._mirror = mirror

    def subscribe(self) -> None:
        """Subscribe to event bus for automatic alerts."""
        self._bus.subscribe(OrderFilledEvent, self._on_order_filled)
        self._bus.subscribe(PositionUpdateEvent, self._on_position_update)
        self._bus.subscribe(HealthAlertEvent, self._on_health_alert)
        logger.info("Telegram subscribed to event bus")

    # ── Helper Functions ──

    def _format_price(self, price: float, is_crypto: bool = False) -> str:
        """Format price with $ and appropriate decimals."""
        if is_crypto and price < 0.01:
            return f"${price:.6f}"
        elif is_crypto and price < 1:
            return f"${price:.4f}"
        elif price < 10:
            return f"${price:.2f}"
        else:
            return f"${price:,.2f}"

    def _format_quantity(self, qty: float, symbol: str = "") -> str:
        """Format quantity with smart rounding."""
        # If it's a whole number, show as integer
        if qty == int(qty) and qty >= 1:
            return f"{int(qty):,}"
        elif qty >= 100:
            return f"{qty:,.0f}"
        elif qty >= 1:
            return f"{qty:,.2f}"
        elif qty >= 0.01:
            return f"{qty:.4f}"
        else:
            return f"{qty:.6f}"

    def _get_unit(self, symbol: str) -> str:
        """Return 'shares' for stocks, coin name for crypto."""
        if "/" in symbol:
            return symbol.split("/")[0]  # BTC/USDT -> BTC
        return "shares"

    def _regime_label(self, regime: str) -> str:
        """Convert regime code to plain English."""
        labels = {
            "trending_up": "Trending Up",
            "trending_down": "Trending Down",
            "range_bound": "Sideways / Range-Bound",
            "high_vol_crisis": "High Volatility / Crisis",
        }
        return labels.get(regime.lower() if regime else "", regime.replace("_", " ").title() if regime else "--")

    def _strength_label(self, score: float) -> str:
        """Convert numeric score to plain English signal strength."""
        if score >= 0.50:
            return "Strong Buy"
        elif score >= 0.25:
            return "Buy"
        elif score >= 0.12:
            return "Weak Buy"
        elif score <= -0.50:
            return "Strong Sell"
        elif score <= -0.25:
            return "Sell"
        elif score <= -0.12:
            return "Weak Sell"
        else:
            return "Neutral"

    def _is_crypto(self, symbol: str) -> bool:
        """Check if symbol is crypto (contains /)."""
        return "/" in symbol

    def _market_phase_label(self, phase: str) -> str:
        """Convert market phase code to human-readable label."""
        labels = {
            "market_open": "Market Open",
            "pre_market": "Pre-Market",
            "after_hours": "After Hours",
            "overnight": "Overnight",
            "weekend": "Weekend",
            "crypto_24_7": "Crypto (24/7)",
        }
        return labels.get(phase.lower() if phase else "", phase.replace("_", " ").title() if phase else "--")

    def _format_pnl(self, pnl: float) -> str:
        """Format P&L with sign, comma separators, and 2 decimals."""
        return f"${pnl:+,.2f}"

    def _format_hold_duration(self, duration) -> str:
        """Format a timedelta into a human-readable hold duration."""
        if duration.days > 0:
            return f"{duration.days}d {duration.seconds // 3600}h"
        else:
            hours = duration.seconds // 3600
            minutes = (duration.seconds % 3600) // 60
            return f"{hours}h {minutes}m"

    # ── Signal Recording ──

    def record_signal(self, symbol: str, info: dict, analysis_score: float = 0.0, sentiment: str = "") -> None:
        """Store signal details for use in trade execution alerts.

        Args:
            symbol: The ticker/pair symbol.
            info: Dict with stop_loss, take_profit, score (conviction), strength, regime, etc.
            analysis_score: The combined analysis score (for display strength label).
            sentiment: Human-readable sentiment summary.
        """
        if analysis_score:
            info["analysis_score"] = analysis_score
        if sentiment:
            info["sentiment"] = sentiment
        self._pending_signal_info[symbol] = info

        # Store for /signals command (max 20)
        self._recent_signals.append({
            "symbol": symbol,
            "action": info.get("strategy", ""),
            "score": info.get("score", 0.0),
            "analysis_score": analysis_score,
            "strength": self._strength_label(analysis_score) if analysis_score else info.get("strength", ""),
            "regime": info.get("regime", ""),
            "time": datetime.now(UTC).strftime("%H:%M UTC"),
        })
        if len(self._recent_signals) > 20:
            self._recent_signals = self._recent_signals[-20:]

    # ── Event Handlers ──

    async def _on_order_filled(self, event: OrderFilledEvent) -> None:
        """Handle OrderFilledEvent -- send trade executed alert.

        Only emits the rich "\U0001f7e2 New Trade" notification for BUY fills.
        SELL fills are reported via the matching ``PositionUpdateEvent``
        ("\U0001f534 Position Closed"), so emitting both for the same close
        produces redundant \u2014 and previously misleading \u2014 messages.
        """
        # Cache the SELL fill so the upcoming PositionUpdate("closed") can
        # show real entry/P&L instead of the post-restart "$+0.00 / N/A"
        # fallback. Keyed by symbol; overwritten on each new SELL.
        if event.action.upper() == "SELL":
            self._last_sell_fill = getattr(self, "_last_sell_fill", {})
            self._last_sell_fill[event.symbol] = {
                "price": event.filled_price,
                "qty": event.filled_quantity,
            }
            return

        info = self._pending_signal_info.pop(event.symbol, {})

        # Store entry info for P&L calculation on position close
        self._position_entries[event.symbol] = {
            "price": event.filled_price,
            "quantity": event.filled_quantity,
            "time": datetime.now(UTC),
        }

        price = event.filled_price
        qty = event.filled_quantity
        sl = info.get("stop_loss", 0)
        tp = info.get("take_profit", 0)
        is_crypto = self._is_crypto(event.symbol)

        sl_pct = abs(price - sl) / price * 100 if price > 0 and sl > 0 else 0
        tp_pct = abs(tp - price) / price * 100 if price > 0 and tp > 0 else 0
        max_risk = abs(price - sl) * qty if sl > 0 else 0
        max_reward = abs(tp - price) * qty if tp > 0 else 0
        rr_ratio = max_reward / max_risk if max_risk > 0 else 0

        analysis_score = info.get("analysis_score", info.get("score", 0))
        strength_lbl = self._strength_label(analysis_score)
        regime_lbl = self._regime_label(info.get("regime", ""))
        unit = self._get_unit(event.symbol)

        formatted_qty = self._format_quantity(qty, event.symbol)
        formatted_price = self._format_price(price, is_crypto)
        formatted_cost = self._format_price(price * qty, is_crypto)
        formatted_sl = self._format_price(sl, is_crypto) if sl > 0 else "--"
        formatted_tp = self._format_price(tp, is_crypto) if tp > 0 else "--"
        formatted_risk = self._format_price(max_risk, is_crypto) if max_risk > 0 else "--"
        formatted_reward = self._format_price(max_reward, is_crypto) if max_reward > 0 else "--"

        # Sign-aware direction labels so we never claim "below" when the
        # value is actually above (or vice versa). Defaults match a normal
        # long: SL below entry, TP above entry.
        sl_dir = "below" if sl < price else "above"
        tp_dir = "above" if tp > price else "below"

        lines = [
            "\U0001f7e2 <b>New Trade</b>\n",
            f"Bought <b>{_h(formatted_qty)}</b> {_h(unit)} of <b>{_h(event.symbol)}</b> at <b>{_h(formatted_price)}</b> each",
            f"Total cost: <b>{_h(formatted_cost)}</b>",
        ]

        if sl > 0 or tp > 0:
            lines.append("")
            if sl > 0:
                lines.append(f"\U0001f4c9 Stop Loss: {_h(formatted_sl)} ({sl_pct:.1f}% {sl_dir} entry)")
            if tp > 0:
                lines.append(f"\U0001f4c8 Take Profit: {_h(formatted_tp)} ({tp_pct:.1f}% {tp_dir} entry)")
            if max_risk > 0:
                lines.append(f"\U0001f4b0 If wrong, lose up to {_h(formatted_risk)} \u2014 if right, gain up to {_h(formatted_reward)}")
            if rr_ratio > 0:
                lines.append(f"\u2696\ufe0f Risk-to-Reward: 1:{rr_ratio:.1f}")

        lines.append("")
        lines.append(f"\U0001f4ca Signal strength: {_h(strength_lbl)}")
        lines.append(f"\U0001f30d Market condition: {_h(regime_lbl)}")

        text = "\n".join(lines)
        await self._send_raw(text)

    async def _on_health_alert(self, event: HealthAlertEvent) -> None:
        """Handle HealthAlertEvent -- send system health alert and store for /health."""
        self._last_health_alerts[event.check_name] = {
            "check_name": event.check_name,
            "status": event.status,
            "message": event.message,
            "time": datetime.now(UTC).strftime("%H:%M UTC"),
        }
        await self.send_alert(
            AlertType.SYSTEM_STATUS,
            message=f"Health Check Failed: {event.check_name}\n"
                    f"Status: {event.status}\n"
                    f"{event.message}",
        )

    async def _on_position_update(self, event: PositionUpdateEvent) -> None:
        """Handle PositionUpdateEvent -- send position update alert.

        "opened" is intentionally skipped because _on_order_filled already
        sends the rich TRADE_EXECUTED alert for new positions.
        """
        if event.action == "opened":
            # Already handled by _on_order_filled -- no duplicate notification.
            return

        if event.action == "closed":
            entry = self._position_entries.pop(event.symbol, None)
            # Use the most recent SELL fill price for the close price, so the
            # P&L computation reflects the actual exit (event.avg_cost is the
            # trade engine's reported cost which can be the entry on bracket
            # closes).
            sell_fill = getattr(self, "_last_sell_fill", {}).pop(event.symbol, None)
            close_price = (sell_fill or {}).get("price") or event.avg_cost
            pnl_dollars = 0.0
            pnl_percent = 0.0
            hold_str = "N/A"

            if entry:
                pnl_dollars = (close_price - entry["price"]) * entry["quantity"]
                pnl_percent = (
                    (close_price - entry["price"]) / entry["price"] * 100
                    if entry["price"] > 0
                    else 0.0
                )
                duration = datetime.now(UTC) - entry["time"]
                hold_str = self._format_hold_duration(duration)
            elif self._db is not None:
                # Fall back to DB lookup: in-memory dict is wiped on restart
                # so any close that arrives post-restart would otherwise show
                # "$+0.00 / N/A". Look at the most recently-closed Trade for
                # this symbol; if its exit_time is within the last few minutes
                # we can trust its P&L and hold_duration fields.
                try:
                    from sqlalchemy import select as _select

                    from mrmrktkt.storage.models import Trade as _Trade

                    async with self._db.session() as session:
                        result = await session.execute(
                            _select(_Trade)
                            .where(
                                _Trade.symbol == event.symbol,
                                _Trade.status == "closed",
                            )
                            .order_by(_Trade.exit_time.desc())
                            .limit(1)
                        )
                        recent = result.scalar_one_or_none()
                    if recent and recent.exit_time is not None:
                        # Only trust the DB record if it was just persisted
                        now = datetime.now(UTC)
                        exit_naive = (
                            recent.exit_time.replace(tzinfo=None)
                            if recent.exit_time.tzinfo
                            else recent.exit_time
                        )
                        now_naive = now.replace(tzinfo=None)
                        if (now_naive - exit_naive).total_seconds() < 120:
                            if recent.pnl_dollars is not None:
                                pnl_dollars = float(recent.pnl_dollars)
                            if recent.pnl_percent is not None:
                                pnl_percent = float(recent.pnl_percent)
                            if recent.hold_duration:
                                hold_str = str(recent.hold_duration)
                except Exception:
                    logger.debug("Could not load close P&L from DB", exc_info=True)

            pnl_emoji = "\U0001f4b0" if pnl_dollars >= 0 else "\U0001f4c9"

            text = (
                f"\U0001f534 <b>Position Closed</b>\n\n"
                f"Sold all <b>{_h(event.symbol)}</b>\n"
                f"{pnl_emoji} P&amp;L: <b>{self._format_pnl(pnl_dollars)}</b> ({pnl_percent:+.1f}%)\n"
                f"\u23f1 Held for {_h(hold_str)}"
            )
            await self._send_raw(text)
        else:
            # "modified" or any other action
            is_crypto = self._is_crypto(event.symbol)
            unit = self._get_unit(event.symbol)
            formatted_qty = self._format_quantity(event.quantity, event.symbol)
            formatted_price = self._format_price(event.avg_cost, is_crypto)
            await self.send_alert(
                AlertType.SYSTEM_STATUS,
                message=f"Position {event.action}: {event.symbol} "
                        f"{formatted_qty} {unit} @ {formatted_price}",
            )

    # ── Alert Sending ──

    def _account_text(self, text: str) -> str:
        """Label v2 messages with the account selected by the broker endpoint."""
        if self._v2_commands is None:
            return text
        account_type = self._v2_commands.b.config.account_type
        label = "LIVE ACCOUNT — REAL MONEY" if account_type == "live" else "PAPER ACCOUNT"
        return f"<b>{label}</b> · {text}"

    async def _send_raw(self, text: str, silent: bool = False) -> bool:
        """Return true only when Telegram accepted every HTML message part."""
        if not self._enabled:
            return False

        parts = _message_parts(self._account_text(text))
        if self._mirror is not None:
            for part in parts:
                try:
                    self._mirror(part)
                except Exception:  # noqa: BLE001 - a mirror must never interrupt Telegram
                    logger.warning("Could not schedule notification mirror")

        for part in parts:
            if not self._circuit.is_available():
                logger.warning("Telegram circuit breaker OPEN, send deferred")
                return False
            for attempt in range(3):
                try:
                    await asyncio.wait_for(
                        self._bot.send_message(
                            chat_id=self._chat_id,
                            text=part,
                            parse_mode="HTML",
                            disable_notification=silent,
                        ),
                        timeout=10.0,
                    )
                    self._circuit.record_success()
                    logger.debug("Telegram message sent")
                    break
                except BadRequest:
                    # A permanent HTTP 400 rejects this message, not the service.
                    # Do not log the server exception, which can repeat its text.
                    logger.warning("Telegram rejected message (HTTP 400 Bad Request); not retrying")
                    return False
                except TimeoutError:
                    self._circuit.record_failure()
                    logger.warning("Telegram send timed out (attempt %d/3)", attempt + 1)
                except Exception:
                    self._circuit.record_failure()
                    if attempt < 2:
                        await asyncio.sleep(1.0 * (2 ** attempt))  # 1s, 2s backoff
                    else:
                        logger.exception("Failed to send Telegram message after 3 attempts")
            else:
                return False
        return True

    async def send_alert(
        self, alert_type: AlertType, **kwargs: Any
    ) -> None:
        """Send a formatted alert to Telegram.

        Silently skips if Telegram is not enabled.
        Uses the new human-readable templates for each alert type.
        """
        if not self._enabled:
            return

        # Escape string values to prevent HTML injection
        safe_kwargs = {
            k: _h(v) if isinstance(v, str) else v
            for k, v in kwargs.items()
        }

        try:
            text = self._build_alert_text(alert_type, safe_kwargs)
        except Exception as e:  # noqa: BLE001 - preserve retired-engine fallback
            logger.warning("Failed to build alert text for %s: %s", alert_type, e)
            text = f"Alert: {alert_type.value} - {safe_kwargs}"

        await self._send_raw(text)

    def _build_alert_text(self, alert_type: AlertType, kwargs: dict) -> str:
        """Build human-readable alert text for the given alert type."""
        if alert_type == AlertType.TRADE_EXECUTED:
            # TRADE_EXECUTED is now handled directly in _on_order_filled
            # This fallback handles direct send_alert calls for backward compat
            symbol = kwargs.get("symbol", "???")
            action = kwargs.get("action", "BUY")
            qty = kwargs.get("quantity", 0)
            price = kwargs.get("price", 0)
            cost = kwargs.get("cost", 0)
            sl = kwargs.get("stop_loss", 0)
            tp = kwargs.get("take_profit", 0)
            sl_pct = kwargs.get("sl_pct", 0)
            tp_pct = kwargs.get("tp_pct", 0)
            max_risk = kwargs.get("max_risk", 0)
            max_reward = kwargs.get("max_reward", 0)
            rr_ratio = kwargs.get("rr_ratio", 0)
            score = kwargs.get("score", 0)
            regime = kwargs.get("regime", "")
            is_crypto = self._is_crypto(str(symbol))

            action_word = "Bought" if str(action).upper() == "BUY" else "Sold"
            unit = self._get_unit(str(symbol))

            lines = [
                "\U0001f7e2 <b>New Trade</b>\n",
                f"{action_word} <b>{self._format_quantity(float(qty), str(symbol))}</b> {unit} of <b>{symbol}</b> at <b>{self._format_price(float(price), is_crypto)}</b> each",
                f"Total cost: <b>{self._format_price(float(cost), is_crypto)}</b>",
            ]
            if float(sl) > 0:
                lines.append(f"\n\U0001f4c9 Stop Loss: {self._format_price(float(sl), is_crypto)} ({float(sl_pct):.1f}% below entry)")
            if float(tp) > 0:
                lines.append(f"\U0001f4c8 Take Profit: {self._format_price(float(tp), is_crypto)} ({float(tp_pct):.1f}% above entry)")
            if float(max_risk) > 0:
                lines.append(f"\U0001f4b0 If wrong, lose up to {self._format_price(float(max_risk), is_crypto)} \u2014 if right, gain up to {self._format_price(float(max_reward), is_crypto)}")
            if float(rr_ratio) > 0:
                lines.append(f"\u2696\ufe0f Risk-to-Reward: 1:{float(rr_ratio):.1f}")
            lines.append(f"\n\U0001f4ca Signal strength: {self._strength_label(float(score))}")
            lines.append(f"\U0001f30d Market condition: {self._regime_label(str(regime))}")
            return "\n".join(lines)

        elif alert_type == AlertType.POSITION_CLOSED:
            symbol = kwargs.get("symbol", "???")
            pnl = kwargs.get("pnl_dollars", 0)
            pnl_pct = kwargs.get("pnl_percent", 0)
            duration = kwargs.get("hold_duration", "N/A")
            pnl_emoji = "\U0001f4b0" if float(pnl) >= 0 else "\U0001f4c9"
            return (
                f"\U0001f534 <b>Position Closed</b>\n\n"
                f"Sold all <b>{symbol}</b>\n"
                f"{pnl_emoji} P&amp;L: <b>{self._format_pnl(float(pnl))}</b> ({float(pnl_pct):+.1f}%)\n"
                f"\u23f1 Held for {duration}"
            )

        elif alert_type == AlertType.SL_TP_HIT:
            hit_type = str(kwargs.get("hit_type", "SL"))
            symbol = kwargs.get("symbol", "???")
            price = kwargs.get("price", 0)
            pnl = kwargs.get("pnl_dollars", 0)
            duration = kwargs.get("hold_duration", "N/A")
            is_crypto = self._is_crypto(str(symbol))

            if hit_type.upper() in ("SL", "STOP_LOSS", "STOP LOSS"):
                hit_label = "Stop Loss Triggered"
                hit_lower = "stop loss"
            else:
                hit_label = "Take Profit Reached"
                hit_lower = "take profit"

            pnl_emoji = "\U0001f4b0" if float(pnl) >= 0 else "\U0001f4c9"
            return (
                f"\u26a1 <b>{hit_label}</b>\n\n"
                f"<b>{symbol}</b> hit its {hit_lower}\n"
                f"Sold at <b>{self._format_price(float(price), is_crypto)}</b>\n"
                f"{pnl_emoji} P&amp;L: <b>{self._format_pnl(float(pnl))}</b>\n"
                f"\u23f1 Held for {duration}"
            )

        elif alert_type == AlertType.DAILY_SUMMARY:
            total_pnl = kwargs.get("total_pnl", 0)
            trade_count = kwargs.get("trade_count", 0)
            win_rate = kwargs.get("win_rate", 0)
            open_positions = kwargs.get("open_positions", 0)
            return (
                f"\U0001f4ca <b>Daily Summary</b>\n\n"
                f"Today's P&amp;L: <b>{self._format_pnl(float(total_pnl))}</b>\n"
                f"Trades today: {trade_count}\n"
                f"Win rate: {float(win_rate):.1f}%\n"
                f"Open positions: {open_positions}"
            )

        elif alert_type == AlertType.COMPLIANCE_ALERT:
            symbol = kwargs.get("symbol", "???")
            message = kwargs.get("message", "")
            return (
                f"\u262a\ufe0f <b>Halal Alert</b>\n"
                f"<b>{symbol}</b> \u2014 {message}"
            )

        elif alert_type == AlertType.HIGH_IMPACT_EVENT:
            headline = kwargs.get("headline", "")
            impact_level = kwargs.get("impact_level", "")
            symbols = kwargs.get("symbols", "")
            return (
                f"\U0001f6a8 <b>Breaking News</b>\n"
                f"{headline}\n"
                f"Impact: {impact_level}\n"
                f"Affected: {symbols}"
            )

        elif alert_type == AlertType.SYSTEM_STATUS:
            message = kwargs.get("message", "")
            return (
                f"\u2699\ufe0f <b>System Status</b>\n"
                f"{message}"
            )

        # Fallback
        return f"Alert: {alert_type.value} - {kwargs}"

    async def send_daily_summary(
        self,
        total_pnl: float,
        trade_count: int,
        win_rate: float,
        open_positions: int,
    ) -> None:
        """Send the daily performance summary."""
        await self.send_alert(
            AlertType.DAILY_SUMMARY,
            total_pnl=total_pnl,
            trade_count=trade_count,
            win_rate=win_rate,
            open_positions=open_positions,
        )

    # ── Command Handling (incoming bot commands) ──

    def set_broker(self, broker: Any) -> None:
        """Set the broker reference for command handlers."""
        self._broker = broker

    def set_crypto_broker(self, broker: Any) -> None:
        """Set the crypto broker reference for command handlers."""
        self._crypto_broker = broker

    def set_db(self, db: Any) -> None:
        """Set the database reference for command handlers."""
        self._db = db
        control = getattr(self, "_trading_control", None)
        if control is not None:
            control.db = db

    def set_sleeve_monitor(self, monitor: Any) -> None:
        self._sleeve_monitor = monitor
        self._shared_control().attach(ledger=monitor.ledger, monitor=monitor)

    def set_hunt_reporting(self, reporting: Any) -> None:
        self._hunt_reporting = reporting

    def set_v2_context(self, bootstrap) -> None:
        """Keep shared references; bootstrap finishes the v2 components later."""
        from mrmrktkt.dashboard.telegram_commands import V2Commands

        self._v2_commands = V2Commands(bootstrap, self)
        self._system_state = bootstrap.system_state

    async def reply(self, update, message) -> None:
        """The only v2 reply transport; failure text never contains exceptions."""
        from mrmrktkt.dashboard import messages

        if not self._is_command_allowed(update):
            return
        try:
            for part in _message_parts(self._account_text(message.html)):
                if part:
                    await asyncio.wait_for(update.message.reply_text(part, parse_mode="HTML"), 5)
        except Exception:
            logger.exception("Telegram command reply failed")
            failure = messages.cmd_unauthorized_and_errors(messages.CmdUnauthorizedAndErrorsFacts())
            plain = _html.unescape(re.sub(r"<[^>]+>", "", self._account_text(failure.html)))
            try:
                await asyncio.wait_for(update.message.reply_text(plain), 5)
            except Exception:
                logger.exception("Telegram plain failure reply failed")

    @staticmethod
    def _command_error(exc: Exception | None = None):
        from mrmrktkt.dashboard import messages

        return messages.cmd_unauthorized_and_errors(messages.CmdUnauthorizedAndErrorsFacts(
            cause_code=getattr(exc, "cause_code", "unknown")))

    async def _command_message(self, command: str, args: list[str]):
        if self._v2_commands is None:
            return self._command_error()
        if self._v2_commands.changes_control(command):
            # The bot's writer owns controls; only this caller's wait is bounded.
            return await self._v2_commands.execute(command, args)
        return await asyncio.wait_for(self._v2_commands.execute(command, args), 5)

    async def run_command(self, command: str, args: list[str]) -> str:
        """Return account-labelled HTML for a caller that already verified the owner."""
        try:
            message = await self._command_message(command, args)
        except Exception as exc:  # noqa: BLE001 - return safe HTML without logging command data
            logger.warning("Command facts failed (%s)", type(exc).__name__)
            message = self._command_error(exc)
        return self._account_text(message.html)

    async def _cmd_v2(self, update, context, *, command=None) -> None:
        if not self._is_command_allowed(update):
            return
        try:
            text = getattr(update.message, "text", "") or ""
            parts = text.split()
            command = command or (parts[0].removeprefix("/").split("@", 1)[0].lower() if parts else "")
            args = getattr(context, "args", None)
            if args is None:
                args = parts[1:]
            message = await self._command_message(command, args)
        except Exception as exc:
            logger.exception("Telegram command facts failed")
            message = self._command_error(exc)
        await self.reply(update, message)

    async def _polling_error(self, update, context):
        logger.error("Telegram polling callback failed", exc_info=getattr(context, "error", None))
        if update is not None and self._is_command_allowed(update):
            from mrmrktkt.dashboard import messages

            await self.reply(update, messages.cmd_unauthorized_and_errors(messages.CmdUnauthorizedAndErrorsFacts()))

    async def refresh_command_menu(self) -> None:
        """Only successful registrations advance the remembered setting."""
        if self._v2_commands is None:
            return
        from mrmrktkt.dashboard.telegram_commands import MENU

        hunting = self._v2_commands.hunting_enabled
        if hunting == self._menu_hunting:
            return
        commands = list(MENU)
        if hunting:
            commands.append(("hunting", "Your ideas and the AI's day"))
        try:
            bot = getattr(getattr(self, "_app", None), "bot", None) or self._bot
            await asyncio.wait_for(bot.set_my_commands(commands), 5)
            self._menu_hunting = hunting
        except Exception:
            logger.exception("Telegram command menu registration failed")

    async def _refresh_menu_loop(self):
        while True:
            await asyncio.sleep(60)
            await self.refresh_command_menu()

    def set_paused(self, paused: bool) -> None:
        """Submit the owner intent without transferring work to the caller."""
        self._shared_control().request("bot", paused)

    def set_trading_control(self, control) -> None:
        self._trading_control = control

    def _shared_control(self):
        from mrmrktkt.dashboard.controls import TradingControl

        if getattr(self, "_trading_control", None) is None:
            self._trading_control = TradingControl(paused=self.paused, db=getattr(self, "_db", None))
        return self._trading_control

    def set_system_state(self, state: dict) -> None:
        """Update system state for /status command.

        Called by the main trading loop to keep the bot informed of
        market phase, regime, VIX, ML status, and last scan time.
        """
        self._system_state = state

    @property
    def paused(self) -> bool:
        control = getattr(self, "_trading_control", None)
        return control.paused if control is not None else getattr(self, "_paused", False)

    def _is_authorized(self, update: Any) -> bool:
        """Check if the incoming message is from the authorized chat."""
        return str(getattr(getattr(update, "effective_chat", None), "id", "")) == str(self._chat_id)

    def _is_command_allowed(self, update: Any) -> bool:
        """Accept only original owner messages addressed to this running bot."""
        if not self._is_authorized(update):
            return False
        if any(getattr(update, field, None) is not None for field in (
            "edited_message", "channel_post", "edited_channel_post",
        )):
            return False
        message = getattr(update, "message", None)
        if message is None:
            return False  # Edited messages and channel posts have separate fields.
        if any(getattr(message, field, None) is not None for field in (
            "forward_origin", "forward_date", "forward_from", "forward_from_chat",
            "forward_sender_name", "forward_from_message_id", "forward_signature",
        )):
            return False
        text = getattr(message, "text", None)
        token = text.split()[0] if isinstance(text, str) and text.split() else ""
        if "@" in token:
            username = token.split("@", 1)[1]
            try:
                bot = getattr(getattr(self, "_app", None), "bot", None) or self._bot
                own_username = bot.username
            except (AttributeError, RuntimeError):
                return False
            if not isinstance(own_username, str) or username.casefold() != own_username.casefold():
                return False
        return True

    async def start_polling(self) -> None:
        """Start listening for incoming bot commands.

        Runs the telegram bot polling loop as a background task.
        Must be called after the event loop is running.
        """
        if not self._enabled or Application is None:
            return

        app = Application.builder().token(self._token).concurrent_updates(True).build()

        if self._v2_commands is not None:
            names = ("money", "stocks", "crypto", "trades", "health", "pause", "resume", "help", "start",
                     "hunting", "status", "today", "performance", "sleeves", "positions", "pause_sleeve",
                     "resume_sleeve", "theses", "judge", "thesis", "signals", "pause_hold", "pause_crypto",
                     "pause_hunting", "resume_hold", "resume_crypto", "resume_hunting")
            names += ("inbox",)
            app.add_handler(CommandHandler(names, self._cmd_v2))
            app.add_handler(MessageHandler(filters.Regex(r"^/idea_[0-9]+(?:@[A-Za-z0-9_]+)?(?:\s|$)"), self._cmd_v2))
            app.add_handler(MessageHandler(filters.COMMAND, self._cmd_v2))
            app.add_error_handler(self._polling_error)
        else:
            app.add_handler(CommandHandler("status", self._cmd_status))
            app.add_handler(CommandHandler("today", self._cmd_today))
            app.add_handler(CommandHandler("positions", self._cmd_positions))
            app.add_handler(CommandHandler("pause", self._cmd_pause))
            app.add_handler(CommandHandler("resume", self._cmd_resume))
            app.add_handler(CommandHandler("help", self._cmd_help))
            app.add_handler(CommandHandler("crypto", self._cmd_crypto))
            app.add_handler(CommandHandler("signals", self._cmd_signals))
            app.add_handler(CommandHandler("performance", self._cmd_performance))
            app.add_handler(CommandHandler("health", self._cmd_health))
            app.add_handler(CommandHandler("sleeves", self._cmd_sleeves))
            app.add_handler(CommandHandler("pause_sleeve", self._cmd_pause_sleeve))
            app.add_handler(CommandHandler("resume_sleeve", self._cmd_resume_sleeve))
            app.add_handler(CommandHandler("theses", self._cmd_theses))
            app.add_handler(CommandHandler("thesis", self._cmd_thesis))
            app.add_handler(CommandHandler("judge", self._cmd_judge))
        self._app = app
        await app.initialize()
        await app.start()
        if self._v2_commands is not None:
            await self.refresh_command_menu()
            self._menu_task = asyncio.create_task(self._refresh_menu_loop())
        await app.updater.start_polling(drop_pending_updates=True)
        logger.info("Telegram bot polling started")

    async def stop_polling(self) -> None:
        """Stop the telegram bot polling loop."""
        if self._menu_task is not None:
            self._menu_task.cancel()
            await asyncio.gather(self._menu_task, return_exceptions=True)
            self._menu_task = None
        app = getattr(self, "_app", None)
        if app is not None:
            await app.updater.stop()
            await app.stop()
            await app.shutdown()
            logger.info("Telegram bot polling stopped")

    # ── /status ──

    async def _cmd_status(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="status")
            return
        if not self._is_command_allowed(update):
            return
        broker = getattr(self, "_broker", None)
        if broker is None:
            await update.message.reply_text("\u26a0\ufe0f Broker not connected")
            return
        try:
            account = await broker.get_account()
            positions = await broker.get_positions()
            paused = "\u23f8\ufe0f PAUSED" if self.paused else "\u25b6\ufe0f ACTIVE"

            # Calculate total unrealized P&L from positions
            total_pnl = sum(p.unrealized_pnl for p in positions)
            pnl_pct = (
                (total_pnl / account.net_liquidation * 100)
                if account.net_liquidation > 0
                else 0
            )

            # System state from trading engine
            state = self._system_state
            market_phase = state.get("market_phase", "--")
            regime = state.get("regime", "--")
            vix = state.get("vix", 0)
            ml_status = "Ready" if state.get("ml_trained") else "Cold Start"
            last_scan = state.get("last_scan", "--")

            text = (
                f"\U0001f4ca <b>System Status</b> {paused}\n"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n\n"
                f"\U0001f4b0 <b>Stock Account</b>\n"
                f"  Net Liq: <code>${account.net_liquidation:,.2f}</code>\n"
                f"  Cash: <code>${account.cash_balance:,.2f}</code>\n"
                f"  Unrealized: <code>{self._format_pnl(total_pnl)}</code> ({pnl_pct:+.1f}%)\n"
                f"  Positions: {len(positions)}\n"
            )

            # Crypto account (if available)
            crypto_broker = self._crypto_broker
            if crypto_broker is not None:
                try:
                    crypto_account = await crypto_broker.get_account()
                    crypto_positions = await crypto_broker.get_positions()
                    crypto_pnl = sum(p.unrealized_pnl for p in crypto_positions)
                    text += (
                        f"\n\U0001f4b0 <b>Crypto Account</b>\n"
                        f"  Balance: <code>${crypto_account.net_liquidation:,.2f}</code>\n"
                        f"  Unrealized: <code>{self._format_pnl(crypto_pnl)}</code>\n"
                        f"  Positions: {len(crypto_positions)}\n"
                    )
                except Exception as e:  # noqa: BLE001 - preserve retired-engine fallback
                    text += f"\n\U0001f4b0 <b>Crypto</b>: Error - {_h(str(e))}\n"

            phase_label = self._market_phase_label(market_phase)
            regime_label = self._regime_label(regime) if regime != "--" else "--"

            text += (
                f"\n\U0001f30d <b>Market</b>\n"
                f"  Phase: {_h(phase_label)}\n"
                f"  Regime: {_h(regime_label)}\n"
                f"  VIX: {vix:.1f}\n\n"
                f"\U0001f916 <b>ML</b>: {_h(ml_status)}\n"
                f"\U0001f4e1 Last Scan: {_h(str(last_scan))}"
            )
            await update.message.reply_text(text, parse_mode="HTML")
        except Exception as e:  # noqa: BLE001 - preserve retired-engine fallback
            await update.message.reply_text(f"\u274c Error: {e}")

    # ── /today ──

    async def _cmd_today(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="today")
            return
        if not self._is_command_allowed(update):
            return
        broker = getattr(self, "_broker", None)
        if broker is None:
            await update.message.reply_text("\u26a0\ufe0f Broker not connected")
            return
        try:
            account = await broker.get_account()
            positions = await broker.get_positions()

            stock_unrealized = sum(p.unrealized_pnl for p in positions)
            stock_realized = account.realized_pnl

            text = (
                f"\U0001f4c8 <b>Today's Summary</b>\n"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n\n"
                f"\U0001f4b0 <b>Stocks</b>\n"
                f"  Unrealized: <code>{self._format_pnl(stock_unrealized)}</code>\n"
                f"  Realized: <code>{self._format_pnl(stock_realized)}</code>\n"
            )

            crypto_unrealized = 0.0
            crypto_realized = 0.0
            crypto_positions_count = 0
            crypto_broker = self._crypto_broker
            if crypto_broker is not None:
                try:
                    crypto_account = await crypto_broker.get_account()
                    crypto_pos = await crypto_broker.get_positions()
                    crypto_unrealized = sum(p.unrealized_pnl for p in crypto_pos)
                    crypto_realized = crypto_account.realized_pnl
                    crypto_positions_count = len(crypto_pos)

                    text += (
                        f"\n\U0001f4b0 <b>Crypto</b>\n"
                        f"  Unrealized: <code>{self._format_pnl(crypto_unrealized)}</code>\n"
                        f"  Realized: <code>{self._format_pnl(crypto_realized)}</code>\n"
                    )
                except Exception:  # noqa: BLE001 - preserve retired-engine fallback
                    text += "\n\U0001f4b0 <b>Crypto</b>: unavailable\n"

            total_unrealized = stock_unrealized + crypto_unrealized
            total_realized = stock_realized + crypto_realized
            combined = total_unrealized + total_realized

            text += (
                f"\n\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n"
                f"Combined P&amp;L: <code>{self._format_pnl(combined)}</code>\n"
                f"Open Positions: {len(positions) + crypto_positions_count}\n"
                f"Net Liquidation: <code>${account.net_liquidation:,.2f}</code>"
            )
            await update.message.reply_text(text, parse_mode="HTML")
        except Exception as e:  # noqa: BLE001 - preserve retired-engine fallback
            await update.message.reply_text(f"\u274c Error: {e}")

    # ── /positions ──

    async def _cmd_positions(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="positions")
            return
        if not self._is_command_allowed(update):
            return
        broker = getattr(self, "_broker", None)
        if broker is None:
            await update.message.reply_text("\u26a0\ufe0f Broker not connected")
            return
        try:
            positions = await broker.get_positions()

            # Collect crypto positions too
            crypto_positions = []
            crypto_broker = self._crypto_broker
            if crypto_broker is not None:
                try:
                    crypto_positions = await crypto_broker.get_positions()
                except Exception:  # noqa: BLE001, S110 - preserve retired-engine fallback
                    pass

            if not positions and not crypto_positions:
                await update.message.reply_text("\U0001f4ed No open positions")
                return

            lines = ["\U0001f4cb <b>Open Positions</b>\n"]
            total_pnl = 0.0

            # Stock positions
            if positions:
                lines.append("<b>Stocks</b>")
                for p in positions:
                    pnl_emoji = "\U0001f7e2" if p.unrealized_pnl >= 0 else "\U0001f534"
                    pnl_pct = (
                        (p.unrealized_pnl / (p.avg_cost * p.quantity) * 100)
                        if p.avg_cost > 0 and p.quantity > 0
                        else 0
                    )
                    # Check for SL/TP info
                    sig_info = self._pending_signal_info.get(p.symbol, {})
                    entry_info = self._position_entries.get(p.symbol, {})
                    sl = sig_info.get("stop_loss", entry_info.get("stop_loss", 0))
                    tp = sig_info.get("take_profit", entry_info.get("take_profit", 0))

                    line = (
                        f"{pnl_emoji} <b>{_h(p.symbol)}</b>\n"
                        f"  {self._format_quantity(p.quantity, p.symbol)} shares @ {self._format_price(p.avg_cost)}\n"
                        f"  P&amp;L: <code>{self._format_pnl(p.unrealized_pnl)}</code> ({pnl_pct:+.1f}%)\n"
                        f"  Value: ${p.market_value:,.2f}"
                    )
                    if sl > 0 or tp > 0:
                        sl_str = self._format_price(sl) if sl > 0 else "--"
                        tp_str = self._format_price(tp) if tp > 0 else "--"
                        line += f"\n  SL: {sl_str} | TP: {tp_str}"
                    lines.append(line)
                    total_pnl += p.unrealized_pnl

            # Crypto positions
            if crypto_positions:
                lines.append("\n<b>Crypto</b>")
                for p in crypto_positions:
                    pnl_emoji = "\U0001f7e2" if p.unrealized_pnl >= 0 else "\U0001f534"
                    pnl_pct = (
                        (p.unrealized_pnl / (p.avg_cost * p.quantity) * 100)
                        if p.avg_cost > 0 and p.quantity > 0
                        else 0
                    )
                    unit = self._get_unit(p.symbol)
                    is_crypto = True

                    sig_info = self._pending_signal_info.get(p.symbol, {})
                    entry_info = self._position_entries.get(p.symbol, {})
                    sl = sig_info.get("stop_loss", entry_info.get("stop_loss", 0))
                    tp = sig_info.get("take_profit", entry_info.get("take_profit", 0))

                    line = (
                        f"{pnl_emoji} <b>{_h(p.symbol)}</b>\n"
                        f"  {self._format_quantity(p.quantity, p.symbol)} {_h(unit)} @ {self._format_price(p.avg_cost, is_crypto)}\n"
                        f"  P&amp;L: <code>{self._format_pnl(p.unrealized_pnl)}</code> ({pnl_pct:+.1f}%)\n"
                        f"  Value: ${p.market_value:,.2f}"
                    )
                    if sl > 0 or tp > 0:
                        sl_str = self._format_price(sl, is_crypto) if sl > 0 else "--"
                        tp_str = self._format_price(tp, is_crypto) if tp > 0 else "--"
                        line += f"\n  SL: {sl_str} | TP: {tp_str}"
                    lines.append(line)
                    total_pnl += p.unrealized_pnl

            lines.append(
                "\n\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501"
                "\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501"
            )
            lines.append(f"Total P&amp;L: <code>{self._format_pnl(total_pnl)}</code>")
            await update.message.reply_text("\n".join(lines), parse_mode="HTML")
        except Exception as e:  # noqa: BLE001 - preserve retired-engine fallback
            await update.message.reply_text(f"\u274c Error: {e}")

    # ── /pause ──

    async def _cmd_pause(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="pause")
            return
        if not self._is_command_allowed(update):
            return
        from mrmrktkt.dashboard.controls import set_global_paused

        result = await set_global_paused(self._shared_control(), True)
        if result.get("superseded") or result.get("in_progress"):
            await update.message.reply_text(result["detail"])
            return
        warning = (" Buying is paused, but it is not saved yet. Saving is being retried."
                   if not result["persistent"] else "")
        await update.message.reply_text(
            "\u23f8\ufe0f Trading paused. Use /resume to restart." + warning
        )
        await self.send_alert(
            AlertType.SYSTEM_STATUS, message="Trading PAUSED by user"
        )

    # ── /resume ──

    async def _cmd_resume(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="resume")
            return
        if not self._is_command_allowed(update):
            return
        from mrmrktkt.dashboard.controls import set_global_paused

        result = await set_global_paused(self._shared_control(), False)
        if result["state"] != "running" or result.get("detail"):
            await update.message.reply_text(result["detail"])
            return
        await update.message.reply_text("\u25b6\ufe0f Trading resumed.")
        await self.send_alert(
            AlertType.SYSTEM_STATUS, message="Trading RESUMED by user"
        )

    async def _sleeve_commands_ready(self, update: Any):
        if not self._is_command_allowed(update):
            return None
        monitor = getattr(self, "_sleeve_monitor", None)
        if monitor is None or not await monitor.ledger.is_initialised():
            await update.message.reply_text("V2 sleeves are unavailable or not initialised.")
            return None
        return monitor

    async def _cmd_sleeves(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="sleeves")
            return
        monitor = await self._sleeve_commands_ready(update)
        if monitor is None:
            return
        from mrmrktkt.sleeves.monitor import format_sleeves

        await update.message.reply_text(format_sleeves(await monitor.summaries()))

    async def _change_sleeve_state(self, update: Any, context: Any, resume: bool) -> None:
        if not self._is_command_allowed(update):
            return
        monitor = getattr(self, "_sleeve_monitor", None)
        if monitor is None:
            await update.message.reply_text("V2 sleeves are unavailable or not initialised.")
            return
        args = getattr(context, "args", None) or []
        command = "resume_sleeve" if resume else "pause_sleeve"
        if len(args) != 1 or args[0] not in ("hold", "hunt", "crypto"):
            await update.message.reply_text(f"Usage: /{command} hold|hunt|crypto")
            return
        name = args[0]
        try:
            from mrmrktkt.dashboard.controls import change_sleeve_state

            result = await change_sleeve_state(monitor, name, resume=resume)
            if result.get("started") is False:
                reply = "V2 sleeves are unavailable or not initialised."
            elif result.get("status") in {"in_progress", "superseded", "failed", "not_paused"} or (
                resume and result["state"] != "active"
            ):
                reply = result["detail"]
            elif resume:
                value = result["value"]
                reply = (f"{name} resumed. Peak reset to current value ${value:,.2f}; "
                         "the drawdown rule starts from this value.")
            else:
                reply = f"{name} paused (manual). Existing exits remain enabled; new buys disabled."
                if not result["persistent"]:
                    reply += " It is not saved yet. Saving is being retried."
        except Exception as exc:  # noqa: BLE001 - report command failures without changing trading state
            logger.warning("Sleeve command failed: %s", exc)
            reply = f"Cannot {command.replace('_', ' ')}: {exc}"
        await update.message.reply_text(reply)

    async def _cmd_pause_sleeve(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="pause_sleeve")
            return
        await self._change_sleeve_state(update, context, resume=False)

    async def _cmd_resume_sleeve(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="resume_sleeve")
            return
        await self._change_sleeve_state(update, context, resume=True)

    async def _hunt_commands_ready(self, update: Any):
        if not self._is_command_allowed(update):
            return None
        reporting = getattr(self, "_hunt_reporting", None)
        if reporting is None or not reporting.enabled:
            await update.message.reply_text("The hunting sleeve is off.")
            return None
        return reporting

    async def _cmd_theses(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="theses")
            return
        reporting = await self._hunt_commands_ready(update)
        if reporting is not None:
            await update.message.reply_text(
                _h(await reporting.theses_message(datetime.now(UTC))), parse_mode="HTML",
            )

    async def _cmd_thesis(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="thesis")
            return
        reporting = await self._hunt_commands_ready(update)
        if reporting is None:
            return
        args = getattr(context, "args", None) or []
        try:
            if len(args) != 1:
                raise ValueError
            thesis_id = int(args[0])
        except (ValueError, TypeError):
            await update.message.reply_text("Usage: /thesis &lt;id&gt;", parse_mode="HTML")
            return
        try:
            reply = await reporting.thesis_message(thesis_id)
        except KeyError:
            reply = "Unknown thesis id."
        await update.message.reply_text(_h(reply), parse_mode="HTML")

    async def _cmd_judge(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="judge")
            return
        reporting = await self._hunt_commands_ready(update)
        if reporting is not None:
            await update.message.reply_text(
                _h(await reporting.judge_message(datetime.now(UTC))), parse_mode="HTML",
            )

    # ── /help ──

    async def _cmd_help(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="help")
            return
        if not self._is_command_allowed(update):
            return
        text = (
            "\U0001f916 <b>Tharwa Bot Commands</b>\n\n"
            "/status \u2014 System status, account, market info\n"
            "/today \u2014 Today's P&amp;L summary (stocks + crypto)\n"
            "/positions \u2014 All open positions with P&amp;L\n"
            "/crypto \u2014 Crypto-specific status and positions\n"
            "/signals \u2014 Recent trading signals\n"
            "/performance \u2014 Performance overview\n"
            "/health \u2014 System health check\n"
            "/pause \u2014 Pause trading\n"
            "/resume \u2014 Resume trading\n"
            "/sleeves \u2014 Sleeve values, returns, crypto positions and states\n"
            "/pause_sleeve hold|hunt|crypto \u2014 Pause sleeve buys\n"
            "/resume_sleeve hold|hunt|crypto \u2014 Resume and reset peak\n"
            "/theses \u2014 Open and waiting hunting theses\n"
            "/thesis &lt;id&gt; \u2014 Thesis text and events\n"
            "/judge \u2014 Today's judge runs, errors and spend\n"
            "/help \u2014 Show this message"
        )
        await update.message.reply_text(text, parse_mode="HTML")

    # ── /crypto ──

    async def _cmd_crypto(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="crypto")
            return
        if not self._is_command_allowed(update):
            return

        crypto_broker = self._crypto_broker
        if crypto_broker is None:
            await update.message.reply_text("\U0001f4b0 Crypto trading is not enabled")
            return

        try:
            account = await crypto_broker.get_account()
            positions = await crypto_broker.get_positions()
            total_pnl = sum(p.unrealized_pnl for p in positions)

            text = (
                f"\U0001f4b0 <b>Crypto Status</b>\n"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n\n"
                f"Balance: <code>${account.net_liquidation:,.2f}</code>\n"
                f"Unrealized P&amp;L: <code>{self._format_pnl(total_pnl)}</code>\n"
                f"Open Positions: {len(positions)}\n"
            )

            # Fear & Greed from system state
            state = self._system_state
            fng = state.get("fear_greed")
            if fng:
                text += f"Fear &amp; Greed: {fng}\n"

            if positions:
                text += "\n<b>Positions</b>\n"
                for p in positions:
                    pnl_emoji = "\U0001f7e2" if p.unrealized_pnl >= 0 else "\U0001f534"
                    pnl_pct = (
                        (p.unrealized_pnl / (p.avg_cost * p.quantity) * 100)
                        if p.avg_cost > 0 and p.quantity > 0
                        else 0
                    )
                    unit = self._get_unit(p.symbol)
                    text += (
                        f"{pnl_emoji} <b>{_h(p.symbol)}</b>\n"
                        f"  {self._format_quantity(p.quantity, p.symbol)} {_h(unit)} @ {self._format_price(p.avg_cost, True)}\n"
                        f"  P&amp;L: <code>{self._format_pnl(p.unrealized_pnl)}</code> ({pnl_pct:+.1f}%)\n"
                    )

            # Recent crypto signals
            crypto_signals = [s for s in self._recent_signals if self._is_crypto(s.get("symbol", ""))]
            if crypto_signals:
                text += "\n<b>Recent Signals</b>\n"
                for s in crypto_signals[-5:]:
                    text += f"  {_h(s['symbol'])} \u2014 {_h(s['strength'])} ({_h(s['time'])})\n"

            await update.message.reply_text(text, parse_mode="HTML")
        except Exception as e:  # noqa: BLE001 - preserve retired-engine fallback
            await update.message.reply_text(f"\u274c Error: {e}")

    # ── /signals ──

    async def _cmd_signals(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="signals")
            return
        if not self._is_command_allowed(update):
            return

        if not self._recent_signals:
            await update.message.reply_text("\U0001f4e1 No recent signals")
            return

        lines = ["\U0001f4e1 <b>Recent Signals</b>\n"]
        for s in self._recent_signals[-10:]:
            symbol = s.get("symbol", "???")
            strength = s.get("strength", "--")
            action = s.get("action", "")
            time_str = s.get("time", "")
            regime = s.get("regime", "")

            action_label = "BUY" if "buy" in str(action).lower() else "SELL" if "sell" in str(action).lower() else action
            regime_short = self._regime_label(regime) if regime else ""

            line = f"<b>{_h(symbol)}</b> \u2014 {_h(action_label)} ({_h(strength)})"
            if regime_short:
                line += f" | {_h(regime_short)}"
            line += f" [{_h(time_str)}]"
            lines.append(line)

        await update.message.reply_text("\n".join(lines), parse_mode="HTML")

    # ── /performance ──

    async def _cmd_performance(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="performance")
            return
        if not self._is_command_allowed(update):
            return

        broker = getattr(self, "_broker", None)
        if broker is None:
            await update.message.reply_text("\u26a0\ufe0f Broker not connected")
            return

        try:
            account = await broker.get_account()
            positions = await broker.get_positions()

            stock_pnl = sum(p.unrealized_pnl for p in positions)
            stock_value = sum(p.market_value for p in positions)

            crypto_pnl = 0.0
            crypto_value = 0.0
            crypto_positions_count = 0
            crypto_balance = 0.0
            crypto_broker = self._crypto_broker
            if crypto_broker is not None:
                try:
                    crypto_account = await crypto_broker.get_account()
                    crypto_pos = await crypto_broker.get_positions()
                    crypto_pnl = sum(p.unrealized_pnl for p in crypto_pos)
                    crypto_value = sum(p.market_value for p in crypto_pos)
                    crypto_positions_count = len(crypto_pos)
                    crypto_balance = crypto_account.net_liquidation
                except Exception:  # noqa: BLE001, S110 - preserve retired-engine fallback
                    pass

            total_deployed = stock_value + crypto_value
            total_available = account.cash_balance + (crypto_balance - crypto_value if crypto_balance > crypto_value else 0)
            total_pnl = stock_pnl + crypto_pnl
            total_positions = len(positions) + crypto_positions_count

            # Deployment percentage
            total_capital = account.net_liquidation + crypto_balance
            deploy_pct = (total_deployed / total_capital * 100) if total_capital > 0 else 0

            text = (
                f"\U0001f4ca <b>Performance Overview</b>\n"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501"
                f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n\n"
                f"Open P&amp;L: <code>{self._format_pnl(total_pnl)}</code>\n"
                f"Total Positions: {total_positions}\n\n"
                f"<b>Capital Deployment</b>\n"
                f"  Deployed: <code>${total_deployed:,.2f}</code> ({deploy_pct:.1f}%)\n"
                f"  Available: <code>${total_available:,.2f}</code>\n"
            )

            if len(positions) > 0:
                text += f"\n<b>Stocks</b>: {len(positions)} positions, P&amp;L: <code>{self._format_pnl(stock_pnl)}</code>"
            if crypto_positions_count > 0:
                text += f"\n<b>Crypto</b>: {crypto_positions_count} positions, P&amp;L: <code>{self._format_pnl(crypto_pnl)}</code>"

            await update.message.reply_text(text, parse_mode="HTML")
        except Exception as e:  # noqa: BLE001 - preserve retired-engine fallback
            await update.message.reply_text(f"\u274c Error: {e}")

    # ── /health ──

    async def _cmd_health(self, update: Any, context: Any) -> None:
        if self._v2_commands is not None:
            await self._cmd_v2(update, context, command="health")
            return
        if not self._is_command_allowed(update):
            return

        state = self._system_state
        paused = "\u23f8\ufe0f PAUSED" if self.paused else "\u25b6\ufe0f ACTIVE"

        lines = [f"\U0001f3e5 <b>System Health</b> {paused}\n"]

        # ML status
        ml_status = "Ready" if state.get("ml_trained") else "Cold Start"
        lines.append(f"\U0001f916 ML: {_h(ml_status)}")

        # Market phase
        market_phase = state.get("market_phase", "--")
        lines.append(f"\U0001f30d Market: {_h(self._market_phase_label(market_phase))}")

        # Last scan
        last_scan = state.get("last_scan", "--")
        lines.append(f"\U0001f4e1 Last Scan: {_h(str(last_scan))}")

        # Health alerts
        if self._last_health_alerts:
            lines.append("\n<b>Recent Health Alerts</b>")
            for name, alert in self._last_health_alerts.items():
                status_emoji = "\u274c" if alert["status"] != "healthy" else "\u2705"
                lines.append(
                    f"{status_emoji} {_h(name)}: {_h(alert['status'])} ({_h(alert['time'])})"
                )
                if alert.get("message"):
                    lines.append(f"  {_h(alert['message'][:100])}")
        else:
            lines.append("\n\u2705 No health alerts")

        # Broker connectivity
        broker = getattr(self, "_broker", None)
        if broker is not None:
            try:
                await broker.get_account()
                lines.append("\n\u2705 Stock broker: Connected")
            except Exception:  # noqa: BLE001 - preserve retired-engine fallback
                lines.append("\n\u274c Stock broker: Disconnected")
        else:
            lines.append("\n\u26a0\ufe0f Stock broker: Not configured")

        crypto_broker = self._crypto_broker
        if crypto_broker is not None:
            try:
                await crypto_broker.get_account()
                lines.append("\u2705 Crypto broker: Connected")
            except Exception:  # noqa: BLE001 - preserve retired-engine fallback
                lines.append("\u274c Crypto broker: Disconnected")
        else:
            lines.append("\u26a0\ufe0f Crypto broker: Not configured")

        await update.message.reply_text("\n".join(lines), parse_mode="HTML")
