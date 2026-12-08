"""Real Docker Engine E2E for the Rust Core HTTP API.

The workflow publishes a disposable healthchecked image to GHCR, then this
script starts the compiled Rust Core against the host Docker socket.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


BOT_ID = "noscape-rust-e2e"
IMAGE = os.environ["NOSCAPE_RUST_E2E_IMAGE"]
BINARY = os.environ["NOSCAPE_RUST_CORE_BINARY"]


def request(base: str, path: str, method: str = "GET", payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            body = raw.decode(errors="replace")
        return error.code, body


def wait_for_core(base: str, process: subprocess.Popen):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Rust Core exited early with code {process.returncode}")
        try:
            status, body = request(base, "/api/v1/health")
            if status == 200 and body.get("docker") == "available":
                return
        except (OSError, TimeoutError):
            pass
        time.sleep(0.25)
    raise TimeoutError("Rust Core did not become healthy with Docker available")


def main():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    with tempfile.TemporaryDirectory(prefix="noscape-rust-e2e-") as temp:
        root = Path(temp)
        manifests = root / "manifests"
        manifests.mkdir()
        state_db = root / "state" / "noscape.db"
        manifest = {
            "manifest_version": 1,
            "bot_id": BOT_ID,
            "name": "Noscape Rust E2E",
            "description": "Disposable image used by Rust Core Docker integration tests.",
            "version": IMAGE.rsplit(":", 1)[1],
            "image": IMAGE,
            "release_repository": "vzsca/noscape-rust-e2e",
            "min_core_version": "0.1.0",
            "environment": [],
            "volumes": [{"name": "data", "target": "/data"}],
            "healthcheck": {"startup_timeout_seconds": 30, "poll_interval_seconds": 0.5},
            "installable": True,
        }
        (manifests / f"{BOT_ID}.json").write_text(json.dumps(manifest), encoding="utf-8")

        env = os.environ.copy()
        env.update({
            "NOSCAPE_HOST": "127.0.0.1",
            "NOSCAPE_PORT": str(port),
            "NOSCAPE_STATE_DB": str(state_db),
            "NOSCAPE_MANIFEST_DIR": str(manifests),
            "RUST_LOG": "info",
        })
        process = subprocess.Popen(
            [BINARY], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True,
        )
        container_id = None
        volume_name = f"noscape-{BOT_ID}-data"
        base = f"http://127.0.0.1:{port}"
        try:
            wait_for_core(base, process)

            status, catalogue = request(base, "/api/v1/bots")
            assert status == 200 and [bot["bot_id"] for bot in catalogue] == [BOT_ID]

            status, installed = request(
                base, f"/api/v1/bots/{BOT_ID}/install", "POST", {"environment": {}}
            )
            assert status == 201, installed
            container_id = installed["container_id"]
            assert installed["version"] == manifest["version"]
            assert installed["state"] == "running"
            assert installed["image_digest"].startswith("sha256:")

            status, containers = request(base, "/api/v1/containers")
            assert status == 200
            assert any(item["id"] == container_id[:12] for item in containers)

            status, logs = request(base, f"/api/v1/containers/{container_id}/logs?tail=50")
            assert status == 200
            assert any("noscape rust e2e ready" in line for line in logs["lines"]), logs

            for action in ("stop", "start", "restart"):
                status, result = request(
                    base, f"/api/v1/containers/{container_id}/{action}", "POST", {}
                )
                expected_state = "exited" if action == "stop" else "running"
                assert status == 200 and result["state"] == expected_state, (action, result)

            status, deployment = request(base, f"/api/v1/bots/{BOT_ID}/deployment")
            assert status == 200
            assert deployment["container_id"] == container_id
            assert deployment["version"] == manifest["version"]

            status, history = request(base, f"/api/v1/bots/{BOT_ID}/history")
            assert status == 200 and len(history) == 1
            assert history[0]["action"] == "install"

            # Restart the Rust Core process while leaving the Docker container
            # and named volume intact. The same deployment must be recovered
            # from SQLite without creating a duplicate container.
            process.terminate()
            process.wait(timeout=10)
            process = subprocess.Popen(
                [BINARY], env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True,
            )
            wait_for_core(base, process)

            status, recovered = request(base, f"/api/v1/bots/{BOT_ID}/deployment")
            assert status == 200
            assert recovered["container_id"] == container_id
            assert recovered["version"] == manifest["version"]

            status, recovered_history = request(base, f"/api/v1/bots/{BOT_ID}/history")
            assert status == 200 and len(recovered_history) == 1
            assert recovered_history[0]["action"] == "install"

            status, containers = request(base, "/api/v1/containers")
            assert status == 200
            assert sum(item["id"] == container_id[:12] for item in containers) == 1

            print(
                "Rust Core Docker E2E passed: install, healthcheck, managed listing, logs, "
                "stop/start/restart, SQLite persistence across Core process restart and history."
            )
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            if container_id:
                subprocess.run(
                    ["docker", "rm", "-f", container_id],
                    check=False,
                    capture_output=True,
                )
            subprocess.run(
                ["docker", "volume", "rm", "-f", volume_name],
                check=False,
                capture_output=True,
            )
            if process.stdout:
                output = process.stdout.read()
                if process.returncode not in (0, -15):
                    print(output)


if __name__ == "__main__":
    main()
