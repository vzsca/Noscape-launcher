"""Exercise the packaged UI proxy against a live Python Core API instance."""

from __future__ import annotations

import json
from types import SimpleNamespace
import socket
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

import uvicorn

from noscape_core.api import create_app
from noscape_core.registry import ManifestRegistry
from noscape_core.state_store import DeploymentStore
from noscape_ui.server import NoscapeUIHandler


class IntegrationRuntime:
    """Small deterministic Docker runtime for the Core/API integration test."""

    def ping(self) -> bool:
        return True

    def list_managed(self) -> list[dict]:
        return [
            {
                "id": "abc123",
                "name": "sample-bot",
                "image": "ghcr.io/vzsca/sample-bot:1.2.3",
                "status": "Up",
                "state": "running",
                "created": None,
            }
        ]

    def get_managed(self, container_id: str):
        return SimpleNamespace(labels={"io.noscape.bot-id": "sample-bot"})

    def stop(self, container_id: str) -> dict:
        return {
            "id": container_id,
            "name": "sample-bot",
            "state": "exited",
            "action": "stop",
        }


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_core(server: uvicorn.Server, thread: threading.Thread) -> None:
    deadline = time.monotonic() + 5
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "Python Core did not start"


def test_ui_proxy_integrates_with_live_python_core(tmp_path, monkeypatch):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "description": "Integration fixture",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")

    core_port = _free_port()
    core_app = create_app(
        runtime_factory=IntegrationRuntime,
        registry_factory=lambda: ManifestRegistry(tmp_path),
        state_store_factory=lambda: DeploymentStore(tmp_path / "state.db"),
    )
    core = uvicorn.Server(
        uvicorn.Config(
            core_app,
            host="127.0.0.1",
            port=core_port,
            log_level="error",
            access_log=False,
        )
    )
    core_thread = threading.Thread(target=core.run, name="test-noscape-core", daemon=True)
    core_thread.start()

    ui = None
    ui_thread = None
    try:
        _wait_for_core(core, core_thread)
        monkeypatch.setenv("NOSCAPE_CORE_URL", f"http://127.0.0.1:{core_port}")

        ui = ThreadingHTTPServer(("127.0.0.1", 0), NoscapeUIHandler)
        ui_thread = threading.Thread(target=ui.serve_forever, daemon=True)
        ui_thread.start()
        origin = f"http://127.0.0.1:{ui.server_port}"

        with urlopen(f"{origin}/api/v1/health", timeout=3) as response:
            health = json.loads(response.read())
        assert health["status"] == "ok"
        assert health["docker"] == "available"

        with urlopen(f"{origin}/api/v1/bots", timeout=3) as response:
            bots = json.loads(response.read())
        assert [bot["bot_id"] for bot in bots] == ["sample-bot"]

        with urlopen(f"{origin}/api/v1/containers", timeout=3) as response:
            containers = json.loads(response.read())
        assert containers[0]["id"] == "abc123"
        assert containers[0]["state"] == "running"

        request = Request(
            f"{origin}/api/v1/containers/abc123/stop",
            data=b"",
            headers={"Origin": origin},
            method="POST",
        )
        with urlopen(request, timeout=3) as response:
            action = json.loads(response.read())
        assert action == {
            "id": "abc123",
            "name": "sample-bot",
            "state": "exited",
            "action": "stop",
        }
    finally:
        if ui is not None:
            ui.shutdown()
            ui.server_close()
        if ui_thread is not None:
            ui_thread.join(timeout=2)
        core.should_exit = True
        core_thread.join(timeout=5)
