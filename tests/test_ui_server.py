from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from noscape_ui.server import NoscapeUIHandler, _core_url


def test_core_url_rejects_non_loopback_targets(monkeypatch):
    monkeypatch.setenv("NOSCAPE_CORE_URL", "http://example.com:8765")
    with pytest.raises(ValueError, match="loopback"):
        _core_url()


def test_core_url_rejects_credentials(monkeypatch):
    monkeypatch.setenv("NOSCAPE_CORE_URL", "http://user:pass@127.0.0.1:8765")
    with pytest.raises(ValueError, match="loopback"):
        _core_url()


def test_ui_serves_index_and_security_headers():
    server = ThreadingHTTPServer(("127.0.0.1", 0), NoscapeUIHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=2) as response:
            body = response.read().decode("utf-8")
            assert "Noscape Launcher" in body
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert response.headers["X-Frame-Options"] == "DENY"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_ui_rejects_non_api_post_paths():
    server = ThreadingHTTPServer(("127.0.0.1", 0), NoscapeUIHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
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
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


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

    core = ThreadingHTTPServer(("127.0.0.1", 0), FakeCoreHandler)
    core_thread = Thread(target=core.serve_forever, daemon=True)
    core_thread.start()
    monkeypatch.setenv("NOSCAPE_CORE_URL", f"http://127.0.0.1:{core.server_port}")

    ui = ThreadingHTTPServer(("127.0.0.1", 0), NoscapeUIHandler)
    ui_thread = Thread(target=ui.serve_forever, daemon=True)
    ui_thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{ui.server_port}/api/v1/health", timeout=2) as response:
            payload = response.read().decode("utf-8")
        assert '"status":"ok"' in payload
    finally:
        ui.shutdown()
        ui.server_close()
        ui_thread.join(timeout=2)
        core.shutdown()
        core.server_close()
        core_thread.join(timeout=2)


def test_core_url_uses_configured_core_port_when_unset(monkeypatch):
    monkeypatch.delenv("NOSCAPE_CORE_URL", raising=False)
    monkeypatch.setenv("NOSCAPE_PORT", "9876")
    assert _core_url() == "http://127.0.0.1:9876"
