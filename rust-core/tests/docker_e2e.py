"""Real Docker Engine E2E for the Rust Core HTTP API.

The workflow builds two disposable, versioned images in a local registry. A
loopback GitHub Releases fixture allows the real update endpoint to be tested
without depending on an external release or publishing test packages.
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


BOT_ID = "noscape-rust-e2e"
IMAGE = os.environ["NOSCAPE_RUST_E2E_IMAGE"]
BINARY = os.environ["NOSCAPE_RUST_CORE_BINARY"]
INITIAL_VERSION = "0.1.1"
UPDATE_VERSION = "0.1.2"


class ReleaseHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != f"/repos/vzsca/{BOT_ID}/releases?per_page=100":
            self.send_response(404)
            self.end_headers()
            return
        payload = [
            {"tag_name": "v0.1.1", "name": "E2E 0.1.1", "draft": False,
             "prerelease": False, "body": "Initial fixture release."},
            {"tag_name": "v0.1.2", "name": "E2E 0.1.2", "draft": False,
             "prerelease": False, "body": "Update fixture release."},
        ]
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args):
        return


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


def stop_process(process: subprocess.Popen):
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def assert_restart_policy(container_id: str):
    policy = subprocess.check_output(
        [
            "docker", "inspect", "--format",
            "{{.HostConfig.RestartPolicy.Name}}", container_id,
        ],
        text=True,
    ).strip()
    assert policy == "unless-stopped", (container_id, policy)

def main():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    release_server = ThreadingHTTPServer(("127.0.0.1", 0), ReleaseHandler)
    release_thread = threading.Thread(target=release_server.serve_forever, daemon=True)
    release_thread.start()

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
            "version": INITIAL_VERSION,
            "image": IMAGE,
            "release_repository": f"vzsca/{BOT_ID}",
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
            "NOSCAPE_GITHUB_API_BASE": f"http://127.0.0.1:{release_server.server_port}",
            "RUST_LOG": "info",
        })
        process = subprocess.Popen(
            [BINARY], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True,
        )
        container_id = None
        updated_container_id = None
        volume_name = f"noscape-{BOT_ID}-data"
        base = f"http://127.0.0.1:{port}"
        try:
            wait_for_core(base, process)

            status, catalogue = request(base, "/api/v1/bots")
            assert status == 200 and [bot["bot_id"] for bot in catalogue] == [BOT_ID]

            # A failed SQLite history write after Docker creates and starts the
            # candidate must remove that container and leave no recorded deployment.
            with sqlite3.connect(state_db) as connection:
                connection.execute(
                    """
                    CREATE TRIGGER reject_install_history
                    BEFORE INSERT ON deployment_history
                    WHEN NEW.action = 'install'
                    BEGIN
                        SELECT RAISE(ABORT, 'injected install history failure');
                    END
                    """
                )

            status, failed_install = request(
                base, f"/api/v1/bots/{BOT_ID}/install", "POST", {"environment": {}}
            )
            assert status == 503, failed_install

            status, missing_deployment = request(
                base, f"/api/v1/bots/{BOT_ID}/deployment"
            )
            assert status == 404, missing_deployment
            volume_after_failed_install = subprocess.run(
                ["docker", "volume", "inspect", volume_name],
                check=False, capture_output=True, text=True,
            )
            assert volume_after_failed_install.returncode != 0, (
                "A volume created by the failed install was not cleaned up: "
                + volume_after_failed_install.stdout + volume_after_failed_install.stderr
            )
            status, history = request(base, f"/api/v1/bots/{BOT_ID}/history")
            assert status == 200 and history == [], history
            status, containers = request(base, "/api/v1/containers")
            assert status == 200
            assert not any(item["name"].startswith(f"noscape-{BOT_ID}") for item in containers)

            with sqlite3.connect(state_db) as connection:
                connection.execute("DROP TRIGGER reject_install_history")

            status, installed = request(
                base, f"/api/v1/bots/{BOT_ID}/install", "POST", {"environment": {}}
            )
            assert status == 201, installed
            container_id = installed["container_id"]
            assert installed["version"] == INITIAL_VERSION
            assert installed["state"] == "running"
            assert installed["image_digest"].startswith("sha256:")
            volume_after_successful_install = subprocess.run(
                ["docker", "volume", "inspect", volume_name],
                check=False, capture_output=True, text=True,
            )
            assert volume_after_successful_install.returncode == 0, (
                "Successful install did not retain its named volume: "
                + volume_after_successful_install.stderr
            )
            assert_restart_policy(container_id)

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
            assert deployment["version"] == INITIAL_VERSION

            status, history = request(base, f"/api/v1/bots/{BOT_ID}/history")
            assert status == 200 and len(history) == 1
            assert history[0]["action"] == "install"

            # Inject a SQLite history-write failure. The update must fail
            # cleanly, remove its candidate and bring the old container back.
            with sqlite3.connect(state_db) as connection:
                connection.execute(
                    """
                    CREATE TRIGGER reject_update_history
                    BEFORE INSERT ON deployment_history
                    WHEN NEW.action = 'update'
                    BEGIN
                        SELECT RAISE(ABORT, 'injected update history failure');
                    END
                    """
                )

            status, failed_update = request(
                base, f"/api/v1/bots/{BOT_ID}/update", "POST",
                {"version": UPDATE_VERSION, "environment": {}},
            )
            assert status == 503, failed_update

            status, deployment = request(base, f"/api/v1/bots/{BOT_ID}/deployment")
            assert status == 200
            assert deployment["container_id"] == container_id
            assert deployment["version"] == INITIAL_VERSION
            assert deployment["status"] == "running"

            status, containers = request(base, "/api/v1/containers")
            assert status == 200
            assert sum(item["id"] == container_id[:12] for item in containers) == 1
            assert not any(
                item["name"].startswith(f"noscape-{BOT_ID}-{UPDATE_VERSION}-")
                for item in containers
            )

            status, history = request(base, f"/api/v1/bots/{BOT_ID}/history")
            assert status == 200 and [item["action"] for item in history] == ["install"]

            with sqlite3.connect(state_db) as connection:
                connection.execute("DROP TRIGGER reject_update_history")

            # Exercise the actual release lookup, image replacement and rollback
            # against two tags in the disposable local registry.
            status, updated = request(
                base, f"/api/v1/bots/{BOT_ID}/update", "POST",
                {"version": UPDATE_VERSION, "environment": {}},
            )
            assert status == 200, updated
            updated_container_id = updated["container_id"]
            assert updated_container_id != container_id
            assert updated["version"] == UPDATE_VERSION
            assert updated["state"] == "running"
            assert_restart_policy(updated_container_id)

            status, deployment = request(base, f"/api/v1/bots/{BOT_ID}/deployment")
            assert status == 200
            assert deployment["container_id"] == updated_container_id
            assert deployment["version"] == UPDATE_VERSION

            status, history = request(base, f"/api/v1/bots/{BOT_ID}/history")
            assert status == 200 and [item["action"] for item in history] == ["update", "install"]

            # A failed history write after Docker switched deployments must
            # restore the previously active (newer) container and keep SQLite aligned.
            with sqlite3.connect(state_db) as connection:
                connection.execute(
                    """
                    CREATE TRIGGER reject_rollback_history
                    BEFORE INSERT ON deployment_history
                    WHEN NEW.action = 'rollback'
                    BEGIN
                        SELECT RAISE(ABORT, 'injected rollback history failure');
                    END
                    """
                )

            status, failed_rollback = request(
                base, f"/api/v1/bots/{BOT_ID}/rollback", "POST"
            )
            assert status == 503, failed_rollback

            status, deployment = request(base, f"/api/v1/bots/{BOT_ID}/deployment")
            assert status == 200
            assert deployment["container_id"] == updated_container_id
            assert deployment["version"] == UPDATE_VERSION
            assert deployment["status"] == "running"

            status, containers = request(base, "/api/v1/containers")
            assert status == 200
            states = {item["id"]: item["state"] for item in containers}
            assert states[updated_container_id[:12]] == "running", states
            assert states[container_id[:12]] != "running", states

            with sqlite3.connect(state_db) as connection:
                connection.execute("DROP TRIGGER reject_rollback_history")

            status, rolled_back = request(
                base, f"/api/v1/bots/{BOT_ID}/rollback", "POST"
            )
            assert status == 200, rolled_back
            assert rolled_back["container_id"] == container_id
            assert rolled_back["version"] == INITIAL_VERSION
            assert rolled_back["state"] == "running"

            status, deployment = request(base, f"/api/v1/bots/{BOT_ID}/deployment")
            assert status == 200
            assert deployment["container_id"] == container_id
            assert deployment["version"] == INITIAL_VERSION

            status, history = request(base, f"/api/v1/bots/{BOT_ID}/history")
            assert status == 200
            assert [item["action"] for item in history] == ["rollback", "update", "install"]

            # Restart Rust Core while preserving both Docker containers and SQLite.
            stop_process(process)
            process = subprocess.Popen(
                [BINARY], env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True,
            )
            wait_for_core(base, process)

            status, recovered = request(base, f"/api/v1/bots/{BOT_ID}/deployment")
            assert status == 200
            assert recovered["container_id"] == container_id
            assert recovered["version"] == INITIAL_VERSION

            status, recovered_history = request(base, f"/api/v1/bots/{BOT_ID}/history")
            assert status == 200
            assert [item["action"] for item in recovered_history] == [
                "rollback", "update", "install"
            ]

            status, containers = request(base, "/api/v1/containers")
            assert status == 200
            assert sum(item["id"] == container_id[:12] for item in containers) == 1
            assert sum(item["id"] == updated_container_id[:12] for item in containers) == 1

            print(
                "Rust Core Docker E2E passed: install, healthcheck, managed listing, logs, "
                "stop/start/restart, SQLite-write failure recovery, version update, rollback, "
                "persistence across Core restart and deployment history."
            )
        finally:
            stop_process(process)
            if container_id:
                subprocess.run(
                    ["docker", "rm", "-f", container_id],
                    check=False,
                    capture_output=True,
                )
            if updated_container_id:
                subprocess.run(
                    ["docker", "rm", "-f", updated_container_id],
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
            release_server.shutdown()
            release_server.server_close()
            release_thread.join(timeout=5)


if __name__ == "__main__":
    main()
