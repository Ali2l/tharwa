"""Socket Mode envelopes and replies without a network connection."""

import asyncio
import json
from contextlib import asynccontextmanager

import aiohttp
import pytest

from mrmrktkt.dashboard.slack_commands import SlackCommands, parse_command

OPEN_URL = "https://slack.com/api/apps.connections.open"
RESPONSE_URL = "https://hooks.slack.com/commands/test"


@pytest.mark.parametrize(("command", "text", "expected"), [
    ("/money", "", ("money", [])),
    ("/idea", "10", ("idea_10", [])),
    ("/done", "7", ("done_7", [])),
    ("/idea", "abc", ("idea", ["abc"])),
    ("/idea", "1 2", ("idea", ["1", "2"])),
    ("/pause_hold", "", ("pause_hold", [])),
])
def test_parse_command(command, text, expected):
    assert parse_command(command, text) == expected


class FakeSlack:
    def __init__(self, envelope):
        self.envelope = envelope
        self.opens = []
        self.events = []
        self.acked = asyncio.Event()
        self.reconnected = asyncio.Event()

    @asynccontextmanager
    async def post(self, url, **kwargs):
        if url == OPEN_URL:
            self.opens.append(kwargs["headers"]["Authorization"])
        else:
            self.events.append(("post", url, kwargs["json"]))
        yield self

    async def json(self):
        return {"ok": True, "url": "wss://example.invalid/socket"}

    def raise_for_status(self):
        pass

    async def close(self):
        pass

    @asynccontextmanager
    async def connect(self, url, *, heartbeat):
        yield self

    async def __aiter__(self):
        yield aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, '{"type":"hello"}', "")
        if len(self.opens) == 1:
            yield aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, json.dumps(self.envelope), "")
        else:
            self.reconnected.set()
        await asyncio.Future()

    async def send_json(self, data):
        self.events.append(("ack", data))
        self.acked.set()

    async def run_command(self, command, args):
        self.events.append(("run", command, args))
        return "<b>x</b> /idea_10"


async def deliver(user_id, url=RESPONSE_URL, *, channel_id=None, public_channels=None):
    slack = FakeSlack({
        "type": "slash_commands", "envelope_id": "abc",
        "payload": {
            "user_id": user_id, "channel_id": channel_id, "command": "/money", "text": "", "response_url": url,
        },
    })
    listener = SlackCommands(
        "token", "OWNER", slack.run_command, public_channels=public_channels, http=slack, connect=slack.connect,
    )
    listener.start()
    try:
        await asyncio.wait_for(slack.acked.wait(), 1)
        await asyncio.gather(*listener._pending)
    finally:
        await listener.stop()
    return slack.events


@pytest.mark.parametrize(("channel_id", "public_channels", "response_type"), [
    ("CBOT123", {"CBOT123"}, "in_channel"),
    ("CGENERAL", {"CBOT123"}, "ephemeral"),
    ("CBOT123", None, "ephemeral"),
    ("CBOT123", set(), "ephemeral"),
])
async def test_owner_command_ack_precedes_execution_and_reply(channel_id, public_channels, response_type):
    assert await deliver("OWNER", channel_id=channel_id, public_channels=public_channels) == [
        ("ack", {"envelope_id": "abc"}),
        ("run", "money", []),
        ("post", RESPONSE_URL, {"response_type": response_type, "text": "*x* /idea 10"}),
    ]


async def test_non_owner_only_gets_ack():
    assert await deliver("OTHER") == [("ack", {"envelope_id": "abc"})]


async def test_no_post_to_non_slack_response_url():
    events = await deliver("OWNER", "https://hooks.slack.com.example.org/commands/test")
    assert not any(event[0] == "post" for event in events)


async def test_disconnect_opens_a_new_connection():
    slack = FakeSlack({"type": "disconnect", "reason": "refresh_requested"})
    delays = []

    async def sleep(delay):
        delays.append(delay)
        await asyncio.sleep(0)

    listener = SlackCommands("token", "OWNER", slack.run_command, http=slack, connect=slack.connect, sleep=sleep)
    listener.start()
    try:
        await asyncio.wait_for(slack.reconnected.wait(), 1)
    finally:
        await listener.stop()
    assert slack.opens == ["Bearer token", "Bearer token"]
    assert delays == [1]
