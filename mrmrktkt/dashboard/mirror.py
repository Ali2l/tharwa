"""Local dashboard shell with a live upstream and isolated saved-copy fallback.

Only market-data clients are constructed here. The normal dashboard reads a
local snapshot; no engine, executable broker, or Telegram client is started.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response

from mrmrktkt.core.config import AppConfig
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.dashboard.access import DashboardHostMiddleware
from mrmrktkt.dashboard.app import _contained_file, _ContainedStaticFiles, create_app
from mrmrktkt.execution.base import PositionInfo
from mrmrktkt.sleeves.ledger import SleeveLedger
from mrmrktkt.storage.database import Database
from mrmrktkt.strategy.signals import Instrument

logger = logging.getLogger(__name__)
COPY_UNAVAILABLE = (
    "The bot cannot be reached from this computer right now. This page shows a saved copy. "
    "Use /pause on Telegram if you need to stop trading."
)
_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailer", "transfer-encoding", "upgrade", "host", "content-length",
}
_PROXY_HEADERS = {
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip", "via",
}


class ReadOnlyBroker:
    """Read saved stock holdings; deliberately provide no order capability."""

    def __init__(self, ledger: SleeveLedger):
        self.ledger = ledger

    async def get_open_orders(self) -> list:
        return []

    async def get_positions(self) -> list[PositionInfo]:
        totals: dict[str, float] = {}
        for sleeve in ("hold", "hunt"):
            try:
                positions = await self.ledger.positions(sleeve)
            except KeyError:
                continue
            for position in positions:
                totals[position.symbol] = totals.get(position.symbol, 0) + position.quantity
        return [PositionInfo(symbol, Instrument.STOCK, quantity, 0.0, 0.0, 0.0)
                for symbol, quantity in totals.items()]

    async def place_order(self, *args, **kwargs):
        raise RuntimeError("Saved copies cannot place orders")

    async def cancel_order(self, *args, **kwargs):
        raise RuntimeError("Saved copies cannot cancel orders")


async def _read_only_stock_list():
    raise RuntimeError("Saved copies cannot generate Hunting reports")


class _MirrorAccess:
    """Enforce direct loopback reads; upstream owns validation of live writes."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def checked(_scope, checked_receive, checked_send):
            await self.app(scope, checked_receive, checked_send)

        # The copy has no write handler: every non-GET API request must receive
        # its explanatory 503 even if it carries an old token or Origin.
        policy_scope = {**scope, "method": "GET"} if scope["type"] == "http" else scope
        await DashboardHostMiddleware(checked, allowed_hosts=[], remote_read=False)(
            policy_scope, receive, send,
        )


@dataclass
class _Snapshot:
    db: Database
    client: httpx.AsyncClient
    path: Path
    taken_at: str
    bars: object = None
    crypto_market: object = None
    _closing_task: asyncio.Task | None = field(default=None, init=False, repr=False)

    async def close(self):
        # Cancellation of a request/watcher must not abandon an old database,
        # or close a market-data session while its worker thread is using it.
        if self._closing_task is None:
            self._closing_task = asyncio.create_task(self._dispose(), name="mirror-copy-close")
        cancelled = False
        while not self._closing_task.done():
            try:
                await asyncio.shield(self._closing_task)
            except asyncio.CancelledError:
                cancelled = True
        try:
            self._closing_task.result()
        finally:
            if cancelled:
                raise asyncio.CancelledError

    async def _dispose(self):
        # Quote caches own workers that can outlive the request's short deadline.
        try:
            tasks = []
            for provider in (self.bars, self.crypto_market):
                cache = getattr(provider, "_valuation_price_cache", None)
                task = getattr(cache, "_inflight", None)
                if task is not None:
                    tasks.append(task)
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            try:
                await self.client.aclose()
            finally:
                try:
                    if self.crypto_market is not None:
                        await self.crypto_market.close()
                finally:
                    try:
                        session = getattr(getattr(self.bars, "_client", None), "_session", None)
                        if session is not None:
                            await asyncio.to_thread(session.close)
                    finally:
                        await self.db.close()


async def _build_snapshot(data_dir: Path, path: Path, taken_at: str) -> _Snapshot:
    from mrmrktkt.crypto_swing.market import BinancePublic
    from mrmrktkt.data.alpaca_bars import AlpacaDailyBars
    from mrmrktkt.data.halal_list import fetch_halal_list
    from mrmrktkt.sleeves.monitor import SleeveMonitor

    config_file = data_dir / "config.yaml"
    # load_config logs validation inputs, which a private downloaded config may
    # contain. Fail generically here without putting those inputs in a log.
    config = AppConfig(**(yaml.safe_load(config_file.read_text()) or {})) if config_file.exists() else AppConfig()
    config.dashboard.host = "127.0.0.1"
    config.dashboard.remote_read = False
    config.dashboard.allowed_hosts = []
    db = Database(path)
    bars = crypto_market = None
    try:
        await db.initialize()
        ledger = SleeveLedger(db)
        key = os.environ.get("MRMRKTKT_ALPACA_API_KEY")
        secret = os.environ.get("MRMRKTKT_ALPACA_API_SECRET")
        if key and secret:
            bars = AlpacaDailyBars(key, secret)
        halal_list = partial(fetch_halal_list, data_dir, config.universe.halal_list_url,
                             max_age_days=config.universe.halal_list_max_age_days)
        if config.v2.crypto_swing.enabled:
            crypto_market = BinancePublic(data_dir / "crypto_swing")
        monitor = SleeveMonitor(ledger, bars, halal_list, config.v2, None,
                                crypto_market=crypto_market)
        state = {"saved_copy": True, "copy_at": taken_at, "mode": config.account_type,
                 "info": {"version": "saved copy", "mode": config.account_type}}
        app = create_app(EventBus(), db, broker=ReadOnlyBroker(ledger), config=config,
                         system_state=state, data_dir=data_dir, backup_location="mirror")
        app.state.sleeve_ledger = ledger
        app.state.sleeve_monitor = monitor
        app.state.hunt_reporting = None
        if config.v2.hunt.enabled:
            from mrmrktkt.hunt.scoring import HuntReporting
            from mrmrktkt.hunt.store import ThesisStore

            # The GET routes read existing ideas and reports. No analyst or
            # trading context is needed, and report generation is unavailable.
            app.state.hunt_reporting = HuntReporting(
                ThesisStore(db), ledger, bars, _read_only_stock_list, config.v2, data_dir=data_dir,
            )
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 0)),
            base_url="http://127.0.0.1", follow_redirects=False,
        )
        return _Snapshot(db, client, path, taken_at, bars, crypto_market)
    except BaseException:
        if crypto_market is not None:
            await crypto_market.close()
        session = getattr(getattr(bars, "_client", None), "_session", None)
        if session is not None:
            session.close()
        await db.close()
        raise


class Mirror:
    def __init__(self, data_dir: Path, upstream: str | None, *, upstream_transport=None):
        self.data_dir = data_dir.expanduser().resolve()
        self.upstream = upstream.rstrip("/") if upstream else None
        if self.upstream:
            parsed = urlsplit(self.upstream)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username or parsed.password or parsed.query or parsed.fragment):
                raise ValueError("Upstream must be an HTTP(S) URL without credentials, query, or fragment")
        self.source = "copy"
        self.upstream_last_ok: str | None = None
        self.failures = 0
        self.snapshot: _Snapshot | None = None
        self._manifest: bytes | None = None
        self._copy_lock = asyncio.Lock()
        self._upstream_client = httpx.AsyncClient(
            transport=upstream_transport, timeout=httpx.Timeout(65, connect=3),
            follow_redirects=False, trust_env=False,
        )

    def failed(self, *, request=False):
        self.failures += 1
        if request or self.failures >= 2:
            self.source = "copy"

    async def check_upstream(self):
        if not self.upstream:
            return
        try:
            async with asyncio.timeout(3):
                response = await self._upstream_client.get(
                    self.upstream + "/api/v2/system", timeout=3,
                )
                response.raise_for_status()
                if not isinstance(response.json(), dict):
                    raise TypeError("System response is not an object")
        except (httpx.HTTPError, ValueError, TypeError, TimeoutError):
            self.failed()
        else:
            self.failures = 0
            self.source = "live"
            self.upstream_last_ok = datetime.now(UTC).isoformat()

    def _read_manifest(self):
        raw = (self.data_dir / "current.json").read_bytes()
        value = json.loads(raw)
        name, taken_at = value["db"], value["taken_at"]
        if (not isinstance(name, str) or Path(name).name != name
                or any(char in name for char in ("\\", ":", "\0"))
                or not name.startswith("mrmrktkt-") or not name.endswith(".db")):
            raise ValueError("Invalid snapshot name")
        if not isinstance(taken_at, str):
            raise TypeError("Invalid snapshot date")
        parsed_at = datetime.fromisoformat(taken_at)
        if parsed_at.tzinfo is None:
            raise ValueError("Snapshot date must include a timezone")
        root = (self.data_dir / "snapshots").resolve()
        if root.parent != self.data_dir or root.name != "snapshots":
            raise ValueError("Snapshots folder must be inside the mirror data folder")
        path = (root / name).resolve(strict=True)
        if path.parent != root or not path.is_file():
            raise ValueError("Snapshot must be inside the snapshots folder")
        return raw, path, taken_at

    async def refresh_snapshot(self):
        async with self._copy_lock:
            try:
                raw, path, taken_at = self._read_manifest()
                if raw == self._manifest:
                    self._prune_snapshots()
                    return
                new = await _build_snapshot(self.data_dir, path, taken_at)
            except (OSError, ValueError, KeyError, TypeError):
                return
            except Exception:  # noqa: BLE001 - retain a valid copy after any new-copy failure
                # A broken new copy must never replace a working one. Avoid
                # printing parsed configuration or third-party exception text.
                logger.warning("New saved copy could not be opened; retaining the previous copy")
                return
            old, self.snapshot = self.snapshot, new
            self._manifest = raw
            if old is not None:
                await old.close()
            self._prune_snapshots()

    def _prune_snapshots(self):
        # The sync holds this lock from download through current.json publish.
        # Never delete a new candidate in the gap before it is published.
        import fcntl

        with (self.data_dir / ".sync.lock").open("a+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            try:
                self._prune_unlocked()
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _prune_unlocked(self):
        files = sorted((self.data_dir / "snapshots").glob("mrmrktkt-*.db"), reverse=True)
        keep = {self.snapshot.path} if self.snapshot else set()
        # A sync may have published again while this app was being constructed.
        try:
            keep.add(self._read_manifest()[1])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        for path in files:
            if len(keep) >= 2:
                break
            keep.add(path.resolve())
        for path in files:
            if path.resolve() not in keep:
                with suppress(OSError):
                    path.unlink()
                for suffix in ("-wal", "-shm"):
                    with suppress(OSError):
                        Path(str(path) + suffix).unlink()

    async def copy_response(self, request: Request) -> Response:
        if request.method != "GET":
            return JSONResponse({"detail": COPY_UNAVAILABLE}, status_code=503,
                                headers={"X-Mrmrktkt-Source": "copy"})
        async with self._copy_lock:
            snapshot = self.snapshot
            headers = {"X-Mrmrktkt-Source": "copy"}
            if snapshot is None:
                return JSONResponse({"detail": "No saved copy yet."}, status_code=503,
                                    headers=headers)
            headers["X-Mrmrktkt-Copy-At"] = snapshot.taken_at
            response = await snapshot.client.get(_request_path(request))
            return _response(response, headers)

    async def forward(self, request: Request) -> Response:
        connection_tokens = {item.strip().lower()
                             for item in request.headers.get("connection", "").split(",")}
        headers = {name: value for name, value in request.headers.items()
                   if name.lower() not in _HOP_HEADERS | _PROXY_HEADERS | connection_tokens}
        headers["accept-encoding"] = "identity"
        outgoing = self._upstream_client.build_request(
            request.method, self.upstream + _request_path(request),
            content=await request.body(), headers=headers,
        )
        response = await self._upstream_client.send(outgoing, stream=True)
        try:
            # Preserve encoded bytes as well as their original content type.
            body = b"".join([chunk async for chunk in response.aiter_raw()])
            headers = {name: value for name, value in response.headers.items()
                       if name.lower() not in _HOP_HEADERS}
            return Response(body, status_code=response.status_code,
                            headers={**headers, "X-Mrmrktkt-Source": "live"})
        finally:
            await response.aclose()

    async def poll(self):
        while True:
            await asyncio.sleep(10)
            await self.check_upstream()

    async def watch_snapshots(self):
        while True:
            await asyncio.sleep(10)
            await self.refresh_snapshot()

    async def close(self):
        await self._upstream_client.aclose()
        async with self._copy_lock:
            if self.snapshot is not None:
                await self.snapshot.close()


def _request_path(request: Request) -> str:
    path = request.scope.get("raw_path", request.url.path.encode()).decode("ascii")
    query = request.scope.get("query_string", b"").decode("ascii")
    return path + ("?" + query if query else "")


def _response(response: httpx.Response, extra: dict[str, str]) -> Response:
    # HTTPX has decoded transfer/content encodings before exposing .content.
    headers = {name: value for name, value in response.headers.items()
               if name.lower() not in _HOP_HEADERS | {"content-encoding"}}
    return Response(response.content, status_code=response.status_code, headers={**headers, **extra})


def create_mirror_app(data_dir: Path, upstream: str | None = None, *, upstream_transport=None) -> FastAPI:
    mirror = Mirror(Path(data_dir), upstream, upstream_transport=upstream_transport)

    @asynccontextmanager
    async def lifespan(app):
        await mirror.refresh_snapshot()
        await mirror.check_upstream()
        poller = asyncio.create_task(mirror.poll(), name="mirror-health")
        watcher = asyncio.create_task(mirror.watch_snapshots(), name="mirror-snapshots")
        try:
            yield
        finally:
            poller.cancel()
            watcher.cancel()
            await asyncio.gather(poller, watcher, return_exceptions=True)
            await mirror.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.mirror = mirror

    @app.get("/api/mirror/status")
    async def status():
        await mirror.refresh_snapshot()
        return {"source": mirror.source,
                "copy_at": mirror.snapshot.taken_at if mirror.snapshot else None,
                "upstream_last_ok": mirror.upstream_last_ok,
                "upstream": mirror.upstream is not None}

    @app.websocket("/ws")
    async def websocket(websocket: WebSocket):
        if "websocket.http.response" in websocket.scope.get("extensions", {}):
            await websocket.send_denial_response(Response(status_code=404))
        else:
            await websocket.close()

    @app.api_route("/ws", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
    @app.api_route("/events", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
    @app.api_route("/api/events", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
    async def no_streams():
        raise HTTPException(status_code=404)

    @app.middleware("http")
    async def api(request: Request, call_next):
        path = request.url.path
        if path in {"/ws", "/events", "/api/events"}:
            return Response(status_code=404)
        if path == "/api/mirror/status" or not path.startswith("/api/"):
            return await call_next(request)
        if path != "/api/v2/analyst-test":
            await mirror.refresh_snapshot()
        if mirror.source == "live":
            try:
                return await mirror.forward(request)
            except (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError):
                mirror.failed(request=True)
        if path == "/api/v2/analyst-test":
            return JSONResponse({"detail": "not available yet"}, status_code=503,
                                headers={"X-Mrmrktkt-Source": "copy"})
        return await mirror.copy_response(request)

    # Wrap dispatch too: never turn a remote/forged request into a trusted
    # loopback request when forwarding it to the bot.
    app.add_middleware(_MirrorAccess)

    frontend = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if (frontend / "assets").is_dir():
        app.mount("/assets", _ContainedStaticFiles(str(frontend)), name="spa-assets")

    @app.get("/{path:path}")
    async def spa(path: str):
        file = _contained_file(str(frontend), path) if path else None
        file = file or _contained_file(str(frontend), "index.html")
        if file is None:
            raise HTTPException(status_code=404)
        return FileResponse(file)

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path,
                        default=os.environ.get("MRMRKTKT_MIRROR_DATA", "~/.mrmrktkt-mirror"))
    parser.add_argument("--port", type=int, default=os.environ.get("MRMRKTKT_MIRROR_PORT", "9000"))
    parser.add_argument("--upstream", default=os.environ.get("MRMRKTKT_MIRROR_UPSTREAM"))
    parser.add_argument("--host", choices=["127.0.0.1"],
                        default=os.environ.get("MRMRKTKT_MIRROR_HOST", "127.0.0.1"))
    args = parser.parse_args()
    if args.host != "127.0.0.1":
        parser.error("The mirror must bind to 127.0.0.1")
    import uvicorn

    uvicorn.run(create_mirror_app(args.data, args.upstream), host=args.host, port=args.port,
                proxy_headers=False)


if __name__ == "__main__":
    main()
