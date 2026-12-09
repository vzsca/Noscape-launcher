from types import SimpleNamespace

import pytest

from noscape_core.deployment import (
    BotAlreadyInstalled,
    BotDeploymentService,
    InvalidBotConfiguration,
    BotOperationInProgress,
    DockerOperationFailed,
    _bot_operation,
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
        self.volume_users = []
        self.created = None
        self.kwargs = None

    def list(self, **kwargs):
        filters = kwargs.get("filters") or {}
        if "volume" in filters:
            return self.volume_users
        return self.existing

    def create(self, **kwargs):
        self.kwargs = kwargs
        self.created = FakeContainer()
        return self.created


class FakeVolume:
    def __init__(self, labels):
        self.attrs = {"Labels": dict(labels)}
        self.removed = False

    def remove(self, force=False):
        self.removed = True


class FakeVolumes:
    def __init__(self):
        self.created = []
        self.items = {}

    def create(self, **kwargs):
        self.created.append(kwargs)
        volume = FakeVolume(kwargs["labels"])
        self.items[kwargs["name"]] = volume
        return volume

    def get(self, name):
        return self.items[name]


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
    assert docker.volumes.items["noscape-sample-bot-data"].removed


def test_install_preserves_preexisting_owned_volume_when_container_creation_fails():
    docker = FakeDocker()
    existing_volume = FakeVolume({
        "io.noscape.managed": "true",
        "io.noscape.bot-id": "sample-bot",
    })
    docker.volumes.create = lambda **_kwargs: existing_volume

    def fail_create(**_kwargs):
        raise RuntimeError("container creation failed")

    docker.containers.create = fail_create

    from noscape_core.docker_runtime import DockerOperationFailed

    with pytest.raises(DockerOperationFailed):
        BotDeploymentService(docker).install(
            make_manifest(), {"DISCORD_TOKEN": "secret"}
        )

    assert not existing_volume.removed


def test_install_keeps_new_volume_if_another_container_uses_it():
    docker = FakeDocker()
    docker.containers.volume_users = [object()]

    def fail_start():
        raise RuntimeError("start failed")

    class FailedContainer:
        id = "id"
        name = "name"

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

    assert not docker.volumes.items["noscape-sample-bot-data"].removed


def test_install_rejects_preexisting_volume_not_owned_by_noscape():
    docker = FakeDocker()

    def create_unowned_volume(**kwargs):
        return type("FakeVolume", (), {"attrs": {"Labels": {}}})()

    docker.volumes.create = create_unowned_volume

    from noscape_core.docker_runtime import DockerOperationFailed

    with pytest.raises(DockerOperationFailed, match="not owned"):
        BotDeploymentService(docker).install(
            make_manifest(), {"DISCORD_TOKEN": "secret"}
        )

    assert docker.containers.created is None


def test_install_requires_a_repository_digest():
    docker = FakeDocker()
    docker.api.inspect_image = lambda _image_id: {"RepoDigests": []}

    from noscape_core.docker_runtime import DockerOperationFailed

    with pytest.raises(DockerOperationFailed, match="digest"):
        BotDeploymentService(docker).install(
            make_manifest(), {"DISCORD_TOKEN": "secret"}
        )

    assert docker.containers.created is None


def test_install_records_non_secret_deployment_metadata(tmp_path):
    from noscape_core.state_store import DeploymentStore

    docker = FakeDocker()
    store = DeploymentStore(tmp_path / "state.db")
    result = BotDeploymentService(docker, store).install(
        make_manifest(), {"DISCORD_TOKEN": "secret-value"}
    )

    current = store.get_current("sample-bot")
    assert current["container_id"] == result["container_id"]
    assert current["version"] == "1.2.3"
    assert current["image_digest"] == "sha256:abc123"
    assert current["volume_names"] == ["noscape-sample-bot-data"]
    assert "secret-value" not in str(current)


class StatefulContainer:
    def __init__(self, container_id, name, status, labels, environment, mounts, fail_start=False):
        self.id = container_id
        self.name = name
        self.image = type("Image", (), {"id": "sha256:existing-image-id"})()
        self.status = status
        self.labels = labels
        self.fail_start = fail_start
        self.removed = False
        self.attrs = {
            "Config": {"Labels": labels, "Env": environment},
            "Mounts": mounts,
            "State": {"Status": status},
        }

    def reload(self):
        self.attrs["State"]["Status"] = self.status

    def stop(self, timeout=10):
        self.status = "exited"
        self.reload()

    def start(self):
        if self.fail_start:
            raise RuntimeError("simulated start failure")
        self.status = "running"
        self.reload()

    def remove(self, force=False):
        self.removed = force


class StatefulContainers:
    def __init__(self, current):
        self.items = {current.id: current}
        self.created = None
        self.kwargs = None
        self.fail_candidate_start = False

    def get(self, container_id):
        return self.items[container_id]

    def create(self, **kwargs):
        self.kwargs = kwargs
        mounts = [
            {
                "Type": "volume",
                "Name": name,
                "Destination": options["bind"],
                "RW": options["mode"] != "ro",
            }
            for name, options in kwargs["volumes"].items()
        ]
        candidate = StatefulContainer(
            "candidate-id",
            kwargs["name"],
            "created",
            kwargs["labels"],
            [f"{key}={value}" for key, value in kwargs["environment"].items()],
            mounts,
            fail_start=self.fail_candidate_start,
        )
        self.items[candidate.id] = candidate
        self.created = candidate
        return candidate


class StatefulVolumes:
    def get(self, name):
        return type(
            "Volume",
            (),
            {
                "attrs": {
                    "Labels": {
                        "io.noscape.managed": "true",
                        "io.noscape.bot-id": "sample-bot",
                    }
                }
            },
        )()


class StatefulDocker:
    def __init__(self, current):
        self.containers = StatefulContainers(current)
        self.volumes = StatefulVolumes()
        self.images = FakeImages()
        self.api = FakeAPI()


def make_stateful_current():
    from noscape_core.deployment import IMAGE_DIGEST_LABEL

    labels = {
        "io.noscape.managed": "true",
        "io.noscape.bot-id": "sample-bot",
        "io.noscape.bot-version": "1.2.3",
        IMAGE_DIGEST_LABEL: "sha256:old",
    }
    mounts = [{
        "Type": "volume",
        "Name": "noscape-sample-bot-data",
        "Destination": "/data",
        "RW": True,
    }]
    return StatefulContainer(
        "old-container-id",
        "noscape-sample-bot",
        "running",
        labels,
        ["DISCORD_TOKEN=existing-secret", "LOG_LEVEL=INFO"],
        mounts,
    )


def seed_state_store(tmp_path):
    from noscape_core.state_store import DeploymentStore

    store = DeploymentStore(tmp_path / "deployments.db")
    store.record_deployment(
        bot_id="sample-bot",
        container_id="old-container-id",
        container_name="noscape-sample-bot",
        version="1.2.3",
        image="ghcr.io/vzsca/sample-bot:1.2.3",
        image_digest="sha256:old",
        volume_names=["noscape-sample-bot-data"],
    )
    return store


def test_update_retains_old_container_and_rollback_restores_it(tmp_path):
    from noscape_core.deployment import BotDeploymentService

    old = make_stateful_current()
    docker = StatefulDocker(old)
    store = seed_state_store(tmp_path)
    service = BotDeploymentService(docker, store)
    target = make_manifest(
        version="1.3.0",
        image="ghcr.io/vzsca/sample-bot:1.3.0",
    )

    updated = service.update(target)

    assert updated["version"] == "1.3.0"
    assert docker.containers.created.status == "running"
    assert old.status == "exited"
    assert docker.containers.created.attrs["Config"]["Env"][0] == "DISCORD_TOKEN=existing-secret"
    assert store.get_current("sample-bot")["version"] == "1.3.0"

    rolled_back = service.rollback("sample-bot")

    assert rolled_back["version"] == "1.2.3"
    assert old.status == "running"
    assert docker.containers.created.status == "exited"
    assert store.get_current("sample-bot")["container_id"] == "old-container-id"


def test_configuration_update_reuses_installed_image_and_preserves_unchanged_values(tmp_path):
    old = make_stateful_current()
    docker = StatefulDocker(old)
    store = seed_state_store(tmp_path)

    # The catalogue may lag behind the installed release. Configuration
    # updates must target the persisted image/version, not the catalogue.
    stale_manifest = make_manifest(
        version="1.0.0",
        image="ghcr.io/vzsca/sample-bot:1.0.0",
    )
    updated = BotDeploymentService(docker, store).update_configuration(
        stale_manifest, {"LOG_LEVEL": "DEBUG"}
    )

    assert updated["version"] == "1.2.3"
    assert docker.containers.kwargs["image"] == "sha256:existing-image-id"
    assert not hasattr(docker.images, "pulled")
    assert docker.containers.created.attrs["Config"]["Env"] == [
        "DISCORD_TOKEN=existing-secret",
        "LOG_LEVEL=DEBUG",
    ]
    assert old.status == "exited"
    assert docker.containers.created.status == "running"
    assert store.get_current("sample-bot")["image_digest"] == "sha256:old"


def test_update_restores_old_container_if_new_container_fails_to_start(tmp_path):
    from noscape_core.deployment import BotDeploymentService
    from noscape_core.docker_runtime import DockerOperationFailed

    old = make_stateful_current()
    docker = StatefulDocker(old)
    docker.containers.fail_candidate_start = True
    store = seed_state_store(tmp_path)
    target = make_manifest(version="1.3.0", image="ghcr.io/vzsca/sample-bot:1.3.0")

    with pytest.raises(DockerOperationFailed, match="previous version restored"):
        BotDeploymentService(docker, store).update(target)

    assert old.status == "running"
    assert docker.containers.created.removed
    assert store.get_current("sample-bot")["version"] == "1.2.3"


def test_update_stops_candidate_when_removal_fails_and_restores_previous(tmp_path):
    from noscape_core.deployment import BotDeploymentService
    from noscape_core.docker_runtime import DockerOperationFailed

    old = make_stateful_current()
    docker = StatefulDocker(old)
    docker.containers.fail_candidate_start = True
    store = seed_state_store(tmp_path)
    target = make_manifest(version="1.3.0", image="ghcr.io/vzsca/sample-bot:1.3.0")

    original_create = docker.containers.create

    def create_candidate(**kwargs):
        candidate = original_create(**kwargs)

        def fail_remove(force=False):
            raise RuntimeError("simulated Docker remove failure")

        candidate.remove = fail_remove
        return candidate

    docker.containers.create = create_candidate

    with pytest.raises(DockerOperationFailed, match="recovery is incomplete"):
        BotDeploymentService(docker, store).update(target)

    # Candidate removal failed, but the fallback stop was verified before
    # bringing the previous deployment back online.
    assert docker.containers.created.status == "exited"
    assert old.status == "running"
    assert store.get_current("sample-bot")["version"] == "1.2.3"


def test_update_refuses_changed_volume_layout_before_stopping_bot(tmp_path):
    from noscape_core.deployment import BotDeploymentService
    from noscape_core.docker_runtime import DockerOperationFailed

    old = make_stateful_current()
    docker = StatefulDocker(old)
    store = seed_state_store(tmp_path)
    target = make_manifest(
        version="1.3.0",
        image="ghcr.io/vzsca/sample-bot:1.3.0",
        volumes=[{"name": "data", "target": "/new-data"}],
    )

    with pytest.raises(DockerOperationFailed, match="volume"):
        BotDeploymentService(docker, store).update(target)

    assert old.status == "running"
    assert docker.containers.created is None


def test_same_bot_mutations_are_rejected_while_operation_is_active():
    import threading
    from noscape_core.deployment import BotOperationInProgress

    service = BotDeploymentService(FakeDocker())
    entered = threading.Event()
    release = threading.Event()
    result = []

    def blocked_install(_manifest, _environment=None):
        entered.set()
        release.wait(timeout=2)
        return {"state": "running"}

    service._install_locked = blocked_install
    worker = threading.Thread(
        target=lambda: result.append(service.install(make_manifest(), {"DISCORD_TOKEN": "x"}))
    )
    worker.start()
    assert entered.wait(timeout=2)
    with pytest.raises(BotOperationInProgress):
        service.install(make_manifest(), {"DISCORD_TOKEN": "x"})
    release.set()
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert result == [{"state": "running"}]


def test_healthcheck_wait_accepts_healthy_container():
    class HealthyContainer:
        attrs = {"State": {"Status": "running", "Health": {"Status": "healthy"}}}

        def reload(self):
            return None

    manifest = make_manifest(
        healthcheck={"startup_timeout_seconds": 5, "poll_interval_seconds": 0.1}
    )
    BotDeploymentService._wait_for_healthcheck(HealthyContainer(), manifest)


@pytest.mark.parametrize(
    ("health", "message"),
    [
        ({"Status": "unhealthy"}, "failed its Docker HEALTHCHECK"),
        (None, "image has none"),
        ({"Status": "starting"}, "did not become healthy"),
    ],
)
def test_healthcheck_wait_rejects_unhealthy_missing_or_timed_out_container(
    health, message, monkeypatch
):
    import noscape_core.deployment as deployment_module
    from noscape_core.docker_runtime import DockerOperationFailed

    class HealthContainer:
        attrs = {"State": {"Status": "running"}}

        def reload(self):
            self.attrs["State"]["Health"] = health

    manifest = make_manifest(
        healthcheck={"startup_timeout_seconds": 1, "poll_interval_seconds": 0.1}
    )
    if health == {"Status": "starting"}:
        ticks = iter([0.0, 0.0, 2.0])
        monkeypatch.setattr(deployment_module.time, "monotonic", lambda: next(ticks))
        monkeypatch.setattr(deployment_module.time, "sleep", lambda _seconds: None)

    with pytest.raises(DockerOperationFailed, match=message):
        BotDeploymentService._wait_for_healthcheck(HealthContainer(), manifest)


@pytest.mark.parametrize(
    ("label", "value"),
    [
        ("io.noscape.bot-version", "9.9.9"),
        ("io.noscape.image-digest", "sha256:tampered"),
    ],
)
def test_update_rejects_container_metadata_mismatch_with_persisted_state(
    tmp_path, label, value
):
    from noscape_core.deployment import BotDeploymentService
    from noscape_core.docker_runtime import DockerOperationFailed

    old = make_stateful_current()
    old.labels[label] = value
    old.attrs["Config"]["Labels"][label] = value
    docker = StatefulDocker(old)
    store = seed_state_store(tmp_path)
    target = make_manifest(version="1.3.0", image="ghcr.io/vzsca/sample-bot:1.3.0")

    with pytest.raises(DockerOperationFailed, match="does not match"):
        BotDeploymentService(docker, store).update(target)

    assert old.status == "running"
    assert docker.containers.created is None


def test_rollback_rejects_previous_container_metadata_mismatch(tmp_path):
    from noscape_core.deployment import BotDeploymentService
    from noscape_core.docker_runtime import DockerOperationFailed

    old = make_stateful_current()
    docker = StatefulDocker(old)
    store = seed_state_store(tmp_path)
    target = make_manifest(version="1.3.0", image="ghcr.io/vzsca/sample-bot:1.3.0")
    service = BotDeploymentService(docker, store)
    service.update(target)

    previous = docker.containers.items["old-container-id"]
    previous.labels["io.noscape.image-digest"] = "sha256:tampered"
    previous.attrs["Config"]["Labels"]["io.noscape.image-digest"] = "sha256:tampered"

    with pytest.raises(DockerOperationFailed, match="does not match"):
        service.rollback("sample-bot")

def test_rollback_does_not_stop_a_previous_container_that_was_already_running(tmp_path):
    from noscape_core.deployment import BotDeploymentService
    from noscape_core.docker_runtime import DockerOperationFailed

    old = make_stateful_current()
    docker = StatefulDocker(old)
    store = seed_state_store(tmp_path)
    service = BotDeploymentService(docker, store)
    service.update(make_manifest(
        version="1.3.0",
        image="ghcr.io/vzsca/sample-bot:1.3.0",
    ))
    candidate = docker.containers.created

    # Simulate an unexpected external start before rollback begins.
    old.status = "running"
    old.reload()

    with pytest.raises(DockerOperationFailed, match="unexpectedly running"):
        service.rollback("sample-bot")

    assert old.status == "running"
    assert candidate.status == "running"
    assert store.get_current("sample-bot")["container_id"] == candidate.id


def test_rollback_database_failure_restores_and_verifies_current_container(tmp_path):
    from noscape_core.deployment import BotDeploymentService
    from noscape_core.docker_runtime import DockerOperationFailed

    old = make_stateful_current()
    docker = StatefulDocker(old)
    store = seed_state_store(tmp_path)
    service = BotDeploymentService(docker, store)
    service.update(make_manifest(
        version="1.3.0",
        image="ghcr.io/vzsca/sample-bot:1.3.0",
    ))
    candidate = docker.containers.created
    record_deployment = store.record_deployment

    def fail_rollback_record(**kwargs):
        if kwargs.get("action") == "rollback":
            raise RuntimeError("simulated SQLite history failure")
        return record_deployment(**kwargs)

    store.record_deployment = fail_rollback_record

    with pytest.raises(DockerOperationFailed, match="current version restored"):
        service.rollback("sample-bot")

    assert old.status == "exited"
    assert candidate.status == "running"
    assert store.get_current("sample-bot")["container_id"] == candidate.id


def test_rollback_reports_incomplete_recovery_when_current_cannot_restart(tmp_path):
    from noscape_core.deployment import BotDeploymentService
    from noscape_core.docker_runtime import DockerOperationFailed

    old = make_stateful_current()
    docker = StatefulDocker(old)
    store = seed_state_store(tmp_path)
    service = BotDeploymentService(docker, store)
    service.update(make_manifest(
        version="1.3.0",
        image="ghcr.io/vzsca/sample-bot:1.3.0",
    ))
    candidate = docker.containers.created
    candidate.fail_start = True
    record_deployment = store.record_deployment

    def fail_rollback_record(**kwargs):
        if kwargs.get("action") == "rollback":
            raise RuntimeError("simulated SQLite history failure")
        return record_deployment(**kwargs)

    store.record_deployment = fail_rollback_record

    with pytest.raises(DockerOperationFailed, match="recovery is incomplete"):
        service.rollback("sample-bot")

    assert old.status == "exited"
    assert candidate.status == "exited"
    assert store.get_current("sample-bot")["container_id"] == candidate.id


def test_bot_operation_lock_is_shared_between_service_instances(tmp_path):
    store = SimpleNamespace(database_path=str(tmp_path / "deployments.sqlite"))

    with _bot_operation("sample-bot", store):
        with pytest.raises(BotOperationInProgress):
            with _bot_operation("sample-bot", store):
                pass

        # A separate bot has an independent lock file.
        with _bot_operation("another-bot", store):
            pass

    # The lock is released even when the guarded operation exits.
    with _bot_operation("sample-bot", store):
        pass



class FakeReconcileContainer:
    def __init__(self, container_id, version, digest, state):
        self.id = container_id
        self.name = f"noscape-sample-bot-{container_id}"
        self.labels = {
            "io.noscape.managed": "true",
            "io.noscape.bot-id": "sample-bot",
            "io.noscape.bot-version": version,
            "io.noscape.image-digest": digest,
        }
        self.attrs = {"Config": {"Labels": self.labels}, "State": {"Status": state}}

    def reload(self):
        return None

    def start(self):
        self.attrs["State"]["Status"] = "running"

    def stop(self, timeout=10):
        self.attrs["State"]["Status"] = "exited"


class FakeReconcileContainers:
    def __init__(self, containers):
        self.items = {container.id: container for container in containers}

    def list(self, **kwargs):
        return list(self.items.values())

    def get(self, container_id):
        return self.items[container_id]


def test_startup_reconciliation_stops_uncommitted_candidate_and_restores_committed():
    committed = FakeReconcileContainer("committed", "1.0.0", "sha256:committed", "exited")
    candidate = FakeReconcileContainer("candidate", "2.0.0", "sha256:candidate", "running")
    store = SimpleNamespace(
        database_path=":memory:",
        list_current=lambda: [{
            "bot_id": "sample-bot",
            "container_id": "committed",
            "container_name": committed.name,
            "version": "1.0.0",
            "image": "ghcr.io/vzsca/sample-bot:1.0.0",
            "image_digest": "sha256:committed",
            "volume_names": [],
        }],
    )
    docker = SimpleNamespace(containers=FakeReconcileContainers([committed, candidate]))

    result = BotDeploymentService(docker, store).reconcile_startup()

    assert result == {
        "bots": 1,
        "stopped_uncommitted": 1,
        "restarted_committed": 1,
        "stopped_unrecorded": 0,
    }
    assert candidate.attrs["State"]["Status"] == "exited"
    assert committed.attrs["State"]["Status"] == "running"


def test_startup_reconciliation_fails_closed_when_committed_container_is_missing():
    store = SimpleNamespace(
        database_path=":memory:",
        list_current=lambda: [{
            "bot_id": "sample-bot",
            "container_id": "missing",
            "container_name": "noscape-sample-bot",
            "version": "1.0.0",
            "image": "ghcr.io/vzsca/sample-bot:1.0.0",
            "image_digest": "sha256:committed",
            "volume_names": [],
        }],
    )
    docker = SimpleNamespace(containers=FakeReconcileContainers([]))

    with pytest.raises(DockerOperationFailed, match="manual recovery"):
        BotDeploymentService(docker, store).reconcile_startup()


def test_startup_reconciliation_stops_unrecorded_install_without_deleting_it():
    orphan = FakeReconcileContainer("orphan", "1.0.0", "sha256:orphan", "running")
    store = SimpleNamespace(database_path=":memory:", list_current=lambda: [])
    docker = SimpleNamespace(containers=FakeReconcileContainers([orphan]))

    result = BotDeploymentService(docker, store).reconcile_startup()

    assert result["stopped_unrecorded"] == 1
    assert orphan.attrs["State"]["Status"] == "exited"
    assert not getattr(orphan, "removed", False)
