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
