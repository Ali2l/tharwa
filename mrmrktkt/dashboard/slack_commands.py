"""Owner-only Slack slash commands over Socket Mode."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable

import aiohttp

from mrmrktkt.dashboard.slack import html_to_mrkdwn, slack_command_names
from mrmrktkt.dashboard.telegram import _message_parts

logger = logging.getLogger(__name__)

_OPEN_URL = "https://slack.com/api/apps.connections.open"


def parse_command(command: str, text: str) -> tuple[str, list[str]]:
    command = command.removeprefix("/").lower()
    args = text.split()
    if command in ("idea", "done") and len(args) == 1 and re.fullmatch(r"[0-9]{1,18}", args[0]):
        return f"{command}_{args[0]}", []
    return command, args


class SlackCommands:
    def __init__(
        self, app_token: str, owner_user_id: str,
        run_command: Callable[[str, list[str]], Awaitable[str]], *,
        public_channels: frozenset[str] | set[str] | None = None,
        slack_command_names=slack_command_names, http=None, connect=None, sleep=asyncio.sleep,
    ) -> None:
        self._app_token = app_token
        self._owner = owner_user_id
        self._run_command = run_command
        self._public_channels = frozenset(public_channels or ())
        self._command_names = slack_command_names
        self._http = http
        self._connect = connect
        self._sleep = sleep
        self._task: asyncio.Task | None = None
        self._pending: set[asyncio.Task] = set()
        self._backoff = 1

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._listen(), name="slack-commands")

    async def stop(self) -> None:
        if self._task is None:
            return
        tasks = [self._task, *self._pending]
        for task in tasks:
            task.cancel()
        # Leaving the ws_connect context also closes the active socket.
        _, pending = await asyncio.wait(tasks, timeout=5)
        for task in pending:
            task.cancel()
        self._task = None
        if self._http is not None:
            try:
                async with asyncio.timeout(5):
                    await self._http.close()
            except Exception as exc:  # noqa: BLE001 - never interrupt bot shutdown
                logger.warning("Slack commands shutdown failed (%s)", type(exc).__name__)
            self._http = None

    async def _listen(self) -> None:
        while True:
            try:
                if self._http is None:
                    self._http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
                error = await self._connection()
            except Exception as exc:  # noqa: BLE001 - reconnect without exposing socket URLs
                logger.warning("Slack commands connection failed (%s)", type(exc).__name__)
                error = None
            if error:
                logger.warning("Slack commands unavailable (%s)", error)
                await self._sleep(300)
            else:
                await self._sleep(self._backoff)
                self._backoff = min(self._backoff * 2, 60)

    async def _connection(self) -> str | None:
        """Return an error name only when the next open should wait five minutes."""
        headers = {
            "Authorization": f"Bearer {self._app_token}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        async with self._http.post(_OPEN_URL, headers=headers, allow_redirects=False) as response:
            result = await response.json()
            if result.get("ok") is False:
                error = result.get("error")
                if isinstance(error, str) and re.fullmatch(r"[a-z0-9_]{1,64}", error):
                    return error
                return "unknown_error"
            response.raise_for_status()
            if result.get("ok") is not True:
                raise ValueError

        connect = self._connect or self._http.ws_connect
        async with connect(result["url"], heartbeat=30) as socket:
            listening = False
            async for frame in socket:
                if frame.type != aiohttp.WSMsgType.TEXT:
                    break
                envelope = frame.json()
                kind = envelope.get("type")
                if kind == "hello" and not listening:
                    listening = True
                    self._backoff = 1
                    logger.info("Slack commands listening")
                elif kind == "disconnect":
                    return "link_disabled" if envelope.get("reason") == "link_disabled" else None
                elif envelope.get("envelope_id"):
                    await socket.send_json({"envelope_id": envelope["envelope_id"]})
                    if kind == "slash_commands":
                        task = asyncio.create_task(self._handle(envelope.get("payload")))
                        self._pending.add(task)
                        task.add_done_callback(self._pending.discard)
        return None

    async def _handle(self, payload: dict | None) -> None:
        if not self._owner or not isinstance(payload, dict) or payload.get("user_id") != self._owner:
            logger.warning("Ignored unauthorized Slack command")
            return
        try:
            command, args = parse_command(payload["command"], payload.get("text", ""))
            html = await self._run_command(command, args)
            url = payload.get("response_url")
            if not isinstance(url, str) or not url.startswith("https://hooks.slack.com/"):
                return
            channel_id = payload.get("channel_id")
            response_type = "ephemeral"
            if isinstance(channel_id, str) and channel_id in self._public_channels:
                response_type = "in_channel"
            for part in _message_parts(html, keep_remainder=True):
                text = self._command_names(html_to_mrkdwn(part))
                body = {"response_type": response_type, "text": text}
                async with self._http.post(url, json=body, timeout=10, allow_redirects=False) as response:
                    response.raise_for_status()
        except Exception as exc:  # noqa: BLE001 - exceptions can include the private reply URL
            logger.warning("Slack command failed (%s)", type(exc).__name__)
