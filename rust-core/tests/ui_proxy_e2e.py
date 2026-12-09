"""Smoke-test the real local UI proxy against the compiled Rust Core."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


BOT_ID = "noscape-rust-ui-e2e"
BINARY = os.environ["NOSCAPE_RUST_CORE_BINARY"]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(base: str, path: str, method: str = "GET", payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None, response.headers
    except urllib.error.HTTPError as error:
        raw = error.read()
        return error.code, json.loads(raw) if raw else None, error.headers


def wait_for_ui(base: str, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Noscape UI exited early with code {process.returncode}")
        try:
            status, body, _ = request(base, "/api/v1/health")
            if status == 200 and body.get("docker") == "available":
                return
        except (OSError, TimeoutError, urllib.error.URLError):
            pass
        time.sleep(0.25)
    raise TimeoutError("Noscape UI did not proxy a healthy Rust Core response")


def stop_process(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main() -> None:
    core_port = free_port()
    ui_port = free_port()

    with tempfile.TemporaryDirectory(prefix="noscape-rust-ui-e2e-") as temp:
        root = Path(temp)
        manifests = root / "manifests"
        manifests.mkdir()
        state_db = root / "state" / "noscape.db"
        manifest = {
            "manifest_version": 1,
            "bot_id": BOT_ID,
            "name": "Noscape Rust UI E2E",
            "description": "Fixture used to validate the real UI-to-Rust-Core proxy.",
            "version": "0.1.1",
            "image": "ghcr.io/vzsca/noscape-rust-ui-e2e:0.1.1",
            "release_repository": f"vzsca/{BOT_ID}",
            "min_core_version": "0.1.0",
            "environment": [],
            "volumes": [],
            "healthcheck": {"startup_timeout_seconds": 30, "poll_interval_seconds": 0.5},
            "installable": False,
            "availability_note": "Installation is disabled in this proxy smoke-test fixture.",
        }
        (manifests / f"{BOT_ID}.json").write_text(json.dumps(manifest), encoding="utf-8")

        env = os.environ.copy()
        env.update({
            "NOSCAPE_HOST": "127.0.0.1",
            "NOSCAPE_PORT": str(core_port),
            "NOSCAPE_STATE_DB": str(state_db),
            "NOSCAPE_MANIFEST_DIR": str(manifests),
            "NOSCAPE_UI_PORT": str(ui_port),
            "NOSCAPE_CORE_URL": f"http://127.0.0.1:{core_port}",
            "RUST_LOG": "info",
        })

        core = subprocess.Popen(
            [BINARY], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        ui = None
        ui_base = f"http://127.0.0.1:{ui_port}"
        try:
            # The UI's actual console entry point is used, not a test proxy.
            ui = subprocess.Popen(
                [sys.executable, "-m", "noscape_ui.server"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            wait_for_ui(ui_base, ui)

            status, health, headers = request(ui_base, "/api/v1/health")
            assert status == 200 and health["status"] == "ok", health
            assert health["docker"] == "available"
            assert headers.get("X-Content-Type-Options") == "nosniff"
            assert headers.get("Content-Security-Policy")

            status, catalogue, _ = request(ui_base, "/api/v1/bots")
            assert status == 200 and [bot["bot_id"] for bot in catalogue] == [BOT_ID], (
                status, catalogue
            )

            status, missing, _ = request(
                ui_base, f"/api/v1/bots/{BOT_ID}/deployment"
            )
            assert status == 404 and missing["detail"] == "Bot has no deployment", missing

            status, invalid, _ = request(
                ui_base,
                f"/api/v1/bots/{BOT_ID}/configuration",
                "POST",
                {"environment": {}},
            )
            assert status == 422, invalid

            print(
                "Rust Core UI proxy E2E passed: health, Docker availability, catalogue, "
                "forwarded 404/422 responses and UI security headers."
            )
        finally:
            if ui is not None:
                stop_process(ui)
            stop_process(core)
            for process in (ui, core):
                if process is not None and process.stdout:
                    output = process.stdout.read()
                    if process.returncode not in (0, -15):
                        print(output)


if __name__ == "__main__":
    main()
