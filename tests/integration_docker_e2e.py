"""Real Docker-backed Core API lifecycle test for adapted bot images.

The workflow derives a harmless long-running test command from each bot image.
No Discord credentials or external bot connections are used. Image pulls are
redirected to locally built, version-tagged images while the real Docker Engine
still performs container, volume, network, and lifecycle operations.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import docker
from docker.models.containers import ContainerCollection
from docker.models.images import ImageCollection
from docker.models.volumes import VolumeCollection
from fastapi.testclient import TestClient

from noscape_core.api import create_app
from noscape_core.docker_runtime import (
    BOT_ID_LABEL,
    MANAGED_LABEL,
    DockerOperationFailed,
    DockerRuntime,
)
from noscape_core.registry import ManifestRegistry
from noscape_core.state_store import DeploymentStore


class LocalReleaseClient:
    def __init__(self, next_version: str) -> None:
        self.next_version = next_version

    def list_releases(self, _repository: str, *, include_prereleases: bool = False):
        assert include_prereleases is False
        return [{"version": self.next_version, "tag": f"v{self.next_version}"}]


def _required_environment(manifest: dict) -> dict[str, str]:
    values: dict[str, str] = {}
    for item in manifest.get("environment", []):
        if not item.get("required", True):
            continue
        name = item["name"]
        if item.get("secret"):
            values[name] = "noscape-e2e-placeholder-not-a-real-secret"
        elif name.endswith("_ID"):
            values[name] = "100000000000000000"
        else:
            values[name] = "noscape-e2e"
    return values


def _exec(container, code: str) -> str:
    result = container.exec_run(["python", "-c", code])
    output = result.output.decode("utf-8", errors="replace")
    assert result.exit_code == 0, output
    return output


def test_core_installs_updates_rolls_back_and_preserves_real_docker_volume(tmp_path):
    bot_id = os.environ["NOSCAPE_E2E_BOT_ID"]
    initial_version = os.environ["NOSCAPE_E2E_INITIAL_VERSION"]
    next_version = os.environ["NOSCAPE_E2E_NEXT_VERSION"]
    manifest_path = Path(os.environ["NOSCAPE_E2E_MANIFEST"])

    manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    volume_suffix = uuid4().hex[:12]
    for volume in manifest_payload.get("volumes", []):
        volume["name"] = f"e2e-{volume_suffix}"
    assert manifest_payload["bot_id"] == bot_id
    assert manifest_payload["version"] == initial_version
    assert manifest_payload["image"] == f"ghcr.io/vzsca/{bot_id}:{initial_version}"

    manifest_dir = tmp_path / "manifests"
    manifest_dir.mkdir()
    (manifest_dir / f"{bot_id}.json").write_text(
        json.dumps(manifest_payload), encoding="utf-8"
    )

    client = docker.from_env(timeout=20)
    client.ping()
    original_inspect_image = docker.APIClient.inspect_image
    original_image_pull = ImageCollection.pull
    original_volume_create = VolumeCollection.create
    original_container_create = ContainerCollection.create
    original_container_list = ContainerCollection.list

    def diagnostic_call(label, function):
        def wrapped(*args, **kwargs):
            try:
                return function(*args, **kwargs)
            except docker.errors.DockerException as exc:
                raise RuntimeError(f"{label} failed: {exc}") from exc

        return wrapped

    def pull_local(collection, reference: str, *args, **kwargs):
        # The workflow has already built and tagged this image locally.
        return diagnostic_call("local image lookup", collection.get)(reference)

    def inspect_local_image(api_client, image_id: str):
        details = diagnostic_call(
            "image inspection", original_inspect_image
        )(api_client, image_id)
        digest = hashlib.sha256(image_id.encode("utf-8")).hexdigest()
        details["RepoDigests"] = [f"ghcr.io/vzsca/{bot_id}@sha256:{digest}"]
        return details

    def create_volume(collection, *args, **kwargs):
        return diagnostic_call(
            "volume creation", original_volume_create
        )(collection, *args, **kwargs)

    def list_containers(collection, *args, **kwargs):
        return diagnostic_call(
            "container listing", original_container_list
        )(collection, *args, **kwargs)

    def create_container(collection, *args, **kwargs):
        container = diagnostic_call(
            "container creation", original_container_create
        )(collection, *args, **kwargs)
        original_start = container.start

        def start_with_context():
            try:
                return original_start()
            except docker.errors.DockerException as exc:
                raise DockerOperationFailed(
                    f"container start failed: {exc}"
                ) from exc

        container.start = start_with_context
        container.remove = diagnostic_call("container cleanup", container.remove)
        return container

    ImageCollection.pull = pull_local
    VolumeCollection.create = create_volume
    ContainerCollection.list = list_containers
    ContainerCollection.create = create_container
    docker.APIClient.inspect_image = inspect_local_image

    local_image = client.images.get(
        f"ghcr.io/vzsca/{bot_id}:{initial_version}"
    )
    local_inspection = client.api.inspect_image(local_image.id)
    assert local_inspection["RepoDigests"][0].startswith(
        f"ghcr.io/vzsca/{bot_id}@sha256:"
    )

    volume_name = f"noscape-{bot_id}-e2e-{volume_suffix}"
    app_state = DeploymentStore(tmp_path / "state" / "noscape.db")
    runtime = DockerRuntime(client)
    app = create_app(
        runtime_factory=lambda: runtime,
        registry_factory=lambda: ManifestRegistry(manifest_dir),
        release_client_factory=lambda: LocalReleaseClient(next_version),
        state_store_factory=lambda: app_state,
    )

    try:
        with TestClient(app) as http:
            health = http.get("/api/v1/health")
            assert health.status_code == 200, health.text
            assert health.json()["docker"] == "available"

            catalogue = http.get("/api/v1/bots")
            assert catalogue.status_code == 200
            assert [item["bot_id"] for item in catalogue.json()] == [bot_id]

            installed = http.post(
                f"/api/v1/bots/{bot_id}/install",
                json={"environment": _required_environment(manifest_payload)},
            )
            assert installed.status_code == 201, installed.text
            installed_data = installed.json()
            assert installed_data["version"] == initial_version
            assert installed_data["state"] == "running"
            assert "noscape-e2e-placeholder" not in installed.text

            first = client.containers.get(installed_data["container_id"])
            first.reload()
            assert first.status == "running"
            assert first.attrs["Config"]["User"] in {"10001", "10001:10001"}
            host_config = first.attrs["HostConfig"]
            assert "ALL" in (host_config.get("CapDrop") or [])
            assert any(
                "no-new-privileges" in item
                for item in (host_config.get("SecurityOpt") or [])
            )
            assert host_config.get("PidsLimit") == 256
            assert host_config["RestartPolicy"]["Name"] == "unless-stopped"
            assert any(
                mount.get("Name") == volume_name and mount.get("Destination") == "/data"
                for mount in first.attrs.get("Mounts", [])
            )

            marker_path = "from pathlib import Path; p=Path('/data/noscape-e2e.txt')"
            _exec(first, marker_path + "; p.write_text('persistent-data')")
            assert_marker = (
                marker_path
                + "; assert p.read_text() == 'persistent-data', repr(p.read_text())"
            )

            listed = http.get("/api/v1/containers")
            assert listed.status_code == 200
            assert any(item["name"] == first.name for item in listed.json())

            stopped = http.post(
                f"/api/v1/containers/{first.id}/stop"
            )
            assert stopped.status_code == 200, stopped.text
            assert stopped.json()["state"] == "exited"

            started = http.post(
                f"/api/v1/containers/{first.id}/start"
            )
            assert started.status_code == 200, started.text
            assert started.json()["state"] == "running"
            first.reload()
            _exec(first, assert_marker)

            logs = http.get(f"/api/v1/containers/{first.id}/logs?tail=100")
            assert logs.status_code == 200, logs.text
            assert any("NOSCAPE_E2E_READY" in line for line in logs.json()["lines"])

            updated = http.post(
                f"/api/v1/bots/{bot_id}/update",
                json={"version": next_version},
            )
            assert updated.status_code == 200, updated.text
            updated_data = updated.json()
            assert updated_data["version"] == next_version
            assert updated_data["state"] == "running"
            assert updated_data["container_id"] != first.id

            current = http.get(f"/api/v1/bots/{bot_id}/deployment")
            assert current.status_code == 200
            assert current.json()["version"] == next_version
            assert current.json()["volume_names"] == [volume_name]

            second = client.containers.get(updated_data["container_id"])
            second.reload()
            _exec(second, assert_marker)

            rolled_back = http.post(f"/api/v1/bots/{bot_id}/rollback")
            assert rolled_back.status_code == 200, rolled_back.text
            rollback_data = rolled_back.json()
            assert rollback_data["version"] == initial_version
            assert rollback_data["container_id"] == first.id
            assert rollback_data["state"] == "running"

            deployment = http.get(f"/api/v1/bots/{bot_id}/deployment")
            assert deployment.status_code == 200
            assert deployment.json()["version"] == initial_version
            restored = client.containers.get(first.id)
            restored.reload()
            assert restored.status == "running"
            _exec(restored, assert_marker)

            history = http.get(f"/api/v1/bots/{bot_id}/history")
            assert history.status_code == 200
            assert [entry["action"] for entry in reversed(history.json())] == [
                "install",
                "update",
                "rollback",
            ]
            assert "noscape-e2e-placeholder" not in history.text
            assert "noscape-e2e-placeholder" not in deployment.text
    finally:
        for container in client.containers.list(
            all=True,
            filters={
                "label": [
                    f"{MANAGED_LABEL}=true",
                    f"{BOT_ID_LABEL}={bot_id}",
                ]
            },
        ):
            try:
                container.remove(force=True)
            except docker.errors.DockerException:
                pass
        try:
            client.volumes.get(volume_name).remove(force=True)
        except docker.errors.NotFound:
            pass
        docker.APIClient.inspect_image = original_inspect_image
        ImageCollection.pull = original_image_pull
        VolumeCollection.create = original_volume_create
        ContainerCollection.list = original_container_list
        ContainerCollection.create = original_container_create
        client.close()
