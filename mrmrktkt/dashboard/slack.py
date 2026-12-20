"""Best-effort, ordered Slack mirror for outgoing Telegram notifications."""

import asyncio
import contextvars
import logging
import re
import time
from collections import OrderedDict
from html import escape
from html.parser import HTMLParser

import httpx

from mrmrktkt.core.circuit_breaker import CircuitBreaker

logger = logging.getLogger(__name__)

TOPICS = ("alerts", "daily", "hunting", "hold", "crypto")
current_topic: contextvars.ContextVar[str | None] = contextvars.ContextVar("slack_topic", default=None)

_MARKERS = {
    "b": "*", "strong": "*", "i": "_", "em": "_",
    "s": "~", "strike": "~", "del": "~", "code": "`", "pre": "```",
}


def topic_for(key: str | None, mark: str | None) -> str:
    """Warnings, alarms and pauses take precedence over the message key."""
    if mark in ("🚨", "⚠️", "⏸️") or key is None:
        return "alerts"
    if key.startswith("hunt:"):
        return "hunting"
    if key.startswith("hold:"):
        return "hold"
    if key.startswith("crypto:"):
        return "crypto"
    if key.startswith(("daily:", "week:", "month:")):
        return "daily"
    return "alerts"


class _MrkdwnParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._code_depth = 0
        self._quote_depth = 0
        self._links: list[bool] = []

    def handle_data(self, data: str) -> None:
        # HTMLParser has already unescaped the Telegram entities.
        text = escape(data, quote=False)
        if self._quote_depth:
            text = text.replace("\n", "\n> ")
        self.parts.append(text)

    def handle_starttag(self, tag, attrs) -> None:
        if self._code_depth:
            if tag in ("code", "pre"):
                self._code_depth += 1
            return
        if tag in _MARKERS:
            self.parts.append(_MARKERS[tag])
            if tag in ("code", "pre"):
                self._code_depth = 1
        elif tag == "blockquote":
            self._quote_depth += 1
            self.parts.append("> ")
        elif tag == "a":
            href = dict(attrs).get("href")
            self._links.append(bool(href))
            if href:
                self.parts.append(f"<{escape(href, quote=False)}|")

    def handle_endtag(self, tag: str) -> None:
        if self._code_depth:
            if tag not in ("code", "pre"):
                return
            self._code_depth -= 1
            if self._code_depth:
                return
        if tag in _MARKERS:
            self.parts.append(_MARKERS[tag])
        elif tag == "blockquote" and self._quote_depth:
            self._quote_depth -= 1
        elif tag == "a" and self._links and self._links.pop():
            self.parts.append(">")


def html_to_mrkdwn(html: str) -> str:
    """Retain Telegram formatting while escaping literal Slack control characters."""
    parser = _MrkdwnParser()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts)


def slack_command_names(text: str) -> str:
    """Convert standalone numbered commands, leaving links and longer words intact."""
    return re.sub(
        r"\b\w+://\S+|(?<![\w/])(/(?:idea|done))_([0-9]+)(?![\w/])",
        lambda match: f"{match[1]} {match[2]}" if match[1] else match[0],
        text,
    )


class SlackNotifier:
    def __init__(
        self, token: str, channel_id: str, *, channels: dict[str, str] | None = None,
        slack_command_style: bool = False, transport=None, clock=time.monotonic,
    ) -> None:
        self._token = token
        self._channel_id = channel_id
        self._channels = channels or {}
        self.slack_command_style = slack_command_style
        self._transport = transport
        self._clock = clock
        self._client: httpx.AsyncClient | None = None
        self._circuit = CircuitBreaker(failure_threshold=5, recovery_timeout=120.0)
        self._accepted: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._waiting: set[tuple[str, str]] = set()
        self._lock = asyncio.Lock()
        self._pending: set[asyncio.Task] = set()
        self._closing = False

    @property
    def enabled(self) -> bool:
        return bool(self._token and self._channel_id)

    async def send(self, html: str, topic: str | None = None) -> bool:
        """Reserve the channel and converted text before queuing to suppress retries."""
        if not self.enabled:
            return False
        channel = self._channels.get(topic) if topic is not None else None
        if not isinstance(channel, str) or not channel:
            channel = self._channel_id
        text = html_to_mrkdwn(html)
        if self.slack_command_style:
            text = slack_command_names(text)
        key = (channel, text)
        last = self._accepted.get(key)
        if key in self._waiting or (last is not None and self._clock() - last < 600):
            return True

        self._waiting.add(key)
        try:
            async with self._lock:
                if not self._circuit.is_available():
                    logger.warning("Slack circuit breaker open, skipping send")
                    return False
                if not await self._post(channel, text):
                    return False
                self._accepted[key] = self._clock()
                self._accepted.move_to_end(key)
                if len(self._accepted) > 500:
                    self._accepted.popitem(last=False)
                return True
        finally:
            self._waiting.remove(key)

    async def _post(self, channel: str, text: str) -> bool:
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self._transport, timeout=10.0,
                headers={"Authorization": f"Bearer {self._token}"},
            )
        body = {
            "channel": channel, "text": text, "mrkdwn": True,
            "unfurl_links": False, "unfurl_media": False,
        }
        for attempt in range(3):
            delay = 2 ** attempt
            try:
                response = await self._client.post("https://slack.com/api/chat.postMessage", json=body)
            except (httpx.RequestError, OSError):
                logger.warning("Slack request failed")
            else:
                if response.status_code == 200:
                    return self._check_result(response)
                if response.status_code == 429:
                    try:
                        delay = min(30, max(0, int(response.headers.get("Retry-After", "1"))))
                    except ValueError:
                        delay = 1
                elif not 500 <= response.status_code < 600:
                    logger.warning("Slack rejected request")
                    return False
            self._circuit.record_failure()
            if attempt < 2:
                await asyncio.sleep(delay)
        logger.warning("Slack delivery failed after three attempts")
        return False

    def _check_result(self, response: httpx.Response) -> bool:
        """Slack can reject a message with HTTP 200. Never log its response body."""
        try:
            result = response.json()
        except ValueError:
            result = None
        if isinstance(result, dict) and result.get("ok") is True:
            self._circuit.record_success()
            return True
        error = result.get("error") if isinstance(result, dict) else None
        if not isinstance(error, str) or not re.fullmatch(r"[a-z0-9_]{1,64}", error):
            error = "unknown_error"
        logger.warning("Slack rejected message (%s)", error)
        return False

    def mirror(self, html: str) -> None:
        """Queue a notification without awaiting Slack on the Telegram path."""
        try:
            if not self.enabled or self._closing:
                return
            if len(self._pending) >= 200:
                logger.warning("Slack queue full, dropping notification")
                return
            loop = asyncio.get_running_loop()
            task = loop.create_task(self._mirror(html, current_topic.get()))
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)
        except Exception:  # noqa: BLE001 - keep scheduling failures off the Telegram path
            logger.warning("Could not schedule Slack notification")

    async def _mirror(self, html: str, topic: str | None) -> None:
        try:
            await self.send(html, topic)
        except Exception:  # noqa: BLE001 - task exceptions can contain sensitive data
            logger.warning("Slack notification failed")

    async def aclose(self) -> None:
        self._closing = True
        if self._pending:
            _, pending = await asyncio.wait(self._pending, timeout=5.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        if self._client is not None:
            await self._client.aclose()
