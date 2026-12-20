"""Slack mirror formatting and delivery through an in-memory HTTP transport."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from mrmrktkt.dashboard.slack import (
    SlackNotifier,
    current_topic,
    html_to_mrkdwn,
    topic_for,
)


@pytest.mark.parametrize(("key", "mark", "expected"), [
    ("problem:hunt:x", "🚨", "alerts"),
    ("hunt:idea:7:bought", "✅", "hunting"),
    ("hunt:budget:x", "⚠️", "alerts"),
    ("hold:rebalance:2026-12", "✅", "hold"),
    ("crypto:trades:2026-12-18", "✅", "crypto"),
    ("daily:2026-12-18", "✅", "daily"),
    ("month:2026-12", "✅", "daily"),
    ("fixed:problem:hunt:x", "✅", "alerts"),
    ("bot:start:x", "✅", "alerts"),
    (None, None, "alerts"),
])
def test_topic_for(key, mark, expected):
    assert topic_for(key, mark) == expected


def _routing_notifier(posted):
    def post(request):
        posted.append(json.loads(request.content)["channel"])
        return httpx.Response(200, json={"ok": True})

    return SlackNotifier(
        "test-token", "CDEFAULT", channels={"hunting": "CHUNTING", "crypto": "CCRYPTO"},
        transport=httpx.MockTransport(post),
    )


async def test_send_routes_mapped_topic_and_falls_back_to_default():
    posted = []
    slack = _routing_notifier(posted)
    await slack.send("Idea", topic="hunting")
    await slack.send("Rebalance", topic="hold")
    await slack.send("Reply", topic=None)
    await slack.aclose()
    assert posted == ["CHUNTING", "CDEFAULT", "CDEFAULT"]


async def test_duplicate_guard_is_per_channel():
    posted = []
    slack = _routing_notifier(posted)
    await slack.send("Update", topic="hunting")
    await slack.send("Update", topic="crypto")
    await slack.send("Update", topic="hunting")
    await slack.aclose()
    assert posted == ["CHUNTING", "CCRYPTO"]


async def test_mirror_uses_topic_at_call_time():
    posted = []
    slack = _routing_notifier(posted)
    token = current_topic.set("hunting")
    try:
        slack.mirror("Idea")
        current_topic.set("crypto")
        await slack.aclose()
    finally:
        current_topic.reset(token)
    assert posted == ["CHUNTING"]


def test_html_to_mrkdwn():
    html = (
        "<b>A &amp; B</b> <code><i>x</i> &lt; 2</code>\n"
        "<pre><code>one\n<b>two</b></code></pre>\n"
        "<blockquote expandable>first\n<em>second</em></blockquote>\n"
        '<a href="https://example.com">details</a> & 1 < 2 > 0'
    )
    assert html_to_mrkdwn(html) == (
        "*A &amp; B* `x &lt; 2`\n"
        "```one\ntwo```\n"
        "> first\n> _second_\n"
        "<https://example.com|details> &amp; 1 &lt; 2 &gt; 0"
    )


async def test_send_posts_converted_text_to_channel():
    requests = []

    def post(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    slack = SlackNotifier("test-token", "C123", transport=httpx.MockTransport(post))
    assert await slack.send("<b>Alert</b>") is True
    await slack.aclose()

    request, = requests
    assert request.method == "POST"
    assert str(request.url) == "https://slack.com/api/chat.postMessage"
    assert request.headers["Authorization"] == "Bearer test-token"
    assert json.loads(request.content) == {
        "channel": "C123", "text": "*Alert*", "mrkdwn": True,
        "unfurl_links": False, "unfurl_media": False,
    }


async def test_slack_command_style_rewrites_only_standalone_commands():
    texts = []

    def post(request):
        texts.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    slack = SlackNotifier("test-token", "C123", transport=httpx.MockTransport(post))
    untouched = "https://example.com/idea_10 /idea_10more /done_7_extra"
    await slack.send(f"/idea_10 · /done_7. {untouched}")
    slack.slack_command_style = True
    await slack.send(f"/idea_10 · /done_7. {untouched}")
    await slack.aclose()
    assert texts == [f"/idea_10 · /done_7. {untouched}", f"/idea 10 · /done 7. {untouched}"]


async def test_api_rejection_is_not_retried():
    requests = []

    def post(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": False, "error": "not_in_channel"})

    slack = SlackNotifier("test-token", "C123", transport=httpx.MockTransport(post))
    assert await slack.send("Alert") is False
    await slack.aclose()
    assert len(requests) == 1


async def test_rate_limit_waits_for_retry_after_then_succeeds():
    responses = iter([
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json={"ok": True}),
    ])
    slack = SlackNotifier("test-token", "C123", transport=httpx.MockTransport(lambda _: next(responses)))
    with patch("mrmrktkt.dashboard.slack.asyncio.sleep", new_callable=AsyncMock) as sleep:
        assert await slack.send("Alert") is True
    await slack.aclose()
    sleep.assert_awaited_once_with(7)


async def test_duplicate_window_uses_converted_text_and_acceptance_time():
    now = 0
    posted = []

    def post(request):
        posted.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    slack = SlackNotifier("test-token", "C123", transport=httpx.MockTransport(post), clock=lambda: now)
    assert await slack.send("<b>Alert</b>") is True
    now = 599
    assert await slack.send("<strong>Alert</strong>") is True
    assert posted == ["*Alert*"]
    now = 601
    assert await slack.send("<b>Alert</b>") is True
    await slack.aclose()
    assert posted == ["*Alert*", "*Alert*"]


async def test_mirror_posts_in_call_order():
    posted = []

    async def post(request):
        text = json.loads(request.content)["text"]
        if text == "first":
            await asyncio.sleep(0)
        posted.append(text)
        return httpx.Response(200, json={"ok": True})

    slack = SlackNotifier("test-token", "C123", transport=httpx.MockTransport(post))
    slack.mirror("first")
    slack.mirror("second")
    slack.mirror("third")
    await slack.aclose()
    assert posted == ["first", "second", "third"]
