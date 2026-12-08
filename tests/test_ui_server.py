from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from noscape_ui.server import NoscapeUIHandler, _core_url


def _serve(handler=NoscapeUIHandler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _close(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_core_url_rejects_non_loopback_targets(monkeypatch):
    monkeypatch.setenv("NOSCAPE_CORE_URL", "http://example.com:8765")
    with pytest.raises(ValueError, match="loopback"):
        _core_url()


def test_core_url_rejects_credentials(monkeypatch):
    monkeypatch.setenv("NOSCAPE_CORE_URL", "http://user:pass@127.0.0.1:8765")
    with pytest.raises(ValueError, match="loopback"):
        _core_url()


def test_core_url_uses_configured_core_port_when_unset(monkeypatch):
    monkeypatch.delenv("NOSCAPE_CORE_URL", raising=False)
    monkeypatch.setenv("NOSCAPE_PORT", "9876")
    assert _core_url() == "http://127.0.0.1:9876"


def test_ui_serves_index_and_security_headers():
    server, thread = _serve()
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=2) as response:
            body = response.read().decode("utf-8")
            assert "Noscape Launcher" in body
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert response.headers["X-Frame-Options"] == "DENY"
            assert "form-action 'self'" in response.headers["Content-Security-Policy"]
    finally:
        _close(server, thread)


@pytest.mark.parametrize("path", ["/dashboard", "/catalogue", "/containers", "/health", "/status", "/settings", "/login", "/bots/sample-bot"])
def test_client_side_routes_serve_the_app_shell(path):
    server, thread = _serve()
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}{path}", timeout=2) as response:
            assert response.status == 200
            assert "Noscape Launcher" in response.read().decode("utf-8")
    finally:
        _close(server, thread)


def test_static_modules_are_served_with_javascript_content_type():
    server, thread = _serve()
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}/assets/js/main.js", timeout=2) as response:
            assert "javascript" in response.headers.get("Content-Type", "")
            assert "startRouter" in response.read().decode("utf-8")
    finally:
        _close(server, thread)


def test_unknown_routes_and_directory_listing_are_not_exposed():
    server, thread = _serve()
    try:
        for path in ("/not-a-page", "/assets/"):
            with pytest.raises(HTTPError) as error:
                urlopen(f"http://127.0.0.1:{server.server_port}{path}", timeout=2)
            assert error.value.code == 404
    finally:
        _close(server, thread)


def test_ui_rejects_non_api_post_paths():
    server, thread = _serve()
    try:
        request = Request(
            f"http://127.0.0.1:{server.server_port}/somewhere",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(HTTPError) as error:
            urlopen(request, timeout=2)
        assert error.value.code == 404
    finally:
        _close(server, thread)


def test_ui_rejects_cross_origin_post_even_for_bodyless_actions():
    server, thread = _serve()
    try:
        request = Request(
            f"http://127.0.0.1:{server.server_port}/api/v1/bots/sample-bot/rollback",
            headers={"Origin": "http://attacker.example"},
            method="POST",
        )
        with pytest.raises(HTTPError) as error:
            urlopen(request, timeout=2)
        assert error.value.code == 403
    finally:
        _close(server, thread)


@pytest.mark.parametrize("host", ["attacker.example", "user@127.0.0.1"])
def test_ui_rejects_non_local_or_malformed_host_header(host):
    server, thread = _serve()
    try:
        request = Request(
            f"http://127.0.0.1:{server.server_port}/",
            headers={"Host": host if "@" in host else f"{host}:{server.server_port}"},
        )
        with pytest.raises(HTTPError) as error:
            urlopen(request, timeout=2)
        assert error.value.code == 421
    finally:
        _close(server, thread)


def test_ui_rejects_non_local_host_header():
    server, thread = _serve()
    try:
        request = Request(
            f"http://127.0.0.1:{server.server_port}/",
            headers={"Host": "attacker.example"},
        )
        with pytest.raises(HTTPError) as error:
            urlopen(request, timeout=2)
        assert error.value.code == 421
    finally:
        _close(server, thread)


def test_ui_proxy_forwards_only_to_configured_loopback_core(monkeypatch):
    from http.server import BaseHTTPRequestHandler

    class FakeCoreHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"status":"ok","version":"0.1.0","docker":"available"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            pass

    core, core_thread = _serve(FakeCoreHandler)
    monkeypatch.setenv("NOSCAPE_CORE_URL", f"http://127.0.0.1:{core.server_port}")
    ui, ui_thread = _serve()
    try:
        with urlopen(f"http://127.0.0.1:{ui.server_port}/api/v1/health", timeout=2) as response:
            payload = response.read().decode("utf-8")
        assert '"status":"ok"' in payload
    finally:
        _close(ui, ui_thread)
        _close(core, core_thread)



def test_ui_proxy_forwards_same_origin_post_to_core(monkeypatch):
    from http.server import BaseHTTPRequestHandler

    class FakeCoreHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            pass

    core, core_thread = _serve(FakeCoreHandler)
    monkeypatch.setenv("NOSCAPE_CORE_URL", f"http://127.0.0.1:{core.server_port}")
    ui, ui_thread = _serve()
    try:
        payload = b'{"environment":{"BOT_PREFIX":"n!"}}'
        request = Request(
            f"http://127.0.0.1:{ui.server_port}/api/v1/bots/sample-bot/install",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{ui.server_port}",
            },
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            assert response.status == 201
            assert response.read() == payload
    finally:
        _close(ui, ui_thread)
        _close(core, core_thread)
