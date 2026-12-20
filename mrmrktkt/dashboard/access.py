"""Socket-based dashboard access checks and strict HTTP Host validation."""
from __future__ import annotations

import hmac
import ipaddress
import os
import re

from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_PROXY_HEADERS = {
    b"forwarded", b"x-forwarded-for", b"x-forwarded-host", b"x-forwarded-proto",
    b"x-real-ip", b"via",
}
_DNS_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.?", re.ASCII)


def _host_name(value: str) -> str | None:
    """Parse a single authority; reject ambiguous hosts, ports and IPv6 syntax."""
    if not value or not value.isascii():
        return None
    value = value.lower()
    if value.startswith("["):
        end = value.find("]")
        if end < 0 or "%" in value:
            return None
        try:
            host = str(ipaddress.IPv6Address(value[1:end]))
        except ValueError:
            return None
        suffix = value[end + 1:]
        if suffix and not suffix.startswith(":"):
            return None
        port = suffix[1:] if suffix else None
    else:
        if value.count(":") > 1:
            return None
        host, separator, port = value.partition(":")
        if len(host) > 253 or _DNS_NAME.fullmatch(host) is None:
            return None
        port = port if separator else None
    if port is not None and (
        not port or not port.isdecimal() or len(port) > 5 or int(port) > 65535
    ):
        return None
    return host


def is_direct_loopback(scope: Scope) -> bool:
    """Proxy headers disqualify even loopback socket peers from local access."""
    client = scope.get("client")
    return (
        client is not None and client[0] in {"127.0.0.1", "::1"}
        and not any(name.lower() in _PROXY_HEADERS for name, _ in scope["headers"])
    )


class DashboardHostMiddleware:
    """Apply dashboard access policy before every HTTP/WS route and mount."""

    def __init__(self, app: ASGIApp, allowed_hosts: list[str], remote_read: bool = False) -> None:
        self.app = app
        self.remote_read = remote_read
        self.allowed_hosts = _LOCAL_HOSTS.copy()
        for value in allowed_hosts:
            # Configuration may use bare IPv6; HTTP headers must use brackets.
            try:
                host = str(ipaddress.IPv6Address(value)) if ":" in value and "[" not in value else _host_name(value)
            except ValueError:
                host = _host_name(value)
            if host is None:
                raise ValueError(f"Invalid dashboard.allowed_hosts entry: {value!r}")
            self.allowed_hosts.add(host)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in {"http", "websocket"}:
            if not self.remote_read and not is_direct_loopback(scope):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse(
                        {"detail": "Dashboard reads require a direct loopback client"}, status_code=403,
                    )(scope, receive, send)
                return
            values = [value for name, value in scope["headers"] if name.lower() == b"host"]
            host = _host_name(values[0].decode("latin-1")) if len(values) == 1 else None
            if host is None or host not in self.allowed_hosts:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await PlainTextResponse("Invalid Host header", status_code=400)(scope, receive, send)
                return
            if not self.remote_read and host not in _LOCAL_HOSTS:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse(
                        {"detail": "Dashboard reads require a direct loopback client and local Host"}, status_code=403,
                    )(scope, receive, send)
                return
            if scope["type"] == "http" and scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
                from mrmrktkt.dashboard.controls import ensure_local_write

                try:
                    if host not in _LOCAL_HOSTS:
                        raise HTTPException(status_code=403, detail="Trading controls require a local Host")
                    ensure_local_write(Request(scope))
                    token = os.environ.get("MRMRKTKT_DASHBOARD_TOKEN", "")
                    tokens = [value for name, value in scope["headers"] if name.lower() == b"x-control-token"]
                    if token and (len(tokens) != 1 or not hmac.compare_digest(tokens[0], token.encode("utf-8"))):
                        raise HTTPException(status_code=401, detail="Invalid control token")
                except HTTPException as exc:
                    await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(scope, receive, send)
                    return
            if scope["type"] == "websocket":
                # Browser WebSockets do not use CORS. Their Origin must also name
                # a trusted dashboard host; nonbrowser clients may omit Origin.
                origins = [value for name, value in scope["headers"] if name.lower() == b"origin"]
                if origins:
                    scheme, separator, authority = origins[0].decode("latin-1").partition("://")
                    origin_host = _host_name(authority) if separator and scheme.lower() in {"http", "https"} else None
                    if len(origins) != 1 or origin_host not in self.allowed_hosts:
                        await send({"type": "websocket.close", "code": 1008})
                        return
        await self.app(scope, receive, send)
