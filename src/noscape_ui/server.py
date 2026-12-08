"""Loopback-only static UI server with a narrow proxy to the local Core API."""

from __future__ import annotations

import json
import os
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from noscape_core.config import Settings

_STATIC_DIR = Path(__file__).with_name("static")
_MAX_BODY_BYTES = 1_048_576
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_BOT_PAGE = re.compile(r"/bots/[a-z0-9][a-z0-9-]{1,62}")
_PAGE_PATHS = {
    "/",
    "/dashboard",
    "/catalogue",
    "/containers",
    "/health",
    "/status",
    "/settings",
    "/login",
}


def _core_url() -> str:
    default_port = Settings.from_env().port
    value = os.getenv("NOSCAPE_CORE_URL", f"http://127.0.0.1:{default_port}").strip().rstrip("/")
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("NOSCAPE_CORE_URL must be an HTTP loopback origin") from exc
    if (
        parsed.scheme != "http"
        or parsed.hostname not in _LOOPBACK_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("NOSCAPE_CORE_URL must be an HTTP loopback origin")
    return value


class NoscapeUIHandler(SimpleHTTPRequestHandler):
    """Serve packaged assets and proxy only versioned Core API requests."""

    server_version = "NoscapeUI/0.1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(_STATIC_DIR), **kwargs)

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'",
        )
        super().end_headers()

    def _valid_local_host(self) -> bool:
        try:
            host = urlsplit("//" + self.headers.get("Host", ""))
            port = host.port if host.port is not None else 80
            return (
                host.hostname in _LOOPBACK_HOSTS
                and host.username is None
                and host.password is None
                and not host.path
                and not host.query
                and not host.fragment
                and port == self.server.server_port
            )
        except ValueError:
            return False

    def _valid_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:
            return True  # Non-browser local clients do not send Origin.
        try:
            parsed = urlsplit(origin)
            return (
                parsed.scheme == "http"
                and parsed.hostname in _LOOPBACK_HOSTS
                and (parsed.port if parsed.port is not None else 80) == self.server.server_port
                and parsed.username is None
                and parsed.password is None
                and parsed.path in {"", "/"}
                and not parsed.query
                and not parsed.fragment
            )
        except ValueError:
            return False

    def do_GET(self) -> None:
        if not self._valid_local_host():
            self.send_error(421, "Requests must use the local UI origin")
            return
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            self._proxy_api("GET")
            return
        if path in _PAGE_PATHS or _BOT_PAGE.fullmatch(path):
            self.path = "/index.html"
        super().do_GET()

    def do_POST(self) -> None:
        if not self._valid_local_host() or not self._valid_origin():
            self.send_error(403, "Cross-origin or non-local request rejected")
            return
        if not self.path.startswith("/api/v1/"):
            self.send_error(404, "Not found")
            return
        self._proxy_api("POST")

    def list_directory(self, _path: str):
        self.send_error(404, "Directory listing is disabled")
        return None

    def _proxy_api(self, method: str) -> None:
        parsed = urlsplit(self.path)
        if (
            parsed.scheme
            or parsed.netloc
            or not parsed.path.startswith("/api/v1/")
            or ".." in parsed.path.split("/")
        ):
            self.send_error(400, "Invalid API path")
            return

        body = b""
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400, "Invalid Content-Length")
                return
            if length < 0 or length > _MAX_BODY_BYTES:
                self.send_error(413, "Request body too large")
                return
            if length and self.headers.get_content_type() != "application/json":
                self.send_error(415, "Expected application/json")
                return
            body = self.rfile.read(length)

        try:
            request = Request(
                f"{_core_url()}{parsed.path}"
                + (f"?{parsed.query}" if parsed.query else ""),
                data=body if method == "POST" else None,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                method=method,
            )
            with urlopen(request, timeout=900) as response:
                payload = response.read()
                self._send_api_response(response.status, payload)
        except HTTPError as exc:
            self._send_api_response(exc.code, exc.read())
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            payload = json.dumps(
                {"detail": f"Unable to reach Noscape Core: {exc}"}
            ).encode("utf-8")
            self._send_api_response(502, payload)

    def _send_api_response(self, status: int, payload: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def run() -> None:
    """Start the local UI server; it never binds to a LAN/WAN interface."""
    settings = Settings.from_env()
    try:
        port = int(os.getenv("NOSCAPE_UI_PORT", "4173"))
    except ValueError as exc:
        raise ValueError("NOSCAPE_UI_PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise ValueError("NOSCAPE_UI_PORT must be between 1 and 65535")

    server = ThreadingHTTPServer(("127.0.0.1", port), NoscapeUIHandler)
    print(
        f"Noscape UI: http://127.0.0.1:{port} "
        f"(Core API: {_core_url()}, Core default port: {settings.port})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Noscape UI...")
    finally:
        server.server_close()


if __name__ == "__main__":
    run()
