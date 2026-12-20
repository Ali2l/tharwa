# tests/test_telegram.py
"""Tests for Telegram bot notifications with mocked bot (no real connection)."""
import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree

import pytest
from telegram.error import BadRequest

from mrmrktkt.core.circuit_breaker import CircuitState
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.dashboard.telegram import AlertType, TelegramNotifier
from mrmrktkt.execution.manager import OrderFilledEvent, PositionUpdateEvent


@pytest.fixture
def event_bus():
    return EventBus()


@pytest.fixture
def mock_bot():
    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=MagicMock(message_id=1))
    return bot


@pytest.fixture
def notifier(event_bus, mock_bot):
    with patch("mrmrktkt.dashboard.telegram.Bot", return_value=mock_bot):
        n = TelegramNotifier(
            token="fake-token-123",
            chat_id="12345",
            event_bus=event_bus,
        )
        n._bot = mock_bot
        return n


@pytest.mark.asyncio
async def test_send_alert_trade_executed(notifier, mock_bot):
    """Send a trade executed alert."""
    await notifier.send_alert(
        AlertType.TRADE_EXECUTED,
        symbol="AAPL",
        action="BUY",
        price=195.50,
        quantity=25,
        cost=4887.50,
        stop_loss=185.00,
        take_profit=215.00,
        sl_pct=5.4,
        tp_pct=10.0,
        max_risk=262.50,
        max_reward=487.50,
        rr_ratio=1.9,
        score=0.72,
        strength="RSI+MACD bullish",
        regime="TRENDING_UP",
        sentiment="positive",
        style_decision="SWING: VIX=18 (moderate)",
        strategy="momentum",
    )
    mock_bot.send_message.assert_called_once()
    msg = mock_bot.send_message.call_args[1]["text"]
    assert "AAPL" in msg
    assert "Bought" in msg
    assert "195.50" in msg


@pytest.mark.asyncio
async def test_send_alert_position_closed(notifier, mock_bot):
    """Send a position closed alert with P&L."""
    await notifier.send_alert(
        AlertType.POSITION_CLOSED,
        symbol="MSFT",
        pnl_dollars=320.50,
        pnl_percent=2.1,
        hold_duration="3d 4h",
    )
    mock_bot.send_message.assert_called_once()
    msg = mock_bot.send_message.call_args[1]["text"]
    assert "MSFT" in msg
    assert "320.50" in msg


@pytest.mark.asyncio
async def test_send_daily_summary(notifier, mock_bot):
    """Send a daily summary."""
    await notifier.send_daily_summary(
        total_pnl=450.25,
        trade_count=8,
        win_rate=62.5,
        open_positions=3,
    )
    mock_bot.send_message.assert_called_once()
    msg = mock_bot.send_message.call_args[1]["text"]
    assert "450.25" in msg
    assert "62.5" in msg


@pytest.mark.asyncio
async def test_event_bus_subscription_order_filled(notifier, event_bus, mock_bot):
    """OrderFilledEvent triggers a Telegram alert and stores entry info."""
    notifier.subscribe()
    await event_bus.publish(OrderFilledEvent(
        symbol="GOOGL",
        action="buy",
        order_id="ord-001",
        filled_quantity=10,
        filled_price=178.30,
    ))
    mock_bot.send_message.assert_called_once()
    msg = mock_bot.send_message.call_args[1]["text"]
    assert "GOOGL" in msg
    # Verify entry info was stored for P&L tracking
    assert "GOOGL" in notifier._position_entries
    assert notifier._position_entries["GOOGL"]["price"] == 178.30
    assert notifier._position_entries["GOOGL"]["quantity"] == 10


@pytest.mark.asyncio
async def test_event_bus_subscription_position_update_closed(notifier, event_bus, mock_bot):
    """PositionUpdateEvent with action=closed triggers a Telegram alert."""
    notifier.subscribe()
    await event_bus.publish(PositionUpdateEvent(
        symbol="TSLA",
        action="closed",
        quantity=5,
        avg_cost=245.00,
    ))
    mock_bot.send_message.assert_called_once()
    msg = mock_bot.send_message.call_args[1]["text"]
    assert "TSLA" in msg


@pytest.mark.asyncio
async def test_position_opened_does_not_send_alert(notifier, event_bus, mock_bot):
    """PositionUpdateEvent with action=opened should NOT send a notification.

    The _on_order_filled handler already sends the rich TRADE_EXECUTED alert,
    so _on_position_update skips 'opened' to avoid duplicates.
    """
    notifier.subscribe()
    await event_bus.publish(PositionUpdateEvent(
        symbol="AAPL",
        action="opened",
        quantity=25,
        avg_cost=195.50,
    ))
    mock_bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_position_closed_computes_pnl(notifier, event_bus, mock_bot):
    """Closing a position should compute actual P&L from stored entry info."""
    notifier.subscribe()

    # Simulate the order fill that opened the position
    await event_bus.publish(OrderFilledEvent(
        symbol="MSFT",
        action="buy",
        order_id="ord-010",
        filled_quantity=20,
        filled_price=400.00,
    ))
    mock_bot.send_message.reset_mock()

    # Now close the position at a higher price
    await event_bus.publish(PositionUpdateEvent(
        symbol="MSFT",
        action="closed",
        quantity=20,
        avg_cost=420.00,  # Sold at $420
    ))
    mock_bot.send_message.assert_called_once()
    msg = mock_bot.send_message.call_args[1]["text"]
    assert "MSFT" in msg
    assert "400.00" in msg  # P&L: (420 - 400) * 20 = $400.00
    assert "5.0" in msg     # pnl_percent: 20/400 * 100 = 5.0%
    # Entry should be removed after closing
    assert "MSFT" not in notifier._position_entries


@pytest.mark.asyncio
async def test_position_modified_sends_system_status(notifier, event_bus, mock_bot):
    """PositionUpdateEvent with action=modified sends a system status alert."""
    notifier.subscribe()
    await event_bus.publish(PositionUpdateEvent(
        symbol="NVDA",
        action="modified",
        quantity=15,
        avg_cost=850.00,
    ))
    mock_bot.send_message.assert_called_once()
    msg = mock_bot.send_message.call_args[1]["text"]
    assert "modified" in msg
    assert "NVDA" in msg


@pytest.mark.asyncio
async def test_send_alert_disabled_does_nothing(event_bus):
    """When token is empty, alerts are silently skipped."""
    notifier = TelegramNotifier(token="", chat_id="", event_bus=event_bus)
    # Should not raise
    await notifier.send_alert(AlertType.SYSTEM_STATUS, message="test")
    assert await notifier._send_raw("test") is False


@pytest.mark.asyncio
async def test_alert_type_enum():
    """All expected alert types exist."""
    assert AlertType.TRADE_EXECUTED.value == "trade_executed"
    assert AlertType.POSITION_CLOSED.value == "position_closed"
    assert AlertType.SL_TP_HIT.value == "sl_tp_hit"
    assert AlertType.HIGH_IMPACT_EVENT.value == "high_impact_event"
    assert AlertType.DAILY_SUMMARY.value == "daily_summary"
    assert AlertType.COMPLIANCE_ALERT.value == "compliance_alert"
    assert AlertType.SYSTEM_STATUS.value == "system_status"


@pytest.mark.asyncio
async def test_set_system_state(notifier):
    """set_system_state stores state for /status command."""
    state = {
        "market_phase": "MARKET_OPEN",
        "regime": "TRENDING_UP",
        "vix": 18.5,
        "ml_trained": True,
        "last_scan": "14:30 UTC",
    }
    notifier.set_system_state(state)
    assert notifier._system_state == state


@pytest.mark.asyncio
async def test_is_authorized(notifier):
    """_is_authorized checks effective_chat.id against configured chat_id."""
    authorized = MagicMock()
    authorized.effective_chat.id = 12345  # matches "12345"
    assert notifier._is_authorized(authorized) is True

    unauthorized = MagicMock()
    unauthorized.effective_chat.id = 99999
    assert notifier._is_authorized(unauthorized) is False


@pytest.mark.asyncio
async def test_cmd_status_unauthorized(notifier, mock_bot):
    """Unauthorized user gets rejected from /status."""
    update = MagicMock(edited_message=None, channel_post=None, edited_channel_post=None, message=MagicMock(forward_origin=None, forward_date=None, forward_from=None,
        forward_from_chat=None, forward_sender_name=None, forward_from_message_id=None, forward_signature=None))
    update.effective_chat.id = 99999
    update.message.reply_text = AsyncMock()

    await notifier._cmd_status(update, None)
    update.message.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_cmd_status_with_system_state(notifier, mock_bot):
    """Authorized /status shows system state, account, and market info."""
    # Set up broker mock
    mock_account = MagicMock()
    mock_account.net_liquidation = 100000.0
    mock_account.cash_balance = 50000.0
    mock_account.unrealized_pnl = 1500.0

    mock_pos = MagicMock()
    mock_pos.unrealized_pnl = 1500.0
    mock_pos.avg_cost = 200.0
    mock_pos.quantity = 10
    mock_pos.market_value = 2150.0

    mock_broker = AsyncMock()
    mock_broker.get_account = AsyncMock(return_value=mock_account)
    mock_broker.get_positions = AsyncMock(return_value=[mock_pos])
    notifier.set_broker(mock_broker)

    notifier.set_system_state({
        "market_phase": "MARKET_OPEN",
        "regime": "TRENDING_UP",
        "vix": 18.5,
        "ml_trained": True,
        "last_scan": "14:30 UTC",
    })

    update = MagicMock(edited_message=None, channel_post=None, edited_channel_post=None, message=MagicMock(forward_origin=None, forward_date=None, forward_from=None,
        forward_from_chat=None, forward_sender_name=None, forward_from_message_id=None, forward_signature=None))
    update.effective_chat.id = 12345
    update.message.reply_text = AsyncMock()

    await notifier._cmd_status(update, None)
    update.message.reply_text.assert_called_once()
    msg = update.message.reply_text.call_args[1].get("text") or update.message.reply_text.call_args[0][0]
    assert "Market Open" in msg
    assert "Trending Up" in msg
    assert "18.5" in msg
    assert "Ready" in msg  # ML trained
    assert "100,000.00" in msg  # net liq


@pytest.mark.asyncio
async def test_cmd_positions_detailed(notifier, mock_bot):
    """Authorized /positions shows detailed per-position info."""
    mock_pos = MagicMock()
    mock_pos.symbol = "AAPL"
    mock_pos.quantity = 25
    mock_pos.avg_cost = 195.50
    mock_pos.unrealized_pnl = 125.00
    mock_pos.market_value = 5012.50

    mock_broker = AsyncMock()
    mock_broker.get_positions = AsyncMock(return_value=[mock_pos])
    notifier.set_broker(mock_broker)

    update = MagicMock(edited_message=None, channel_post=None, edited_channel_post=None, message=MagicMock(forward_origin=None, forward_date=None, forward_from=None,
        forward_from_chat=None, forward_sender_name=None, forward_from_message_id=None, forward_signature=None))
    update.effective_chat.id = 12345
    update.message.reply_text = AsyncMock()

    await notifier._cmd_positions(update, None)
    update.message.reply_text.assert_called_once()
    msg = update.message.reply_text.call_args[1].get("text") or update.message.reply_text.call_args[0][0]
    assert "AAPL" in msg
    assert "25 shares" in msg  # whole number: displays as "25"
    assert "195.50" in msg
    assert "125.00" in msg
    assert "5,012.50" in msg
    assert "Total P&amp;L" in msg or "Total P&L" in msg


@pytest.mark.asyncio
async def test_cmd_today_detailed(notifier, mock_bot):
    """Authorized /today shows combined P&L summary."""
    mock_account = MagicMock()
    mock_account.net_liquidation = 100000.0
    mock_account.realized_pnl = 200.0

    mock_pos = MagicMock()
    mock_pos.unrealized_pnl = 350.0

    mock_broker = AsyncMock()
    mock_broker.get_account = AsyncMock(return_value=mock_account)
    mock_broker.get_positions = AsyncMock(return_value=[mock_pos])
    notifier.set_broker(mock_broker)

    update = MagicMock(edited_message=None, channel_post=None, edited_channel_post=None, message=MagicMock(forward_origin=None, forward_date=None, forward_from=None,
        forward_from_chat=None, forward_sender_name=None, forward_from_message_id=None, forward_signature=None))
    update.effective_chat.id = 12345
    update.message.reply_text = AsyncMock()

    await notifier._cmd_today(update, None)
    update.message.reply_text.assert_called_once()
    msg = update.message.reply_text.call_args[1].get("text") or update.message.reply_text.call_args[0][0]
    assert "350.00" in msg   # unrealized
    assert "200.00" in msg   # realized
    assert "550.00" in msg   # combined
    assert "100,000.00" in msg  # net liq


@pytest.mark.asyncio
async def test_cmd_pause_unauthorized(notifier):
    """Unauthorized user cannot pause trading."""
    update = MagicMock(edited_message=None, channel_post=None, edited_channel_post=None, message=MagicMock(forward_origin=None, forward_date=None, forward_from=None,
        forward_from_chat=None, forward_sender_name=None, forward_from_message_id=None, forward_signature=None))
    update.effective_chat.id = 99999
    update.message.reply_text = AsyncMock()

    await notifier._cmd_pause(update, None)
    assert notifier.paused is False
    update.message.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_cmd_resume_unauthorized(notifier):
    """Unauthorized user cannot resume trading."""
    update = MagicMock(edited_message=None, channel_post=None, edited_channel_post=None, message=MagicMock(forward_origin=None, forward_date=None, forward_from=None,
        forward_from_chat=None, forward_sender_name=None, forward_from_message_id=None, forward_signature=None))
    update.effective_chat.id = 99999
    update.message.reply_text = AsyncMock()
    notifier._paused = True

    await notifier._cmd_resume(update, None)
    assert notifier.paused is True
    update.message.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_cmd_help_unauthorized(notifier):
    """Unauthorized user gets rejected from /help."""
    update = MagicMock(edited_message=None, channel_post=None, edited_channel_post=None, message=MagicMock(forward_origin=None, forward_date=None, forward_from=None,
        forward_from_chat=None, forward_sender_name=None, forward_from_message_id=None, forward_signature=None))
    update.effective_chat.id = 99999
    update.message.reply_text = AsyncMock()

    await notifier._cmd_help(update, None)
    update.message.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_hunt_replies_escape_thesis_titles_and_judge_errors(notifier):
    from mrmrktkt.core.config import HuntSleeveConfig, V2Config
    from mrmrktkt.hunt.scoring import HuntReporting
    from mrmrktkt.hunt.store import ThesisRecord

    now = datetime.now(UTC)
    title = "<b>News & demand</b>"
    record = ThesisRecord(1, {"title": title, "kind": "wait_for_trigger", "scenarios": [
        {"name": "growth", "description": title, "picks": [{"symbol": "AAA", "reason": title}]},
    ]}, "waiting", None, None, None, None, None, now, now, None)
    store = SimpleNamespace(
        open_and_waiting=AsyncMock(return_value=[record]), get=AsyncMock(return_value=record),
        events=AsyncMock(return_value=[]), runs=AsyncMock(return_value=[{
            "id": 1, "at": now.isoformat(), "ok": False, "error": title, "cost_usd": 0,
        }]),
    )
    reporting = HuntReporting(store, None, None, list,
                              V2Config(enabled=True, hunt=HuntSleeveConfig(enabled=True)))
    reporting._cached_prices = AsyncMock(return_value=({}, None))
    notifier.set_hunt_reporting(reporting)
    update = MagicMock(edited_message=None, channel_post=None, edited_channel_post=None, message=MagicMock(forward_origin=None, forward_date=None, forward_from=None,
        forward_from_chat=None, forward_sender_name=None, forward_from_message_id=None, forward_signature=None))
    update.effective_chat.id = 12345
    update.message.reply_text = AsyncMock()
    for command in (notifier._cmd_theses, notifier._cmd_thesis, notifier._cmd_judge):
        update.message.reply_text.reset_mock()
        await command(update, SimpleNamespace(args=["1"]))
        reply = update.message.reply_text.call_args
        assert reply.kwargs["parse_mode"] == "HTML"
        assert "&lt;b&gt;News &amp; demand&lt;/b&gt;" in reply.args[0]
        assert title not in reply.args[0]
        assert "&amp;lt;" not in reply.args[0]


@pytest.mark.parametrize(("text", "as_alert"), [
    ("x" * 10000, False),
    ("x" * 10000, True),
    ("<b><i>" + "line &amp; &#65;\n" * 700 + "</i></b>", False),
    ('<a href="https://example.com/?a=1&amp;b=2"><b>' + "😀&amp;" * 1800 + "</b></a>", False),
])
async def test_long_notification_preserves_text_and_html_in_bounded_parts(notifier, mock_bot, text, as_alert):
    if as_alert:
        await notifier.send_alert(AlertType.SYSTEM_STATUS, message=text)
        expected = notifier._build_alert_text(AlertType.SYSTEM_STATUS, {"message": text})
    else:
        assert await notifier._send_raw(text, silent=True) is True
        expected = text
    assert all(call.kwargs["disable_notification"] is (not as_alert)
               for call in mock_bot.send_message.call_args_list)
    parts = [call.kwargs["text"] for call in mock_bot.send_message.call_args_list]
    assert 1 < len(parts) <= 5
    assert all(len(part.encode("utf-16-le")) // 2 <= 4096 for part in parts)
    parsed_parts = [ElementTree.fromstring(f"<message>{part}</message>") for part in parts]
    actual_text = "".join("".join(part.itertext()) for part in parsed_parts)
    expected_text = "".join(ElementTree.fromstring(f"<message>{expected}</message>").itertext())
    assert actual_text == expected_text
    if "\n" in text:
        assert all("".join(part.itertext()).endswith("\n") for part in parsed_parts[:-1])


@pytest.mark.parametrize("text", [
    "<b>" + "x" * 30000 + "</b>",
    '<a href="https://example.com/' + "x" * 5000 + '">label</a>',
])
async def test_long_notification_truncates_after_five_parts_or_oversized_tag(notifier, mock_bot, text):
    await notifier._send_raw(text)
    parts = [call.kwargs["text"] for call in mock_bot.send_message.call_args_list]
    assert len(parts) == (5 if text.startswith("<b>") else 1)
    assert all(len(part.encode("utf-16-le")) // 2 <= 4096 for part in parts)
    assert parts[-1].endswith("[truncated]")
    for part in parts:
        ElementTree.fromstring(f"<message>{part}</message>")


async def test_send_raw_mirrors_labeled_parts_even_when_mirror_raises(v2_commands, mock_bot):
    mirrored = []

    def mirror(part):
        mirrored.append(part)
        raise RuntimeError("mirror unavailable")

    notifier = v2_commands.notifier
    notifier.set_mirror(mirror)
    text = "a" * 3000 + "\n" + "b" * 2000
    assert await notifier._send_raw(text) is True
    assert len(mirrored) == 2
    assert "".join(mirrored) == f"<b>PAPER ACCOUNT</b> · {text}"
    assert mirrored == [call.kwargs["text"] for call in mock_bot.send_message.call_args_list]


async def test_bad_request_is_not_retried_or_counted_as_outage(notifier, mock_bot, caplog):
    mock_bot.send_message.side_effect = BadRequest("sensitive message content")
    with patch("mrmrktkt.dashboard.telegram.asyncio.sleep", new_callable=AsyncMock) as sleep:
        for _ in range(6):
            assert await notifier._send_raw("bad message") is False
        assert mock_bot.send_message.call_count == 6
        await notifier.send_alert(AlertType.SYSTEM_STATUS, message="x" * 10000)
        assert 6 < mock_bot.send_message.call_count <= 11
        sleep.assert_not_called()
    assert notifier._circuit.state == CircuitState.CLOSED
    assert notifier._circuit._failure_count == 0
    assert "HTTP 400 Bad Request" in caplog.text
    assert "sensitive message content" not in caplog.text
    mock_bot.send_message.side_effect = None
    assert await notifier._send_raw("healthy message") is True
    assert mock_bot.send_message.call_args.kwargs["text"] == "healthy message"


@pytest.fixture
async def v2_commands(notifier, tmp_path):
    """Real persisted facts, with fake market/ledger reads and centre state."""
    import json
    from datetime import timedelta

    from mrmrktkt.core.config import AppConfig
    from mrmrktkt.dashboard.controls import TradingControl
    from mrmrktkt.sleeves.ledger import SleevePosition
    from mrmrktkt.storage.database import Database
    from mrmrktkt.storage.models import (
        EventRecord,
        MorningSnapshot,
        Sleeve,
        SleeveTransaction,
    )

    now = datetime(2026, 12, 10, 16, tzinfo=UTC)
    started = datetime(2026, 12, 1, 15, tzinfo=UTC)
    db = Database(tmp_path / "commands.db")
    await db.initialize()
    accounts = {name: Sleeve(name=name, cash=cash, budget=budget, state="active", state_reason="",
                             peak_value=budget, started_at=started)
                for name, cash, budget in (("hold", 100, 1200), ("crypto", 400, 500), ("hunt", 300, 300))}
    baseline = {"date": "2026-12-10", "total": 1980,
                "strategies": {name: {"value": value} for name, value in (("hold", 1180), ("crypto", 500), ("hunt", 300))}}
    async with db.session() as session:
        session.add_all(accounts.values())
        session.add(MorningSnapshot(date="2026-12-10", payload=baseline))
        session.add_all([
            EventRecord(source="v2-hold", event_type="rebalance_complete", headline="202612", acted_on=True, created_at=started),
            EventRecord(source="v2-hold", event_type="off_list_complete", headline="20261210", acted_on=True, created_at=now - timedelta(hours=1)),
            EventRecord(source="v2-crypto", event_type="daily_report", headline="2026-12-10", acted_on=True,
                        created_at=now.replace(hour=0, minute=6), content_snippet=json.dumps({"ran": True, "date": "2026-12-10"})),
            EventRecord(source="v2-crypto", event_type="state", headline="2026-12-10", acted_on=True,
                        content_snippet=json.dumps({"universe": [{"pair": "SOL/USDT", "state": "bull", "days_since_flip": 3}]})),
            EventRecord(source="v2-monitor", event_type="daily_prices", headline="hold:2026-12-09",
                        content_snippet=json.dumps({"AAPL": 108})),
            EventRecord(source="v2-monitor", event_type="daily_prices", headline="crypto:2026-12-10",
                        content_snippet=json.dumps({"SOL/USDT": 54})),
        ])
        # Buying fees belong to cost; a 2:1 split preserves that cost before sale.
        session.add_all([
            SleeveTransaction(sleeve="hold", symbol="AAPL", side="buy", quantity=10, price=100, fees=10,
                              filled_qty_total=10, at=started, note="", client_order_id="private-order"),
            SleeveTransaction(sleeve="hold", symbol="AAPL", side="adjustment", quantity=10, price=50, fees=0,
                              filled_qty_total=20, at=now - timedelta(days=1), note="split"),
            SleeveTransaction(sleeve="hold", symbol="AAPL", side="sell", quantity=10, price=60, fees=5,
                              filled_qty_total=10, at=now, note="", client_order_id="private-order-sale"),
        ])
        await session.commit()
    holdings = {"hold": [SleevePosition("hold", "AAPL", 10, 100)],
                "crypto": [SleevePosition("crypto", "SOL/USDT", 2, 50)], "hunt": []}
    ledger = SimpleNamespace(cash=AsyncMock(side_effect=lambda name: accounts[name].cash),
                             positions=AsyncMock(side_effect=lambda name: holdings[name]),
                             snapshot=AsyncMock(side_effect=lambda name: (accounts[name].cash, holdings[name])),
                             set_state=AsyncMock())
    bars = SimpleNamespace(last_prices=AsyncMock(return_value={"AAPL": 110}))
    crypto_market = SimpleNamespace(last_prices=AsyncMock(return_value={"SOL/USDT": 55}))
    monitor = SimpleNamespace(ledger=ledger, bars=bars, _lock=asyncio.Lock(),
        resume=AsyncMock(return_value=1200),
        summaries=AsyncMock(return_value=[
            {"name": "hold", "value": 1180, "relative_return_pts": 1.5},
            {"name": "crypto", "value": 508, "relative_return_pts": 2.0, "btc_return_pct": -3},
            {"name": "hunt", "value": 300},
        ]))
    state = {"health": {"broker": True, "internet": True, "database": True}}
    control = TradingControl(db=db, system_state=state)
    centre = SimpleNamespace(now=lambda: now, morning=None, open_problems=list,
        signs_of_life=lambda: {"v2": now - timedelta(minutes=2)}, jobs_today=dict,
        pause_state=lambda: {"paused": control.paused, "at": control.paused_since},
        summary_lines=list, send=AsyncMock())
    bootstrap = SimpleNamespace(db=db, config=AppConfig(), sleeve_ledger=ledger, sleeve_monitor=monitor,
        crypto_swing_market=crypto_market, crypto_swing_sleeve=SimpleNamespace(value=AsyncMock(return_value=510)),
        notifications=centre, system_state=state, trading_control=control, hunt_reporting=None)
    bootstrap.config.v2.enabled = True
    bootstrap.config.v2.crypto_swing.enabled = True
    ledger._db = db
    ledger.is_initialised = AsyncMock(return_value=True)
    control.attach(ledger=ledger, monitor=monitor)
    await control.start()
    notifier.set_trading_control(control)
    notifier.set_v2_context(bootstrap)
    yield SimpleNamespace(notifier=notifier, bootstrap=bootstrap, db=db, now=now, accounts=accounts, holdings=holdings)
    await control.stop()
    await db.close()


def command_update(command, chat_id=12345):
    return SimpleNamespace(effective_chat=SimpleNamespace(id=chat_id),
                           message=SimpleNamespace(text=command, reply_text=AsyncMock()))


async def _real_crypto_controls(rig, prices):
    from mrmrktkt.sleeves.ledger import SleeveLedger
    from mrmrktkt.sleeves.monitor import SleeveMonitor
    from mrmrktkt.storage.models import SleevePosition

    ledger = SleeveLedger(rig.db)
    async with rig.db.session() as session:
        session.add(SleevePosition(sleeve="crypto", symbol="SOL/USDT", quantity=2, avg_cost=50))
        await session.commit()
    monitor = SleeveMonitor(ledger, rig.bootstrap.sleeve_monitor.bars, None,
                            rig.bootstrap.config.v2, crypto_market=SimpleNamespace(last_prices=prices))
    rig.bootstrap.sleeve_ledger = ledger
    rig.bootstrap.sleeve_monitor = monitor
    rig.bootstrap.trading_control.attach(ledger=ledger, monitor=monitor)
    await rig.bootstrap.trading_control.wait(
        rig.bootstrap.trading_control.request("crypto", True), timeout=1)
    return monitor


async def test_polling_processes_pause_while_resume_waits_for_prices(v2_commands, monkeypatch):
    import asyncio
    import json

    from telegram import Update
    from telegram.ext import Application, ApplicationBuilder, Updater
    from telegram.request import BaseRequest

    rig = v2_commands
    entered, release, pause_arrived = asyncio.Event(), asyncio.Event(), asyncio.Event()
    request_control = rig.bootstrap.trading_control.request

    def observed_request(target, paused, **kwargs):
        future = request_control(target, paused, **kwargs)
        if target == "bot" and paused:
            pause_arrived.set()
        return future

    monkeypatch.setattr(rig.bootstrap.trading_control, "request", observed_request)

    async def prices(_symbols):
        entered.set()
        await release.wait()
        return {"SOL/USDT": 55}

    await _real_crypto_controls(rig, prices)

    class OfflineRequest(BaseRequest):
        @property
        def read_timeout(self):
            return 1

        async def initialize(self):
            pass

        async def shutdown(self):
            pass

        async def do_request(self, url, method, request_data=None, **kwargs):
            endpoint = url.rsplit("/", 1)[-1]
            if endpoint == "getMe":
                result = {"id": 123, "is_bot": True, "first_name": "Owner", "username": "OwnerBot"}
            elif endpoint == "sendMessage":
                text = request_data.parameters["text"]
                result = {"message_id": 10, "date": 1, "chat": {"id": 12345, "type": "private"}, "text": text}
            else:
                result = True
            return 200, json.dumps({"ok": True, "result": result}).encode()

    offline = OfflineRequest()
    monkeypatch.setattr(Application, "builder", staticmethod(
        lambda: ApplicationBuilder().request(offline).get_updates_request(offline)))
    monkeypatch.setattr(Updater, "start_polling", AsyncMock())
    monkeypatch.setattr(Updater, "stop", AsyncMock())
    rig.notifier._token = "123:offline"
    await rig.notifier.start_polling()
    app = rig.notifier._app

    def update(number, command):
        return Update.de_json({"update_id": number, "message": {
            "message_id": number, "date": 1, "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345, "is_bot": False, "first_name": "Owner"}, "text": command,
            "entities": [{"type": "bot_command", "offset": 0, "length": len(command)}],
        }}, app.bot)

    try:
        await app.update_queue.put(update(1, "/resume_crypto"))
        await asyncio.wait_for(entered.wait(), 1)
        await app.update_queue.put(update(2, "/pause"))
        await asyncio.wait_for(pause_arrived.wait(), 1)
        assert rig.bootstrap.trading_control.paused
        assert not release.is_set()
    finally:
        release.set()
        await asyncio.wait_for(app.update_queue.join(), 2)
        await rig.notifier.stop_polling()



@pytest.mark.parametrize("source", ["telegram", "dashboard"])
@pytest.mark.parametrize("interruption", ["timeout", "cancel"])
async def test_caller_interruption_does_not_cancel_control_work(v2_commands, monkeypatch, source, interruption):
    import asyncio
    from contextlib import asynccontextmanager

    from sqlalchemy import select

    from mrmrktkt.dashboard.routes import v2_pause
    from mrmrktkt.storage.models import EventRecord

    rig = v2_commands
    control = rig.bootstrap.trading_control
    entered, release = asyncio.Event(), asyncio.Event()
    original_session = rig.db.session

    @asynccontextmanager
    async def blocked_commit_session():
        async with original_session() as session:
            commit = session.commit

            async def delayed_commit():
                entered.set()
                await release.wait()
                await commit()

            session.commit = delayed_commit
            yield session

    monkeypatch.setattr(rig.db, "session", blocked_commit_session)
    if interruption == "timeout":
        wait = control.wait

        async def short_wait(future, timeout=None):
            return await wait(future, timeout=0)

        monkeypatch.setattr(control, "wait", short_wait)
    update = command_update("/pause")
    request = SimpleNamespace(app=SimpleNamespace(state=rig.bootstrap))
    operation = (rig.notifier._cmd_v2(update, SimpleNamespace(args=[])) if source == "telegram"
                 else v2_pause(request))
    caller = asyncio.create_task(operation)
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert control.paused
        if interruption == "cancel":
            caller.cancel()
            with pytest.raises(asyncio.CancelledError):
                await caller
        else:
            result = await asyncio.wait_for(caller, 1)
            detail = update.message.reply_text.call_args.args[0] if source == "telegram" else result["detail"]
            assert "progress" in detail.lower() or "carried out" in detail.lower()
        release.set()
        await control.join()
        async with rig.db.session() as session:
            latest = await session.scalar(select(EventRecord).where(
                EventRecord.source == "v2-controls",
                EventRecord.event_type.in_(["global_paused", "global_resumed"]),
            ).order_by(EventRecord.id.desc()).limit(1))
        assert latest.event_type == "global_paused" and control.paused
    finally:
        release.set()
        await asyncio.gather(caller, return_exceptions=True)

@pytest.mark.parametrize("entry", ["_cmd_v2", "_cmd_resume"])
async def test_commands_only_accept_own_bot_username(v2_commands, entry):
    rig = v2_commands
    rig.notifier._app = SimpleNamespace(bot=SimpleNamespace(username="OwnerBot"))
    await rig.bootstrap.trading_control.wait(
        rig.bootstrap.trading_control.request("bot", True), timeout=1)
    handler = getattr(rig.notifier, entry)
    other = command_update("/resume@OtherBot")
    await handler(other, SimpleNamespace(args=[]))
    assert rig.bootstrap.trading_control.paused
    other.message.reply_text.assert_not_awaited()
    own = command_update("/resume@oWnErBoT")
    await handler(own, SimpleNamespace(args=[]))
    assert not rig.bootstrap.trading_control.paused
    assert "Buying is back on" in own.message.reply_text.call_args.args[0]


@pytest.mark.parametrize("command", ["pause", "idea_7", "unknown"])
@pytest.mark.parametrize("origin", ["forward_origin", "forward_date", "edited_message", "channel_post", "edited_channel_post"])
async def test_forwarded_or_nonordinary_commands_are_ignored(v2_commands, command, origin):
    rig = v2_commands
    update = command_update("/" + command)
    message = update.message
    if origin.startswith("forward"):
        setattr(message, origin, object())
    else:
        update.message = None
        setattr(update, origin, message)
    await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
    assert not rig.bootstrap.trading_control.paused
    message.reply_text.assert_not_awaited()


@pytest.mark.parametrize(("command", "headline", "key"), [
    ("money", "Total $2,010 · up $30 (+1.5%) today", "Hold $1,200 · +$20 today"),
    ("stocks", "Hold $1,200", "AAPL"),
    ("crypto", "Crypto $510", "SOL · up for 3 days · held"),
    ("trades", "Recent trades", "+17.8%"),
    ("health", "Bot is running · everything on time", "Last sign of life: 2 min ago"),
    ("pause", "All buying is paused", "A stock that leaves the halal list is still sold."),
    ("resume", "Buying was already on", "Nothing changed."),
    ("help", "What you can ask me", "/money"),
    ("start", "I trade a practice account for you.", "8 am"),
])
async def test_v2_menu_command_real_facts(v2_commands, command, headline, key):
    update = command_update("/" + command)
    await v2_commands.notifier._cmd_v2(update, SimpleNamespace(args=[]))
    update.message.reply_text.assert_awaited_once()
    reply = update.message.reply_text.call_args.args[0]
    assert headline in reply.splitlines()[0]
    assert key in reply
    assert update.message.reply_text.call_args.kwargs["parse_mode"] == "HTML"
    assert "private-order" not in reply
    assert reply.startswith("<b>PAPER ACCOUNT</b>")
    if command == "money":
        assert "Crypto $510 · +$10 today" in reply
        assert "Hunting off · $300 in cash" in reply
    if command == "trades":
        assert "$595" in reply  # $600 proceeds less the sale fee, versus $505 split-adjusted cost.


@pytest.mark.parametrize("paper", [True, False])
async def test_v2_replies_and_alerts_name_the_broker_account(v2_commands, mock_bot, paper):
    rig = v2_commands
    rig.bootstrap.config.broker.alpaca_paper = paper
    rig.bootstrap.config.execution.mode = "live" if paper else "paper"
    rig.bootstrap.config.v2.crypto_swing.enabled = paper
    rig.bootstrap.config.v2.crypto_swing.mode = "alpaca_paper"
    update = command_update("/start")
    await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
    text = update.message.reply_text.call_args.args[0]
    label = "PAPER ACCOUNT" if paper else "LIVE ACCOUNT — REAL MONEY"
    assert text.startswith(f"<b>{label}</b>")
    if paper:
        assert "Alpaca paper account" in text
        assert "separate Alpaca paper account" in text
        assert "practice money I keep track of myself" not in text
    else:
        assert "live account with real money" in text
        assert "practice" not in text and "paper" not in text.lower()
        assert "Crypto: switched off" in text
    assert await rig.notifier._send_raw("The bot started", silent=True)
    assert mock_bot.send_message.call_args.kwargs["text"].startswith(f"<b>{label}</b>")


@pytest.mark.parametrize("saved_closes", [1, 2])
async def test_v2_money_and_crypto_compare_matching_saved_closes(v2_commands, saved_closes):
    import json

    from mrmrktkt.sleeves.ledger import SleeveLedger
    from mrmrktkt.sleeves.monitor import SleeveMonitor
    from mrmrktkt.storage.models import EventRecord, SleeveDaily, SleevePosition

    rig = v2_commands
    async with rig.db.session() as session:
        session.add_all(SleevePosition(sleeve=row.sleeve, symbol=row.symbol,
                                      quantity=row.quantity, avg_cost=row.avg_cost)
                        for positions in rig.holdings.values() for row in positions)
        for offset in range(saved_closes):
            day = f"2026-12-{8 + offset:02d}"
            for name, first_value in (("hold", 1300), ("crypto", 600)):
                session.add(SleeveDaily(sleeve=name, date=day,
                    value=first_value * (1 + offset * 0.01), cash=rig.accounts[name].cash,
                    benchmark_index=100 + offset * 0.4,
                    btc_index=100 + offset * 0.2 if name == "crypto" else None))
            session.add(EventRecord(source="v2-monitor", event_type="crypto_benchmark",
                headline=f"crypto:{day}", content_snippet=json.dumps({
                    "benchmark_complete": True, "btc_complete": True,
                })))
        await session.commit()
    rig.bootstrap.sleeve_ledger = SleeveLedger(rig.db)
    rig.bootstrap.sleeve_monitor = SleeveMonitor(
        rig.bootstrap.sleeve_ledger, rig.bootstrap.sleeve_monitor.bars, AsyncMock(),
        rig.bootstrap.config.v2, crypto_market=rig.bootstrap.crypto_swing_market,
    )
    replies = {}
    for command in ("money", "crypto"):
        update = command_update("/" + command)
        await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
        replies[command] = update.message.reply_text.call_args.args[0]
    # Live marks differ from both saved closes and must not affect comparisons.
    assert "Hold $1,200" in replies["money"]
    assert "Crypto $510" in replies["crypto"]
    if saved_closes == 1:
        for reply in replies.values():
            assert not any(phrase in reply for phrase in ("ahead of", "behind", "level with", "Bitcoin"))
    else:
        assert "0.6% ahead of the halal market" in replies["money"]
        assert "0.6% ahead of the top-20 coins" in replies["money"]
        assert "0.6% ahead of the top-20 coins · Bitcoin +0.2%" in replies["crypto"]


@pytest.mark.parametrize(("sleeve", "symbol"), [("hold", "AAPL"), ("crypto", "SOL/USDT")])
async def test_v2_trades_combines_partial_buys_within_one_run(v2_commands, sleeve, symbol):
    import json
    from datetime import timedelta

    from sqlalchemy import delete

    from mrmrktkt.storage.models import EventRecord, SleeveTransaction

    rig = v2_commands
    async with rig.db.session() as session:
        await session.execute(delete(SleeveTransaction))
        session.add(EventRecord(source=f"v2-{sleeve}", event_type="order_intent", headline="partial-buy",
            content_snippet=json.dumps({"run_id": "run-1"}), created_at=rig.now))
        for i, quantity in enumerate((1, 1, 2, 4)):
            session.add(SleeveTransaction(sleeve=sleeve, symbol=symbol, side="buy", quantity=quantity,
                price=350, fees=quantity, filled_qty_total=sum((1, 1, 2, 4)[:i + 1]),
                at=rig.now - timedelta(minutes=4 - i), client_order_id="partial-buy"))
        # Another order in the same run is displayed by amount, after the larger total.
        session.add(EventRecord(source=f"v2-{sleeve}", event_type="order_intent", headline="other-buy",
            content_snippet=json.dumps({"run_id": "run-1"}), created_at=rig.now))
        session.add(SleeveTransaction(sleeve=sleeve, symbol="AAA", side="buy", quantity=1,
            price=100, fees=0, filled_qty_total=1, at=rig.now, client_order_id="other-buy"))
        await session.commit()
    update = command_update("/trades")
    await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
    reply = update.message.reply_text.call_args.args[0]
    assert reply.count(symbol.split("/")[0]) == 1
    assert "$2,808" in reply
    assert reply.index(symbol.split("/")[0]) < reply.index("AAA")


@pytest.mark.parametrize("known_basis", [True, False])
async def test_v2_trades_sums_sale_basis_and_keeps_runs_separate(v2_commands, known_basis):
    from datetime import timedelta

    from sqlalchemy import delete

    from mrmrktkt.storage.models import SleeveTransaction

    rig = v2_commands
    async with rig.db.session() as session:
        await session.execute(delete(SleeveTransaction))
        session.add(SleeveTransaction(sleeve="hold", symbol="AAPL",
            side="buy" if known_basis else "adjustment", quantity=5,
            price=100, fees=5, filled_qty_total=5, at=rig.now - timedelta(days=1),
            client_order_id="v2-hold-entry-0-AAPL"))
        for i, (run, quantity, price) in enumerate((("first", 1, 120), ("first", 3, 200), ("second", 1, 130))):
            session.add(SleeveTransaction(sleeve="hold", symbol="AAPL", side="sell", quantity=quantity,
                price=price, fees=quantity, filled_qty_total=quantity,
                at=rig.now - timedelta(minutes=3 - i), client_order_id=f"v2-hold-{run}-0-AAPL"))
        await session.commit()
    update = command_update("/trades")
    await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
    reply = update.message.reply_text.call_args.args[0]
    sales = [line for line in reply.splitlines() if "Sold   AAPL" in line]
    assert len(sales) == 2
    assert "$129" in sales[0] and "$716" in sales[1]
    if known_basis:
        assert "+27.7%" in sales[0] and "+77.2%" in sales[1]
    else:
        assert all("%" not in line for line in sales)


@pytest.mark.parametrize("launch_before_boundary", [False, True])
async def test_v2_money_launch_baseline_uses_same_period_everywhere(v2_commands, launch_before_boundary):
    from datetime import timedelta

    from sqlalchemy import delete, update

    from mrmrktkt.storage.models import MorningSnapshot, Sleeve

    rig = v2_commands
    started = rig.now - timedelta(hours=1 if not launch_before_boundary else 24)
    async with rig.db.session() as session:
        await session.execute(delete(MorningSnapshot))
        await session.execute(update(Sleeve).values(started_at=started))
        await session.commit()
    rig.bootstrap.config.v2.hunt.enabled = True
    request = command_update("/money")
    await rig.notifier._cmd_v2(request, SimpleNamespace(args=[]))
    reply = request.message.reply_text.call_args.args[0]
    assert "up $10 (+0.5%) since launch" in reply.splitlines()[0]
    assert "Hold $1,200 · no change since launch" in reply
    assert "Crypto $510 · +$10 since launch" in reply
    assert "Hunting $300 · no change since launch" in reply
    assert "today" not in reply


async def test_v2_aliases_idea_pointer_unknown_and_silent_strangers(v2_commands):
    rig = v2_commands
    for expected, aliases in (("money", ("status", "today", "performance", "sleeves")),
                              ("stocks", ("positions",)), ("hunting", ("theses", "judge"))):
        canonical = command_update("/" + expected)
        await rig.notifier._cmd_v2(canonical, SimpleNamespace(args=[]))
        for alias in aliases:
            update = command_update("/" + alias)
            await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
            assert update.message.reply_text.call_args.args[0] == canonical.message.reply_text.call_args.args[0]
    rig.bootstrap.config.v2.hunt.enabled = True
    opened = rig.now.replace(day=8)
    row = {"id": 7, "status": "open", "opened_at": opened, "marked_return_pct": 10,
           "proposal": {"title": "<AI & power>", "story": "Long <news> " * 30,
                        "proven_wrong_if": "Demand < falls " * 15, "deadline": "2027-01-20"},
           "events": [{"kind": "fill", "at": opened.isoformat(), "detail": {
               "symbol": "AAPL", "side": "buy", "shares": 2, "average_price": 100, "fees": 2}}]}
    rig.bootstrap.hunt_reporting = SimpleNamespace(thesis=AsyncMock(return_value=row))
    idea, old = command_update("/idea_7"), command_update("/thesis 7")
    await rig.notifier._cmd_v2(idea, SimpleNamespace(args=[]))
    await rig.notifier._cmd_v2(old, SimpleNamespace(args=["7"]))
    assert idea.message.reply_text.call_args.args[0] == old.message.reply_text.call_args.args[0]
    text = idea.message.reply_text.call_args.args[0]
    assert "Idea #7: up $18 (+8.9%)" in text and "&lt;AI &amp; power&gt;" in text
    assert "Why: long &lt;news&gt;" in text
    assert "…" in text and "client_order" not in text
    for typed, expected in (("signals", "That command is retired."), ("monye", "Did you mean /money?"),
                            ("xyz", "Try /money or /help.")):
        update = command_update("/" + typed)
        await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
        assert expected in update.message.reply_text.call_args.args[0]
    for typed in ("start", "money", "pause", "xyz", "idea_7"):
        update = command_update("/" + typed, chat_id=999)
        await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
        update.message.reply_text.assert_not_awaited()
    assert not rig.bootstrap.trading_control.paused


async def test_v2_shared_controls_reply_once_no_push_and_resume_noop(v2_commands):
    rig = v2_commands
    for command, paused in (("pause", True), ("resume", False)):
        update = command_update("/" + command)
        await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
        assert rig.bootstrap.trading_control.paused is paused
        update.message.reply_text.assert_awaited_once()
    rig.bootstrap.notifications.send.assert_not_awaited()
    update = command_update("/resume_hold")
    await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
    assert "Hold wasn't paused" in update.message.reply_text.call_args.args[0]
    rig.bootstrap.sleeve_monitor.resume.assert_not_awaited()
    rig.bootstrap.sleeve_ledger.set_state.assert_not_awaited()
    for command in ("pause_sleeve", "resume_sleeve"):
        update = command_update("/" + command)
        await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
        assert "Which one?" in update.message.reply_text.call_args.args[0]
    update = command_update("/resume_sleeve HoLd")
    await rig.notifier._cmd_v2(update, SimpleNamespace(args=["HoLd"]))
    assert "Hold wasn't paused" in update.message.reply_text.call_args.args[0]
    from mrmrktkt.dashboard.routes import v2_pause, v2_resume

    request = SimpleNamespace(app=SimpleNamespace(state=rig.bootstrap))
    assert await v2_pause(request) == {"state": "paused"}
    assert await v2_pause(request) == {"state": "paused"}
    rig.bootstrap.notifications.send.assert_awaited_once()
    message = rig.bootstrap.notifications.send.call_args.args[0]
    assert "All buying paused from the dashboard" in message.html
    rig.bootstrap.notifications.send.reset_mock()
    assert await v2_resume(request) == {"state": "running"}
    rig.bootstrap.notifications.send.assert_awaited_once()
    assert "Buying is back on (from the dashboard)" in rig.bootstrap.notifications.send.call_args.args[0].html


async def test_v2_menu_updates_only_when_hunting_setting_changes(v2_commands, mock_bot):
    notifier = v2_commands.notifier
    await notifier.refresh_command_menu()
    assert [name for name, _ in mock_bot.set_my_commands.call_args.args[0]] == [
        "money", "stocks", "crypto", "trades", "health", "pause", "resume", "help", "inbox"]
    v2_commands.bootstrap.config.v2.hunt.enabled = True
    await notifier.refresh_command_menu()
    assert "hunting" in [name for name, _ in mock_bot.set_my_commands.call_args.args[0]]
    await notifier.refresh_command_menu()
    assert mock_bot.set_my_commands.await_count == 2
    v2_commands.bootstrap.config.v2.hunt.enabled = False
    await notifier.refresh_command_menu()
    assert "hunting" not in [name for name, _ in mock_bot.set_my_commands.call_args.args[0]]


async def test_run_command_returns_account_label_and_executor_html(v2_commands):
    from mrmrktkt.dashboard import messages

    html = await v2_commands.notifier.run_command("help", [])
    assert html == "<b>PAPER ACCOUNT</b> · " + messages.cmd_help().html


async def test_run_command_returns_error_html_when_executor_raises(v2_commands):
    from mrmrktkt.dashboard import messages

    error = RuntimeError("private details")
    error.cause_code = "records"
    v2_commands.bootstrap.sleeve_ledger.snapshot.side_effect = error
    html = await v2_commands.notifier.run_command("money", [])
    failure = messages.cmd_unauthorized_and_errors(messages.CmdUnauthorizedAndErrorsFacts(cause_code="records"))
    assert html == "<b>PAPER ACCOUNT</b> · " + failure.html


async def test_v2_failed_data_or_transport_reply_is_plain_and_polling_survives(v2_commands):
    rig = v2_commands
    snapshot = rig.bootstrap.sleeve_ledger.snapshot.side_effect
    rig.bootstrap.sleeve_ledger.snapshot.side_effect = RuntimeError("secret program traceback")
    update = command_update("/money")
    await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
    assert "Couldn't get that right now" in update.message.reply_text.call_args.args[0]
    assert "secret" not in update.message.reply_text.call_args.args[0]
    help_update = command_update("/help")
    help_update.message.reply_text.side_effect = [BadRequest("bad html"), None]
    await rig.notifier._cmd_v2(help_update, SimpleNamespace(args=[]))
    assert help_update.message.reply_text.await_count == 2
    fallback = help_update.message.reply_text.call_args
    assert not fallback.kwargs and "<b>" not in fallback.args[0]
    assert "Couldn't get that right now" in fallback.args[0]
    healthy = command_update("/start")
    await rig.notifier._cmd_v2(healthy, SimpleNamespace(args=[]))
    assert "Couldn't" not in healthy.message.reply_text.call_args.args[0]

    # Slow quote reads fall back before the whole-command timeout expires.
    import asyncio

    rig.bootstrap.sleeve_ledger.snapshot.side_effect = snapshot
    never = asyncio.Event()
    async def slow_prices(_symbols):
        await never.wait()
    rig.bootstrap.sleeve_monitor.bars.last_prices.side_effect = slow_prices
    stale = command_update("/money")
    await rig.notifier._cmd_v2(stale, SimpleNamespace(args=[]))
    assert "as of last night's close" in stale.message.reply_text.call_args.args[0]
    assert "Couldn't get" not in stale.message.reply_text.call_args.args[0]
    rig.bootstrap.sleeve_monitor.bars.last_prices.side_effect = None
    from mrmrktkt.sleeves.price_cache import get_price_cache

    get_price_cache(rig.bootstrap.crypto_swing_market).clear()
    rig.bootstrap.crypto_swing_market.last_prices.side_effect = slow_prices
    stale_crypto = command_update("/crypto")
    await rig.notifier._cmd_v2(stale_crypto, SimpleNamespace(args=[]))
    assert "Crypto $508" in stale_crypto.message.reply_text.call_args.args[0]
    assert "Values are from the last saved check" in stale_crypto.message.reply_text.call_args.args[0]
    never.set()


async def test_v2_ten_stalled_commands_share_one_provider_worker(v2_commands):
    import asyncio
    import threading

    from mrmrktkt.data.alpaca_bars import AlpacaDailyBars
    from mrmrktkt.sleeves.price_cache import cached_prices, get_price_cache

    rig = v2_commands
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    class Client:
        calls = 0

        def get_stock_latest_trade(self, _request):
            self.calls += 1
            loop.call_soon_threadsafe(entered.set)
            release.wait(10)
            return {"AAPL": SimpleNamespace(price=110)}

    client = Client()
    bars = rig.bootstrap.sleeve_monitor.bars = AlpacaDailyBars("", "", client=client)
    summaries = rig.bootstrap.sleeve_monitor.summaries.return_value

    async def waiting_summaries():
        await cached_prices(bars, ["AAPL"])
        return summaries

    rig.bootstrap.sleeve_monitor.summaries.side_effect = waiting_summaries
    updates = [command_update(command) for command in ("/money", "/stocks") * 5]
    commands = [asyncio.create_task(rig.notifier._cmd_v2(update, SimpleNamespace(args=[])))
                for update in updates]
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.gather(*commands)
        assert client.calls == 1
        for update in updates:
            reply = update.message.reply_text.call_args.args[0]
            assert "as of last night's close" in reply
            assert "Couldn't get" not in reply
        assert not get_price_cache(bars)._inflight.done()
    finally:
        release.set()
        await asyncio.gather(*commands, return_exceptions=True)
        pending = get_price_cache(bars)._inflight
        if pending is not None:
            await asyncio.wait_for(asyncio.shield(pending), 2)


@pytest.mark.parametrize("command", ["money", "stocks"])
async def test_v2_command_cash_and_holdings_share_one_snapshot(v2_commands, command):
    from mrmrktkt.sleeves.ledger import SleeveLedger
    from mrmrktkt.storage.models import SleevePosition

    rig = v2_commands
    ledger = rig.bootstrap.sleeve_ledger
    async with rig.db.session() as session:
        session.add_all(SleevePosition(sleeve=row.sleeve, symbol=row.symbol,
                                      quantity=row.quantity, avg_cost=row.avg_cost)
                        for positions in rig.holdings.values() for row in positions)
        await session.commit()

    async def positions_before_fill(name):
        # A fill after an independent positions read would mix old holdings with
        # new cash and overstate Hold by $100.
        rig.accounts[name].cash += 100
        return rig.holdings[name]

    ledger.positions.side_effect = positions_before_fill
    ledger.snapshot.side_effect = SleeveLedger(rig.db).snapshot
    update = command_update("/" + command)
    await rig.notifier._cmd_v2(update, SimpleNamespace(args=[]))
    reply = update.message.reply_text.call_args.args[0]
    assert "Hold $1,200" in reply
    if command == "money":
        assert "Total $2,010" in reply
    else:
        assert "$1,100" in reply and "$100 in cash" in reply
    ledger.positions.assert_not_awaited()
    ledger.cash.assert_not_awaited()
    rig.bootstrap.crypto_swing_sleeve.value.assert_not_awaited()
