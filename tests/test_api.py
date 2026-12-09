import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from noscape_core.api import create_app
from noscape_core.deployment import _bot_operation
from noscape_core.registry import ManifestRegistry


class FakeRuntime:
    def ping(self):
        return True

    def list_managed(self):
        return [
            {
                "id": "abc123",
                "name": "sample-bot",
                "image": "ghcr.io/example/sample:1.0.0",
                "status": "running",
                "state": "running",
                "created": None,
            }
        ]

    def get_managed(self, container_id):
        return SimpleNamespace(labels={"io.noscape.bot-id": "sample-bot"})

    def start(self, container_id):
        return {"id": container_id, "name": "sample-bot", "state": "running", "action": "start"}

    def stop(self, container_id):
        return {"id": container_id, "name": "sample-bot", "state": "exited", "action": "stop"}

    def restart(self, container_id):
        return {"id": container_id, "name": "sample-bot", "state": "running", "action": "restart"}

    def logs(self, container_id, tail=200):
        return {"id": container_id, "name": "sample-bot", "lines": ["hello"]}


def test_health_reports_core_and_docker():
    client = TestClient(create_app(lambda: FakeRuntime()))

    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["docker"] == "available"


def test_list_containers_returns_managed_containers():
    client = TestClient(create_app(lambda: FakeRuntime()))

    response = client.get("/api/v1/containers")

    assert response.status_code == 200
    assert response.json()[0]["name"] == "sample-bot"


def test_container_action_route():
    client = TestClient(create_app(
        lambda: FakeRuntime(),
        state_store_factory=lambda: SimpleNamespace(database_path=":memory:"),
    ))

    response = client.post("/api/v1/containers/abc123/stop")

    assert response.status_code == 200
    assert response.json()["action"] == "stop"


def test_manual_container_action_conflicts_with_active_bot_operation(tmp_path):
    store = SimpleNamespace(database_path=":memory:")
    app = create_app(
        lambda: FakeRuntime(),
        state_store_factory=lambda: store,
    )
    with _bot_operation("sample-bot", store):
        response = TestClient(app).post("/api/v1/containers/abc123/stop")

    assert response.status_code == 409


def test_logs_tail_is_bounded():
    client = TestClient(create_app(lambda: FakeRuntime()))

    assert client.get("/api/v1/containers/abc123/logs?tail=1001").status_code == 422

def test_list_bots_returns_validated_manifests(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    client = TestClient(create_app(lambda: FakeRuntime(), lambda: ManifestRegistry(tmp_path)))

    response = client.get("/api/v1/bots")

    assert response.status_code == 200
    assert response.json()[0]["bot_id"] == "sample-bot"


def test_get_unknown_bot_returns_404(tmp_path):
    client = TestClient(create_app(lambda: FakeRuntime(), lambda: ManifestRegistry(tmp_path)))

    response = client.get("/api/v1/bots/missing-bot")

    assert response.status_code == 404


class FakeDeploymentService:
    def __init__(self, _runtime):
        pass

    def install(self, manifest, environment):
        assert environment == {"DISCORD_TOKEN": "secret"}
        return self._result(manifest.bot_id, manifest.version)

    def update(self, manifest, environment):
        assert environment == {}
        return self._result(manifest.bot_id, manifest.version)

    def update_configuration(self, manifest, environment):
        return self.update(manifest, environment)

    def rollback(self, bot_id):
        return self._result(bot_id, "1.2.3")

    @staticmethod
    def _result(bot_id, version):
        return {
            "bot_id": bot_id,
            "container_id": "container-id",
            "name": "noscape-sample-bot",
            "version": version,
            "image_digest": "sha256:abc123",
            "state": "running",
        }


def test_install_bot_endpoint(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
        "environment": [{"name": "DISCORD_TOKEN", "secret": True}],
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    app = create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        lambda runtime: FakeDeploymentService(runtime),
    )

    response = TestClient(app).post(
        "/api/v1/bots/sample-bot/install",
        json={"environment": {"DISCORD_TOKEN": "secret"}},
    )

    assert response.status_code == 201
    assert response.json()["image_digest"] == "sha256:abc123"


class FakeConfigurationDeploymentService(FakeDeploymentService):
    def update(self, manifest, environment):
        assert environment == {"OWNER_ID": "new-owner", "DISCORD_TOKEN": "replacement-secret"}
        return self._result(manifest.bot_id, manifest.version)


def test_update_bot_configuration_recreates_deployment_without_returning_secrets(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
        "environment": [
            {"name": "DISCORD_TOKEN", "required": True, "secret": True},
            {"name": "OWNER_ID", "required": True},
        ],
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    from noscape_core.state_store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments.db")
    store.record_deployment(
        bot_id="sample-bot",
        container_id="installed-container",
        container_name="noscape-sample-bot",
        version="1.2.3",
        image="ghcr.io/vzsca/sample-bot:1.2.3",
        image_digest="sha256:abc123",
        volume_names=[],
    )
    app = create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        lambda runtime: FakeConfigurationDeploymentService(runtime),
        state_store_factory=lambda: store,
    )

    response = TestClient(app).post(
        "/api/v1/bots/sample-bot/configuration",
        json={"environment": {"OWNER_ID": "new-owner", "DISCORD_TOKEN": "replacement-secret"}},
    )

    assert response.status_code == 200
    assert response.json()["version"] == "1.2.3"
    assert "replacement-secret" not in response.text




def test_configuration_update_keeps_installed_release_when_catalogue_is_older(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.0.0",
        "image": "ghcr.io/vzsca/sample-bot:1.0.0",
        "environment": [{"name": "OWNER_ID", "required": True}],
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    from noscape_core.state_store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments.db")
    store.record_deployment(
        bot_id="sample-bot",
        container_id="installed-container",
        container_name="noscape-sample-bot",
        version="2.0.0",
        image="ghcr.io/vzsca/sample-bot:2.0.0",
        image_digest="sha256:installed",
        volume_names=[],
    )

    class CapturingDeploymentService(FakeDeploymentService):
        def update_configuration(self, target_manifest, environment):
            current = store.get_current(target_manifest.bot_id)
            assert current is not None
            installed_manifest = target_manifest.model_copy(
                update={"version": current["version"], "image": current["image"]}
            )
            assert installed_manifest.version == "2.0.0"
            assert installed_manifest.image == "ghcr.io/vzsca/sample-bot:2.0.0"
            assert environment == {"OWNER_ID": "new-owner"}
            return self._result(installed_manifest.bot_id, installed_manifest.version)

    app = create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        lambda runtime: CapturingDeploymentService(runtime),
        state_store_factory=lambda: store,
    )
    response = TestClient(app).post(
        "/api/v1/bots/sample-bot/configuration",
        json={"environment": {"OWNER_ID": "new-owner"}},
    )

    assert response.status_code == 200
    assert response.json()["version"] == "2.0.0"


def test_configuration_update_returns_404_without_current_deployment(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.0.0",
        "image": "ghcr.io/vzsca/sample-bot:1.0.0",
        "environment": [{"name": "OWNER_ID", "required": True}],
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    from noscape_core.state_store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments.db")
    app = create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        lambda runtime: FakeDeploymentService(runtime),
        state_store_factory=lambda: store,
    )
    response = TestClient(app).post(
        "/api/v1/bots/sample-bot/configuration",
        json={"environment": {"OWNER_ID": "new-owner"}},
    )

    assert response.status_code == 404


def test_update_bot_configuration_rejects_empty_changes(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    client = TestClient(create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        lambda runtime: FakeDeploymentService(runtime),
    ))

    response = client.post("/api/v1/bots/sample-bot/configuration", json={"environment": {}})

    assert response.status_code == 422


class FakeReleaseClient:
    def list_releases(self, repository, *, include_prereleases=False):
        assert repository == "vzsca/sample-bot"
        assert include_prereleases is False
        return [{
            "tag": "v1.3.0",
            "version": "1.3.0",
            "name": "Version 1.3.0",
            "body": "Bug fixes and stability improvements.",
            "prerelease": False,
            "published_at": "2026-12-01T10:00:00Z",
            "html_url": "https://github.com/vzsca/sample-bot/releases/tag/v1.3.0",
        }]


def test_list_bot_releases_maps_github_tag_to_ghcr_image(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
        "release_repository": "vzsca/sample-bot",
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    from noscape_core.state_store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments.db")
    store.record_deployment(
        bot_id="sample-bot",
        container_id="container-13",
        container_name="noscape-sample-bot-1.3.0",
        version="1.3.0",
        image="ghcr.io/vzsca/sample-bot:1.3.0",
        image_digest="sha256:abc123",
        volume_names=[],
    )
    app = create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        release_client_factory=FakeReleaseClient,
        state_store_factory=lambda: store,
    )

    response = TestClient(app).get("/api/v1/bots/sample-bot/releases")

    assert response.status_code == 200
    assert response.json()[0]["tag"] == "v1.3.0"
    assert response.json()[0]["image"] == "ghcr.io/vzsca/sample-bot:1.3.0"
    assert response.json()[0]["current"] is True
    assert response.json()[0]["body"] == "Bug fixes and stability improvements."


def test_list_bot_releases_requires_repository_configuration(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    client = TestClient(create_app(lambda: FakeRuntime(), lambda: ManifestRegistry(tmp_path)))

    response = client.get("/api/v1/bots/sample-bot/releases")

    assert response.status_code == 409



def test_update_endpoint_only_accepts_published_release(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
        "release_repository": "vzsca/sample-bot",
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    from noscape_core.state_store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments.db")
    store.record_deployment(
        bot_id="sample-bot",
        container_id="container-12",
        container_name="noscape-sample-bot-1.2.3",
        version="1.2.3",
        image="ghcr.io/vzsca/sample-bot:1.2.3",
        image_digest="sha256:abc123",
        volume_names=[],
    )
    app = create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        lambda runtime: FakeDeploymentService(runtime),
        release_client_factory=FakeReleaseClient,
        state_store_factory=lambda: store,
    )
    client = TestClient(app)

    success = client.post("/api/v1/bots/sample-bot/update", json={"version": "1.3.0"})
    unknown = client.post("/api/v1/bots/sample-bot/update", json={"version": "9.9.9"})

    assert success.status_code == 200
    assert success.json()["version"] == "1.3.0"
    assert unknown.status_code == 404


def test_rollback_endpoint_calls_deployment_service(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    app = create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        lambda runtime: FakeDeploymentService(runtime),
    )

    response = TestClient(app).post("/api/v1/bots/sample-bot/rollback")

    assert response.status_code == 200
    assert response.json()["version"] == "1.2.3"


def test_deployment_and_history_endpoints_expose_metadata_only(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    from noscape_core.state_store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments.db")
    store.record_deployment(
        bot_id="sample-bot",
        container_id="container-1",
        container_name="noscape-sample-bot",
        version="1.2.3",
        image="ghcr.io/vzsca/sample-bot:1.2.3",
        image_digest="sha256:abc123",
        volume_names=["noscape-sample-bot-data"],
    )
    app = create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        state_store_factory=lambda: store,
    )
    client = TestClient(app)
    deployment = client.get("/api/v1/bots/sample-bot/deployment")
    history = client.get("/api/v1/bots/sample-bot/history")
    assert deployment.status_code == 200
    assert deployment.json()["version"] == "1.2.3"
    assert history.status_code == 200
    assert history.json()[0]["action"] == "install"
    assert "secret" not in deployment.text.lower()
    assert "secret" not in history.text.lower()


def test_deployment_endpoint_returns_404_when_bot_is_not_installed(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    from noscape_core.state_store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments.db")
    client = TestClient(create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        state_store_factory=lambda: store,
    ))
    assert client.get("/api/v1/bots/sample-bot/deployment").status_code == 404


def test_install_endpoint_rejects_bot_with_pending_release(tmp_path):
    manifest = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
        "installable": False,
        "availability_note": "Image release pending",
        "environment": [{"name": "DISCORD_TOKEN", "secret": True}],
    }
    (tmp_path / "sample-bot.json").write_text(json.dumps(manifest), encoding="utf-8")
    app = create_app(
        lambda: FakeRuntime(),
        lambda: ManifestRegistry(tmp_path),
        lambda runtime: FakeDeploymentService(runtime),
    )

    response = TestClient(app).post(
        "/api/v1/bots/sample-bot/install",
        json={"environment": {"DISCORD_TOKEN": "secret"}},
    )

    assert response.status_code == 409
    assert "Image release pending" in response.json()["detail"]
