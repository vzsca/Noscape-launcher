import pytest

from noscape_core.deployment import (
    BotAlreadyInstalled,
    BotDeploymentService,
    InvalidBotConfiguration,
)
from noscape_core.manifest import BotManifest


def make_manifest(**overrides):
    data = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
        "environment": [
            {"name": "DISCORD_TOKEN", "secret": True},
            {"name": "LOG_LEVEL", "required": False, "default": "INFO"},
        ],
        "volumes": [{"name": "data", "target": "/data"}],
    }
    data.update(overrides)
    return BotManifest.model_validate(data)


class FakeImage:
    id = "sha256:image-id"


class FakeContainer:
    id = "container-id"
    name = "noscape-sample-bot"

    def __init__(self):
        self.started = False
        self.removed = False

    def start(self):
        self.started = True

    def remove(self, force=False):
        self.removed = force


class FakeContainers:
    def __init__(self):
        self.existing = []
        self.created = None
        self.kwargs = None

    def list(self, **_kwargs):
        return self.existing

    def create(self, **kwargs):
        self.kwargs = kwargs
        self.created = FakeContainer()
        return self.created


class FakeVolumes:
    def __init__(self):
        self.created = []

    def create(self, **kwargs):
        self.created.append(kwargs)


class FakeImages:
    def pull(self, image):
        self.pulled = image
        return FakeImage()


class FakeAPI:
    def inspect_image(self, image_id):
        assert image_id == FakeImage.id
        return {"RepoDigests": ["ghcr.io/vzsca/sample-bot@sha256:abc123"]}


class FakeDocker:
    def __init__(self):
        self.containers = FakeContainers()
        self.volumes = FakeVolumes()
        self.images = FakeImages()
        self.api = FakeAPI()


def test_install_pulls_pins_and_starts_declared_bot():
    docker = FakeDocker()
    service = BotDeploymentService(docker)

    result = service.install(make_manifest(), {"DISCORD_TOKEN": "secret-value"})

    assert result["state"] == "running"
    assert result["image_digest"] == "sha256:abc123"
    assert docker.images.pulled == "ghcr.io/vzsca/sample-bot:1.2.3"
    assert docker.containers.kwargs["image"] == FakeImage.id
    assert docker.containers.kwargs["environment"] == {
        "DISCORD_TOKEN": "secret-value",
        "LOG_LEVEL": "INFO",
    }
    assert docker.containers.kwargs["cap_drop"] == ["ALL"]
    assert docker.containers.kwargs["security_opt"] == ["no-new-privileges:true"]
    assert docker.containers.created.started
    assert docker.volumes.created[0]["name"] == "noscape-sample-bot-data"


def test_install_rejects_missing_required_secret_before_docker_calls():
    docker = FakeDocker()

    with pytest.raises(InvalidBotConfiguration, match="DISCORD_TOKEN"):
        BotDeploymentService(docker).install(make_manifest())

    assert docker.containers.created is None


def test_install_rejects_undeclared_environment_variables():
    with pytest.raises(InvalidBotConfiguration, match="UNDECLARED"):
        BotDeploymentService(FakeDocker()).install(
            make_manifest(), {"DISCORD_TOKEN": "secret", "UNDECLARED": "x"}
        )


def test_install_rejects_second_install_for_same_bot():
    docker = FakeDocker()
    docker.containers.existing = [object()]

    with pytest.raises(BotAlreadyInstalled):
        BotDeploymentService(docker).install(
            make_manifest(), {"DISCORD_TOKEN": "secret"}
        )


def test_install_does_not_leave_a_failed_container_running():
    docker = FakeDocker()

    def fail_start():
        raise RuntimeError("start failed")

    class FailedContainer:
        id = "id"
        name = "name"
        removed = False

        def start(self):
            fail_start()

        def remove(self, force=False):
            self.removed = force

    failed = FailedContainer()
    docker.containers.create = lambda **_kwargs: failed

    from noscape_core.docker_runtime import DockerOperationFailed

    with pytest.raises(DockerOperationFailed):
        BotDeploymentService(docker).install(
            make_manifest(), {"DISCORD_TOKEN": "secret"}
        )
    assert failed.removed


class FakeDeploymentService:
    def __init__(self, _client):
        pass

    def install(self, manifest, environment):
        return {
            "bot_id": manifest.bot_id,
            "container_id": "container-id",
            "name": "noscape-sample-bot",
            "version": manifest.version,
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
    )
    from noscape_core import api as api_module

    original = api_module.BotDeploymentService
    api_module.BotDeploymentService = FakeDeploymentService
    try:
        response = TestClient(app).post(
            "/api/v1/bots/sample-bot/install",
            json={"environment": {"DISCORD_TOKEN": "secret"}},
        )
    finally:
        api_module.BotDeploymentService = original

    assert response.status_code == 201
    assert response.json()["image_digest"] == "sha256:abc123"
