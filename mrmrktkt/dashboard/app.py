"""FastAPI application factory for the Tharwa dashboard.

Creates the app, mounts API routes, and serves the React SPA.
"""
from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from mrmrktkt import __version__
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.dashboard.access import DashboardHostMiddleware
from mrmrktkt.storage.database import Database

logger = logging.getLogger(__name__)


def _contained_file(root: str, path: str) -> str | None:
    """Return a canonical contained file, rejecting foreign path syntax on any OS."""
    if any(char in path for char in ("\\", ":", "\0")) or os.path.isabs(path):
        return None
    try:
        root = os.path.realpath(root)
        candidate = os.path.realpath(os.path.join(root, path))
        if os.path.commonpath([root, candidate]) != root:
            return None
        return candidate if os.path.isfile(candidate) else None
    except (OSError, ValueError):
        return None


class _ContainedStaticFiles(StaticFiles):
    """Retain StaticFiles caching while sharing SPA containment and path checks."""

    def __init__(self, frontend_root: str) -> None:
        self.frontend_root = frontend_root
        super().__init__(directory=os.path.join(frontend_root, "assets"))

    async def get_response(self, path, scope):
        # StaticFiles normalizes paths before lookup; inspect the original too.
        if any(char in scope["path"] for char in ("\\", ":", "\0")):
            raise HTTPException(status_code=404)
        return await super().get_response(path, scope)

    def lookup_path(self, path):
        # get_response already rejected foreign syntax in the original URL.
        # StaticFiles.get_path introduces native separators on Windows; convert
        # only those generated separators back to URL syntax for the helper.
        path = path.replace(os.sep, "/")
        candidate = _contained_file(self.frontend_root, "assets/" + path)
        if candidate is not None:
            try:
                asset_root = os.path.realpath(self.directory)
                if os.path.commonpath([asset_root, candidate]) == asset_root:
                    return candidate, os.stat(candidate)
            except (OSError, ValueError):
                pass
        return "", None


def create_app(
    event_bus: EventBus,
    db: Database,
    broker: Any = None,
    crypto_broker: Any = None,
    config: Any = None,
    system_state: dict | None = None,
    ml_models: Any = None,
    crypto_ml_models: Any = None,
    ollama_analyzer: Any = None,
    trading_control: Any = None,
    data_dir: Path | None = None,
    backup_location: Literal["bot", "mirror"] = "bot",
) -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="Tharwa Dashboard",
        description="Automated Halal Trading System Dashboard",
        version=__version__,
    )

    # CORS middleware for React/Vite dev server
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    dashboard = getattr(config, "dashboard", None)
    # Added last so access policy wraps CORS and every HTTP/WS route and mount.
    app.add_middleware(
        DashboardHostMiddleware, allowed_hosts=getattr(dashboard, "allowed_hosts", []),
        remote_read=getattr(dashboard, "remote_read", False),
    )
    bind_host = getattr(dashboard, "host", "127.0.0.1")
    try:
        loopback_bind = ipaddress.ip_address(bind_host).is_loopback
    except ValueError:
        loopback_bind = bind_host.lower() == "localhost"
    if not loopback_bind:
        exposure = (
            "data is readable by anyone who can reach the port and sends an allowed Host"
            if getattr(dashboard, "remote_read", False)
            else "remote clients get 403 (remote_read is off)"
        )
        logger.warning(
            "Dashboard binds to %s: %s. Prefer an SSH tunnel: "
            "ssh -L 9000:127.0.0.1:9000 <host>", bind_host, exposure,
        )

    # Store shared dependencies in app state
    app.state.event_bus = event_bus
    app.state.db = db
    app.state.data_dir = Path(data_dir) if data_dir is not None else (db._db_path.parent if db is not None else None)
    app.state.backup_location = backup_location
    app.state.broker = broker
    app.state.crypto_broker = crypto_broker
    app.state.config = config
    app.state.system_state = system_state or {}
    app.state.ml_models = ml_models
    app.state.crypto_ml_models = crypto_ml_models
    app.state.ollama_analyzer = ollama_analyzer
    from mrmrktkt.dashboard.controls import TradingControl

    app.state.trading_control = trading_control or TradingControl(db=db)
    app.state.trading_control.system_state = app.state.system_state

    # Check if React SPA build exists
    frontend_dist = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        "frontend",
        "dist",
    )
    has_spa = os.path.isdir(frontend_dist)

    # Always include API routes
    from mrmrktkt.dashboard.routes import api_router

    app.include_router(api_router)

    @app.get("/api/mirror/status", include_in_schema=False)
    async def not_a_mirror():
        # The SPA fallback must not impersonate the mirror capability endpoint.
        raise HTTPException(status_code=404)

    # WebSocket support for React SPA
    try:
        from mrmrktkt.dashboard.ws import ws_router

        app.include_router(ws_router)
    except ImportError:
        logger.debug("WebSocket module not available, skipping WS routes")

    # Serve built React SPA with proper fallback routing
    if has_spa:
        from fastapi.responses import FileResponse

        # Mount static assets (JS, CSS, images)
        frontend_root = os.path.realpath(frontend_dist)
        app.mount("/assets", _ContainedStaticFiles(frontend_root), name="spa-assets")

        @app.get("/{path:path}")
        async def spa_fallback(path: str):
            file_path = _contained_file(frontend_root, path) if path else None
            if file_path is not None:
                return FileResponse(file_path)
            index_html = _contained_file(frontend_root, "index.html")
            if index_html is None:
                raise HTTPException(status_code=404)
            return FileResponse(index_html)

        logger.info("Serving React SPA from %s", frontend_dist)

    logger.info("Dashboard app created")
    return app
