"""Compare shared HTTP contract cases between the Python and Rust Core APIs."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sqlite3
import subprocess
import sys
import tempfile
import time
from threading import Thread
import urllib.error
import urllib.request
from pathlib import Path


BOT_ID = "noscape-contract-e2e"
LOCK_BOT_ID = "noscape-lock-contract-e2e"
RUST_BINARY = os.environ["NOSCAPE_RUST_CORE_BINARY"]



RELEASE_FIXTURE = [
    {
        "tag_name": "v1.2.4",
        "name": "Current stable",
        "body": "Current installed release.",
        "draft": False,
        "prerelease": False,
        "published_at": "2026-01-01T00:00:00Z",
        "html_url": f"https://github.com/vzsca/{BOT_ID}/releases/tag/v1.2.4",
    },
    {
        "tag_name": "v1.3.0",
        "name": "Next stable",
        "body": "Stable release with fixes.",
        "draft": False,
        "prerelease": False,
        "published_at": "2026-02-01T00:00:00Z",
        "html_url": f"https://github.com/vzsca/{BOT_ID}/releases/tag/v1.3.0",
    },
    {
        "tag_name": "v1.4.0-rc.1",
        "name": "Release candidate",
        "body": "Pre-release candidate.",
        "draft": False,
        "prerelease": True,
        "published_at": "2026-03-01T00:00:00Z",
        "html_url": f"https://github.com/vzsca/{BOT_ID}/releases/tag/v1.4.0-rc.1",
    },
    {
        "tag_name": "v9.0.0",
        "name": "Unpublished draft",
        "body": "Must never be exposed.",
        "draft": True,
        "prerelease": False,
        "published_at": None,
        "html_url": f"https://github.com/vzsca/{BOT_ID}/releases/tag/v9.0.0",
    },
]


class ReleaseFixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != f"/repos/vzsca/{BOT_ID}/releases?per_page=100":
            self.send_error(404)
            return
        body = json.dumps(RELEASE_FIXTURE).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        return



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
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            body = raw.decode(errors="replace")
        return error.code, body


def wait_for_api(base: str, process: subprocess.Popen, name: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{name} exited early with code {process.returncode}")
        try:
            status, body = request(base, "/api/v1/health")
            if status == 200 and body.get("docker") == "available":
                return
        except (OSError, TimeoutError, urllib.error.URLError):
            pass
        time.sleep(0.25)
    raise TimeoutError(f"{name} did not become healthy with Docker available")


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def seed_deployment(database: Path) -> None:
    """Seed identical current and historical state for full response comparisons."""
    deployed_at = "2026-01-01T00:00:00+00:00"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            INSERT INTO deployments (
                bot_id, container_id, container_name, version, image, image_digest,
                volume_names_json, status, deployed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                BOT_ID, "contract-current-container", "noscape-contract-current",
                "1.2.4", f"ghcr.io/vzsca/{BOT_ID}:1.2.4", "sha256:current",
                "[]", "running", deployed_at,
            ),
        )
        connection.executemany(
            """
            INSERT INTO deployment_history (
                id, bot_id, action, container_id, container_name, version, image,
                image_digest, volume_names_json, status, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    1, BOT_ID, "install", "contract-previous-container",
                    "noscape-contract-previous", "1.2.3",
                    f"ghcr.io/vzsca/{BOT_ID}:1.2.3", "sha256:previous",
                    "[]", "running", "2025-12-31T23:00:00+00:00",
                ),
                (
                    2, BOT_ID, "update", "contract-current-container",
                    "noscape-contract-current", "1.2.4",
                    f"ghcr.io/vzsca/{BOT_ID}:1.2.4", "sha256:current",
                    "[]", "running", deployed_at,
                ),
            ],
        )


def main() -> None:
    python_port = free_port()
    rust_port = free_port()

    with tempfile.TemporaryDirectory(prefix="noscape-api-contract-") as temp:
        root = Path(temp)
        manifests = root / "manifests"
        manifests.mkdir()
        manifest = {
            "manifest_version": 1,
            "bot_id": BOT_ID,
            "name": "Noscape API Contract E2E",
            "description": "Shared Python/Rust API contract fixture.",
            "version": "0.1.1",
            "image": f"ghcr.io/vzsca/{BOT_ID}:0.1.1",
            "release_repository": f"vzsca/{BOT_ID}",
            "min_core_version": "0.1.0",
            "environment": [],
            "volumes": [],
            "healthcheck": None,
            "installable": False,
            "availability_note": "Contract fixture is not installable.",
        }
        (manifests / f"{BOT_ID}.json").write_text(json.dumps(manifest), encoding="utf-8")
        lock_manifest = manifest | {
            "bot_id": LOCK_BOT_ID,
            "name": "Noscape Lock Contract Fixture",
            "image": f"ghcr.io/vzsca/{LOCK_BOT_ID}:0.1.1",
            "installable": True,
            "availability_note": None,
        }
        (manifests / f"{LOCK_BOT_ID}.json").write_text(
            json.dumps(lock_manifest), encoding="utf-8"
        )
        # Deliberately make filename order differ from bot_id order. Both APIs
        # must preserve the Python registry's filename-based catalogue ordering.
        first_by_filename = manifest | {
            "bot_id": "z-contract-order",
            "image": "ghcr.io/vzsca/z-contract-order:0.1.1",
        }
        last_by_filename = manifest | {
            "bot_id": "a-contract-order",
            "image": "ghcr.io/vzsca/a-contract-order:0.1.1",
        }
        (manifests / "a-first.json").write_text(
            json.dumps(first_by_filename), encoding="utf-8"
        )
        (manifests / "z-last.json").write_text(
            json.dumps(last_by_filename), encoding="utf-8"
        )

        release_server = ThreadingHTTPServer(("127.0.0.1", 0), ReleaseFixtureHandler)
        release_thread = Thread(target=release_server.serve_forever, daemon=True)
        release_thread.start()
        release_api_base = f"http://127.0.0.1:{release_server.server_port}"

        base_env = os.environ.copy()
        base_env.update({
            "NOSCAPE_GITHUB_API_BASE": release_api_base,
            "NOSCAPE_HOST": "127.0.0.1",
            "NOSCAPE_MANIFEST_DIR": str(manifests),
            "NOSCAPE_LOG_LEVEL": "warning",
        })
        python_env = base_env | {
            "NOSCAPE_PORT": str(python_port),
            "NOSCAPE_STATE_DB": str(root / "python.db"),
        }
        rust_env = base_env | {
            "NOSCAPE_PORT": str(rust_port),
            "NOSCAPE_STATE_DB": str(root / "rust.db"),
        }

        python_core = subprocess.Popen(
            [sys.executable, "-m", "noscape_core.main"],
            env=python_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        rust_core = subprocess.Popen(
            [RUST_BINARY],
            env=rust_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            python_base = f"http://127.0.0.1:{python_port}"
            rust_base = f"http://127.0.0.1:{rust_port}"
            wait_for_api(python_base, python_core, "Python Core")
            wait_for_api(rust_base, rust_core, "Rust Core")

            cases = [
                ("health", "GET", "/api/v1/health", None, 200),
                ("catalogue", "GET", "/api/v1/bots", None, 200),
                ("get bot", "GET", f"/api/v1/bots/{BOT_ID}", None, 200),
                ("unknown bot", "GET", "/api/v1/bots/unknown-bot", None, 404),
                (
                    "missing deployment", "GET",
                    f"/api/v1/bots/{BOT_ID}/deployment", None, 404,
                ),
                ("history", "GET", f"/api/v1/bots/{BOT_ID}/history", None, 200),
                (
                    "history lower bound", "GET",
                    f"/api/v1/bots/{BOT_ID}/history?limit=0", None, 422,
                ),
                (
                    "history invalid integer", "GET",
                    f"/api/v1/bots/{BOT_ID}/history?limit=invalid", None, 422,
                ),
                (
                    "history upper bound", "GET",
                    f"/api/v1/bots/{BOT_ID}/history?limit=101", None, 422,
                ),
                (
                    "releases invalid boolean", "GET",
                    f"/api/v1/bots/{BOT_ID}/releases?include_prereleases=not-a-boolean",
                    None, 422,
                ),
                (
                    "empty configuration", "POST",
                    f"/api/v1/bots/{BOT_ID}/configuration", {"environment": {}}, 422,
                ),
                (
                    "unknown install field", "POST",
                    f"/api/v1/bots/{BOT_ID}/install",
                    {"environment": {}, "unexpected": True}, 422,
                ),
                (
                    "not-installable bot", "POST",
                    f"/api/v1/bots/{BOT_ID}/install", {"environment": {}}, 409,
                ),
                (
                    "malformed update version", "POST",
                    f"/api/v1/bots/{BOT_ID}/update", {"version": "v2"}, 422,
                ),
                (
                    "update missing deployment", "POST",
                    f"/api/v1/bots/{BOT_ID}/update", {"version": "1.2.3"}, 404,
                ),
                (
                    "missing rollback deployment", "POST",
                    f"/api/v1/bots/{BOT_ID}/rollback", None, 404,
                ),
                ("container listing", "GET", "/api/v1/containers", None, 200),
                (
                    "missing container start", "POST",
                    "/api/v1/containers/does-not-exist/start", {}, 404,
                ),
                (
                    "missing container stop", "POST",
                    "/api/v1/containers/does-not-exist/stop", {}, 404,
                ),
                (
                    "missing container restart", "POST",
                    "/api/v1/containers/does-not-exist/restart", {}, 404,
                ),
                (
                    "missing container logs", "GET",
                    "/api/v1/containers/does-not-exist/logs", None, 404,
                ),
                (
                    "logs lower bound", "GET",
                    "/api/v1/containers/does-not-exist/logs?tail=0", None, 422,
                ),
                (
                    "logs invalid integer", "GET",
                    "/api/v1/containers/does-not-exist/logs?tail=invalid", None, 422,
                ),
                (
                    "logs upper bound", "GET",
                    "/api/v1/containers/does-not-exist/logs?tail=1001", None, 422,
                ),
            ]

            # Compare full JSON payloads for deterministic successful responses.
            # Health version strings are independently compiled package versions,
            # so compare stable fields and assert both version fields exist.
            payload_cases = {
                "catalogue",
                "get bot",
                "history",
                "container listing",
                "empty configuration",
            }
            error_payload_cases = {
                "unknown bot",
                "missing deployment",
                "not-installable bot",
                "missing rollback deployment",
                "update missing deployment",
                "missing container start",
                "missing container stop",
                "missing container restart",
                "missing container logs",
            }
            mismatches = []
            for name, method, path, payload, expected in cases:
                py_status, py_body = request(python_base, path, method, payload)
                rs_status, rs_body = request(rust_base, path, method, payload)
                if py_status != expected or rs_status != expected:
                    mismatches.append({
                        "case": name,
                        "expected": expected,
                        "python": py_status,
                        "rust": rs_status,
                        "python_body": py_body,
                        "rust_body": rs_body,
                    })
                    continue

                if name == "health":
                    py_stable = {key: value for key, value in py_body.items() if key != "version"}
                    rs_stable = {key: value for key, value in rs_body.items() if key != "version"}
                    versions_present = bool(py_body.get("version")) and bool(rs_body.get("version"))
                    if py_stable != rs_stable or not versions_present:
                        mismatches.append({
                            "case": name,
                            "python_body": py_body,
                            "rust_body": rs_body,
                        })
                elif (
                    name in payload_cases or name in error_payload_cases
                ) and py_body != rs_body:
                    mismatches.append({
                        "case": name,
                        "python_body": py_body,
                        "rust_body": rs_body,
                    })

            if mismatches:
                raise AssertionError(json.dumps(mismatches, indent=2))

            # Hold each implementation's shared per-bot lock from this process.
            # The HTTP handlers must reject the concurrent install identically
            # before reaching manifest validation or Docker operations.
            lock_name = hashlib.sha256(LOCK_BOT_ID.encode("utf-8")).hexdigest() + ".lock"
            lock_handles = []
            try:
                for database in (root / "python.db", root / "rust.db"):
                    lock_dir = Path(f"{database}.locks")
                    lock_dir.mkdir(parents=True, exist_ok=True)
                    handle = (lock_dir / lock_name).open("a+b")
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lock_handles.append(handle)

                py_status, py_body = request(
                    python_base, f"/api/v1/bots/{LOCK_BOT_ID}/install",
                    "POST", {"environment": {}},
                )
                rs_status, rs_body = request(
                    rust_base, f"/api/v1/bots/{LOCK_BOT_ID}/install",
                    "POST", {"environment": {}},
                )
                expected_body = {
                    "detail": f"Bot operation already in progress: {LOCK_BOT_ID}"
                }
                if (
                    py_status != 409 or rs_status != 409
                    or py_body != expected_body or rs_body != expected_body
                ):
                    mismatches.append({
                        "case": "concurrent bot operation lock",
                        "expected_status": 409,
                        "expected_body": expected_body,
                        "python_status": py_status,
                        "python_body": py_body,
                        "rust_status": rs_status,
                        "rust_body": rs_body,
                    })
            finally:
                for handle in reversed(lock_handles):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    handle.close()

            # An unavailable release must keep precedence over an active lock,
            # matching Python Core's preflight validation order.
            unavailable_lock_name = hashlib.sha256(BOT_ID.encode("utf-8")).hexdigest() + ".lock"
            unavailable_lock_handles = []
            try:
                for database in (root / "python.db", root / "rust.db"):
                    lock_dir = Path(f"{database}.locks")
                    lock_dir.mkdir(parents=True, exist_ok=True)
                    handle = (lock_dir / unavailable_lock_name).open("a+b")
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    unavailable_lock_handles.append(handle)

                py_status, py_body = request(
                    python_base, f"/api/v1/bots/{BOT_ID}/install",
                    "POST", {"environment": {}},
                )
                rs_status, rs_body = request(
                    rust_base, f"/api/v1/bots/{BOT_ID}/install",
                    "POST", {"environment": {}},
                )
                expected_body = {"detail": "Contract fixture is not installable."}
                if (
                    py_status != 409 or rs_status != 409
                    or py_body != expected_body or rs_body != expected_body
                ):
                    mismatches.append({
                        "case": "unavailable release validation precedes operation lock",
                        "expected_status": 409,
                        "expected_body": expected_body,
                        "python_status": py_status,
                        "python_body": py_body,
                        "rust_status": rs_status,
                        "rust_body": rs_body,
                    })
            finally:
                for handle in reversed(unavailable_lock_handles):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    handle.close()

            if mismatches:
                raise AssertionError(json.dumps(mismatches, indent=2))

            # Seed matching state after the empty-state 404 case above, then
            # compare complete current-deployment and non-empty history payloads.
            seed_deployment(root / "python.db")
            seed_deployment(root / "rust.db")
            for name, path in (
                ("current deployment", f"/api/v1/bots/{BOT_ID}/deployment"),
                ("non-empty deployment history", f"/api/v1/bots/{BOT_ID}/history"),
            ):
                py_status, py_body = request(python_base, path)
                rs_status, rs_body = request(rust_base, path)
                if py_status != 200 or rs_status != 200 or py_body != rs_body:
                    mismatches.append({
                        "case": name,
                        "python_status": py_status,
                        "rust_status": rs_status,
                        "python_body": py_body,
                        "rust_body": rs_body,
                    })
            if mismatches:
                raise AssertionError(json.dumps(mismatches, indent=2))

            # Exercise successful Releases responses through both real HTTP APIs.
            # The shared loopback fixture keeps the contract deterministic and offline.
            for name, query, expected_versions in (
                (
                    "stable releases",
                    "",
                    ["1.3.0", "1.2.4"],
                ),
                (
                    "stable and prerelease releases",
                    "?include_prereleases=true",
                    ["1.4.0-rc.1", "1.3.0", "1.2.4"],
                ),
            ):
                path = f"/api/v1/bots/{BOT_ID}/releases{query}"
                py_status, py_body = request(python_base, path)
                rs_status, rs_body = request(rust_base, path)
                if (
                    py_status != 200
                    or rs_status != 200
                    or py_body != rs_body
                    or [item.get("version") for item in py_body or []] != expected_versions
                ):
                    mismatches.append({
                        "case": name,
                        "expected_versions": expected_versions,
                        "python_status": py_status,
                        "rust_status": rs_status,
                        "python_body": py_body,
                        "rust_body": rs_body,
                    })
            if mismatches:
                raise AssertionError(json.dumps(mismatches, indent=2))

            # A current deployment without retained history must produce the
            # same rollback conflict payload in both implementations.
            for database in (root / "python.db", root / "rust.db"):
                with sqlite3.connect(database) as connection:
                    connection.execute("DELETE FROM deployment_history WHERE bot_id = ?", (BOT_ID,))
            py_status, py_body = request(
                python_base, f"/api/v1/bots/{BOT_ID}/rollback", "POST", None
            )
            rs_status, rs_body = request(
                rust_base, f"/api/v1/bots/{BOT_ID}/rollback", "POST", None
            )
            if py_status != 409 or rs_status != 409 or py_body != rs_body:
                mismatches.append({
                    "case": "rollback without previous deployment",
                    "python_status": py_status,
                    "rust_status": rs_status,
                    "python_body": py_body,
                    "rust_body": rs_body,
                })
            if mismatches:
                raise AssertionError(json.dumps(mismatches, indent=2))

            print(
                f"Python/Rust API contract E2E passed: {len(cases)} shared routes, "
                "validation/error payloads, current deployment and non-empty history."
            )
        finally:
            stop_process(python_core)
            stop_process(rust_core)
            release_server.shutdown()
            release_server.server_close()
            release_thread.join(timeout=5)
            for process in (python_core, rust_core):
                if process.stdout:
                    output = process.stdout.read()
                    if process.returncode not in (0, -15):
                        print(output)


if __name__ == "__main__":
    main()
