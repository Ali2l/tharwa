"""Dashboard reads trust a validated Host and the real socket peer only."""
import logging
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from httpx import Headers
from starlette.websockets import WebSocketDisconnect

from mrmrktkt.core.config import AppConfig
from mrmrktkt.core.event_bus import EventBus
from mrmrktkt.dashboard.app import create_app


def _app(*, remote_read=False, allowed_hosts=(), host="127.0.0.1"):
    config = AppConfig()
    config.dashboard.remote_read = remote_read
    config.dashboard.allowed_hosts = list(allowed_hosts)
    config.dashboard.host = host
    return create_app(EventBus(), None, config=config, system_state={"phase": "test"})


@pytest.mark.parametrize("host", [
    "localhost", "LOCALHOST:9000", "127.0.0.1:9000", "[::1]:9000", "[::1]",
    "TrAdInG.ExAmPlE:9000", "trading.example",
])
def test_allowed_host_names_with_optional_ports(host, dashboard_client_options):
    with TestClient(_app(remote_read=True, allowed_hosts=["TRADING.example:443"]), **dashboard_client_options) as client:
        response = client.get("/api/system", headers={"host": host})
        assert response.status_code == 200
        assert response.json() == {"phase": "test"}


def test_foreign_host_rebinding_rejected_before_reads_writes_and_spa(dashboard_client_options):
    with TestClient(_app(), **dashboard_client_options) as client:
        for method, path in ((client.get, "/api/system"), (client.post, "/api/v2/pause"),
                             (client.get, "/"), (client.get, "/assets/example.js")):
            response = method(path, headers={"host": "evil.example"})
            assert response.status_code == 400
        assert not client.app.state.trading_control.paused


@pytest.mark.parametrize("host", [
    "", "localhost:", "localhost:bad", "localhost:65536", "localhost:1:2",
    "localhost,evil.example", "user@localhost", " localhost", "localhost/",
    "[::1", "[::1]suffix", "::1", "[::1%lo0]", "localhost\t",
])
def test_malformed_host_is_rejected(host, dashboard_client_options):
    with TestClient(_app(), **dashboard_client_options) as client:
        assert client.get("/api/system", headers={"host": host}).status_code == 400


def test_missing_and_duplicate_host_are_rejected(dashboard_client_options):
    app = _app()

    async def without_host(scope, receive, send):
        # TestClient supplies Host even when removed from the httpx request.
        if scope["type"] in {"http", "websocket"}:
            scope = {**scope, "headers": [(key, value) for key, value in scope["headers"] if key != b"host"]}
        await app(scope, receive, send)

    with TestClient(without_host, **dashboard_client_options) as client:
        assert client.get("/api/system").status_code == 400
        with pytest.raises(WebSocketDisconnect) as error, client.websocket_connect("ws://localhost:9000/ws"):
            pytest.fail("WebSocket without Host was accepted")
        assert error.value.code == 1008
    with TestClient(app, **dashboard_client_options) as client:
        for values in (("localhost", "localhost"), ("localhost", "evil.example")):
            assert client.get("/api/system", headers=[("host", value) for value in values]).status_code == 400


@pytest.mark.parametrize("remote_read", [False, True])
def test_remote_read_opt_in_never_grants_writes(remote_read):
    app = _app(remote_read=remote_read, allowed_hosts=["trading.example"])
    app.state.ollama_analyzer = SimpleNamespace(enabled=False)
    with TestClient(app, client=("192.0.2.10", 1234), base_url="http://trading.example:9000") as client:
        forged = {"x-forwarded-for": "127.0.0.1", "forwarded": "for=127.0.0.1;host=localhost"}
        response = client.get("/api/system", headers=forged)
        assert response.status_code == (200 if remote_read else 403)
        if remote_read:
            assert response.json() == {"phase": "test"}
        else:
            for path in ("/api/positions", "/api/crypto/positions", "/api/v2/settings"):
                assert client.get(path, headers=forged).status_code == 403
        for path in ("/api/v2/pause", "/api/ollama/toggle"):
            assert client.post(path, headers=forged).status_code == 403
        assert not app.state.trading_control.paused
        assert not app.state.ollama_analyzer.enabled


def test_local_write_still_rejects_foreign_origin(dashboard_client_options):
    app = _app(remote_read=True)
    app.state.ollama_analyzer = SimpleNamespace(enabled=False)
    with TestClient(app, **dashboard_client_options) as client:
        for path in ("/api/v2/pause", "/api/ollama/toggle"):
            assert client.post(path, headers={"origin": "https://evil.example"}).status_code == 403
        assert not app.state.trading_control.paused
        assert not app.state.ollama_analyzer.enabled
        response = client.post("/api/ollama/toggle", headers={"origin": "http://localhost:9000"})
        assert response.status_code == 200 and response.json() == {"enabled": True}
        assert app.state.ollama_analyzer.enabled


def test_websocket_rejects_foreign_host_and_remote_client_before_accept(dashboard_client_options):
    with TestClient(_app(), **dashboard_client_options) as client:
        with (
            pytest.raises(WebSocketDisconnect) as error,
            client.websocket_connect("ws://localhost:9000/ws", headers={"host": "evil.example"}),
        ):
            pytest.fail("Foreign Host was accepted")
        assert error.value.code == 1008
    with TestClient(_app(), client=("192.0.2.10", 1234), base_url="http://localhost") as client:
        with (
            pytest.raises(WebSocketDisconnect) as error,
            client.websocket_connect("ws://localhost:9000/ws", headers={"x-forwarded-for": "127.0.0.1"}),
        ):
            pytest.fail("Remote WebSocket was accepted")
        assert error.value.code == 1008


def test_websocket_rejects_foreign_malformed_and_duplicate_origins(dashboard_client_options):
    origins = [
        ("https://evil.example",), ("null",), ("http://localhost/",),
        ("http://localhost?query",), ("http://localhost#fragment",),
        ("http://user@localhost",), ("http://localhost:bad",),
        ("http://localhost\t",), ("ftp://localhost",),
        ("http://localhost", "http://localhost"),
    ]
    with TestClient(_app(), **dashboard_client_options) as client:
        for values in origins:
            with (
                pytest.raises(WebSocketDisconnect) as error,
                client.websocket_connect("ws://localhost:9000/ws", headers=Headers(
                    [("origin", value) for value in values],
                )),
            ):
                pytest.fail(f"Untrusted WebSocket Origin was accepted: {values!r}")
            assert error.value.code == 1008


@pytest.mark.parametrize("remote_read,peer,host,origin", [
    (False, "127.0.0.1", "localhost", None),
    (False, "127.0.0.1", "localhost", "http://localhost:5173"),
    (False, "::1", "[::1]", "http://[::1]:9000"),
    (True, "192.0.2.10", "trading.example", "https://TRADING.example"),
])
def test_websocket_allowed_clients_can_exchange_messages(remote_read, peer, host, origin, monkeypatch):
    from mrmrktkt.dashboard import ws

    monkeypatch.setattr(ws, "_manager", None)
    app = _app(remote_read=remote_read, allowed_hosts=["trading.example"])
    # TestClient cannot parse IPv6 URLs, so supply its bracketed Host explicitly.
    url_host = "localhost" if host.startswith("[") else host
    with TestClient(app, client=(peer, 1234), base_url=f"http://{url_host}:9000") as client:
        headers = {"host": f"{host}:9000"}
        if origin is not None:
            headers["origin"] = origin
        with client.websocket_connect(f"ws://{url_host}:9000/ws", headers=headers) as socket:
            socket.send_text("ping")
            assert socket.receive_json() == {"type": "pong"}
        client.portal.call(ws._manager.stop_state_push)


@pytest.mark.parametrize("remote_read", [False, True])
def test_non_loopback_warning_describes_effective_exposure(remote_read, caplog):
    with caplog.at_level(logging.WARNING, logger="mrmrktkt.dashboard.app"):
        _app(host="0.0.0.0", remote_read=remote_read)
    messages = [record.getMessage() for record in caplog.records if record.name == "mrmrktkt.dashboard.app"]
    assert len(messages) == 1
    assert "ssh -L 9000:127.0.0.1:9000 <host>" in messages[0]
    expected = "anyone who can reach the port and sends an allowed Host" if remote_read else "remote clients get 403"
    assert expected in messages[0]


def test_cors_has_only_explicit_local_origins(dashboard_client_options):
    with TestClient(_app(), **dashboard_client_options) as client:
        allowed = client.get("/api/system", headers={"origin": "http://localhost:5173"})
        foreign = client.get("/api/system", headers={"origin": "https://evil.example"})
        assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert "access-control-allow-origin" not in foreign.headers


@pytest.fixture
def spa_build(tmp_path, monkeypatch):
    from mrmrktkt.dashboard import app as app_module

    project = tmp_path / "site"
    build = project / "frontend" / "dist"
    (build / "assets").mkdir(parents=True)
    (build / "index.html").write_text("THE APP PAGE")
    (build / "assets" / "app.js").write_text("SAFE ASSET")
    outside = build.parent / "outside.txt"
    outside.write_text("OUTSIDE SECRET CONTENT")
    monkeypatch.setattr(app_module, "__file__", str(project / "mrmrktkt" / "dashboard" / "app.py"))
    return build, outside


@pytest.mark.parametrize("mount", ["", "/assets"])
@pytest.mark.parametrize("attack", [
    "../outside.txt", "..%2foutside.txt", "..%5coutside.txt", "absolute", "null",
    r"C:\Windows\win.ini", r"\\host\share\x", "file.js::$DATA", "symlink",
])
def test_spa_and_assets_never_serve_outside_files(attack, mount, spa_build, dashboard_client_options):
    build, outside = spa_build
    if attack == "symlink":
        link = build / ("assets" if mount else "") / "escape.txt"
        try:
            link.symlink_to(outside)
        except (NotImplementedError, OSError):
            pytest.skip("Symlinks are not available")
        attack = link.name
    elif attack == "absolute":
        attack = str(outside)
    elif attack == "null":
        attack = "../outside.txt\0.js"
    elif mount and attack.startswith(".."):
        attack = "../" + attack
    # Supply the ASGI path directly so httpx cannot normalize traversal away.
    request_path = f"{mount}/{attack}"
    app = _app()
    seen = []

    async def raw_request(scope, receive, send):
        if scope["type"] == "http":
            scope = {**scope, "path": unquote(request_path), "raw_path": request_path.encode()}
            seen.append(scope["path"])
        await app(scope, receive, send)

    with TestClient(raw_request, **dashboard_client_options) as client:
        response = client.get("/injected-path")
    assert seen == [unquote(request_path)]
    assert response.status_code in {200, 404}
    assert "OUTSIDE SECRET CONTENT" not in response.text
    if response.status_code == 200:
        assert response.text == "THE APP PAGE"


@pytest.mark.parametrize("index_state", ["missing", "external_symlink"])
def test_spa_missing_or_external_index_returns_404(index_state, spa_build, dashboard_client_options):
    build, outside = spa_build
    index = build / "index.html"
    index.unlink()
    if index_state == "external_symlink":
        try:
            index.symlink_to(outside)
        except (NotImplementedError, OSError):
            pytest.skip("Symlinks are not available")
    with TestClient(_app(), **dashboard_client_options) as client:
        for path in ("/", "/index.html", "/positions", "/assets/index.html"):
            response = client.get(path)
            assert response.status_code == 404
            assert "OUTSIDE SECRET CONTENT" not in response.text


@pytest.mark.parametrize("remote_read", [False, True])
def test_remote_access_covers_routes_and_static_mounts(remote_read, spa_build):
    with TestClient(_app(remote_read=remote_read), client=("192.0.2.10", 1234),
                    base_url="http://localhost:9000") as client:
        for path in ("/api/system", "/", "/assets/app.js", "/docs", "/openapi.json", "/unknown"):
            assert client.get(path).status_code == (200 if remote_read else 403)


@pytest.mark.parametrize("remote_read", [False, True])
@pytest.mark.parametrize("header", [
    "Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP", "Via",
])
def test_proxy_headers_make_loopback_remote_and_refuse_writes(
    remote_read, header, spa_build, dashboard_client_options, monkeypatch,
):
    from mrmrktkt.dashboard import ws

    monkeypatch.setattr(ws, "_manager", None)
    app = _app(remote_read=remote_read)
    app.state.ollama_analyzer = SimpleNamespace(enabled=False)
    with TestClient(app, **dashboard_client_options) as client:
        # Empty header values still indicate a proxy; header names are case-insensitive.
        headers = {header: ""}
        for path in ("/api/system", "/", "/assets/app.js"):
            assert client.get(path, headers=headers).status_code == (200 if remote_read else 403)
        for path in ("/api/v2/pause", "/api/ollama/toggle"):
            assert client.post(path, headers=headers).status_code == 403
        assert not app.state.ollama_analyzer.enabled
        if remote_read:
            with client.websocket_connect("ws://localhost:9000/ws", headers=headers) as socket:
                socket.send_text("ping")
                assert socket.receive_json() == {"type": "pong"}
            client.portal.call(ws._manager.stop_state_push)
        else:
            with pytest.raises(WebSocketDisconnect) as error, client.websocket_connect(
                "ws://localhost:9000/ws", headers=headers,
            ):
                pytest.fail("Proxied loopback WebSocket was accepted")
            assert error.value.code == 1008


@pytest.mark.parametrize("remote_read", [False, True])
def test_configured_host_is_never_local_for_reads_or_writes(remote_read, dashboard_client_options):
    with TestClient(_app(remote_read=remote_read, allowed_hosts=["trading.example"]),
                    **dashboard_client_options) as client:
        headers = {"host": "trading.example:9000"}
        assert client.get("/api/system", headers=headers).status_code == (200 if remote_read else 403)
        assert client.post("/api/ollama/toggle", headers=headers).status_code == 403
        if not remote_read:
            with pytest.raises(WebSocketDisconnect) as error, client.websocket_connect(
                "ws://localhost:9000/ws", headers=headers,
            ):
                pytest.fail("Nonlocal Host WebSocket was accepted without remote_read")
            assert error.value.code == 1008


@pytest.mark.parametrize("host", ["localhost:9000", "127.0.0.1", "[::1]:9000"])
def test_built_in_hosts_allow_direct_local_writes(host, dashboard_client_options):
    with TestClient(_app(), **dashboard_client_options) as client:
        assert client.post("/api/ollama/toggle", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("token", ["local-secret-token", "secret-\u2603"])
def test_optional_control_token_protects_all_write_endpoints(token, monkeypatch, dashboard_client_options, caplog):
    monkeypatch.setenv("MRMRKTKT_DASHBOARD_TOKEN", token)
    app = _app()

    @app.put("/future-control")
    async def future_control():
        return {"changed": True}

    # The SPA GET catch-all does not handle PUT, so the future route still resolves.
    endpoints = [
        ("POST", "/api/v2/pause", 503), ("POST", "/api/v2/resume", 503),
        ("POST", "/api/v2/sleeves/hunt/pause", 503),
        ("POST", "/api/v2/sleeves/hunt/resume", 503),
        ("POST", "/api/ollama/toggle", 200), ("PUT", "/future-control", 200),
    ]
    with TestClient(app, **dashboard_client_options) as client:
        for method, path, success in endpoints:
            for headers in ({}, {"X-Control-Token": "wrong"}):
                response = client.request(method, path, headers=headers)
                assert response.status_code == 401
                assert token not in response.text
            response = client.request(method, path, headers={b"X-Control-Token": token.encode("utf-8")})
            assert response.status_code == success
            assert token not in response.text
        assert client.get("/api/system").status_code == 200
        assert client.post("/api/ollama/toggle", headers=[
            (b"x-control-token", token.encode("utf-8")), (b"x-control-token", token.encode("utf-8")),
        ]).status_code == 401
    assert token not in caplog.text


@pytest.mark.parametrize("token", [None, ""])
def test_unset_or_empty_control_token_keeps_local_writes(token, monkeypatch, dashboard_client_options):
    if token is None:
        monkeypatch.delenv("MRMRKTKT_DASHBOARD_TOKEN", raising=False)
    else:
        monkeypatch.setenv("MRMRKTKT_DASHBOARD_TOKEN", token)
    with TestClient(_app(), **dashboard_client_options) as client:
        assert client.post("/api/ollama/toggle").status_code == 200
