import pytest

from noscape_core.docker_runtime import (
    MANAGED_LABEL,
    ContainerNotManaged,
    DockerRuntime,
)


class FakeContainer:
    id = "container-full-id"
    short_id = "container"
    name = "test-bot"
    status = "running"
    labels = {MANAGED_LABEL: "true"}
    attrs = {
        "Config": {"Image": "ghcr.io/example/test-bot:1.0.0"},
        "State": {"Status": "running"},
        "Created": "2026-01-01T00:00:00Z",
    }
    image = type("FakeImage", (), {"tags": []})()

    def start(self):
        self.status = "running"

    def stop(self, timeout=10):
        self.status = "exited"

    def restart(self, timeout=10):
        self.status = "running"

    def reload(self):
        self.attrs["State"]["Status"] = self.status

    def logs(self, **_kwargs):
        return b"line one\nline two\n"


class FakeContainers:
    def __init__(self, container):
        self.container = container

    def get(self, _container_id):
        return self.container

    def list(self, **_kwargs):
        return [self.container]


class FakeDockerClient:
    def __init__(self, container):
        self.containers = FakeContainers(container)


def test_list_managed_serializes_container():
    container = FakeContainer()
    runtime = DockerRuntime(FakeDockerClient(container))

    result = runtime.list_managed()

    assert result[0]["name"] == "test-bot"
    assert result[0]["image"] == "ghcr.io/example/test-bot:1.0.0"


def test_unmanaged_container_is_rejected():
    container = FakeContainer()
    container.labels = {}
    runtime = DockerRuntime(FakeDockerClient(container))

    with pytest.raises(ContainerNotManaged):
        runtime.get_managed("container")


def test_logs_are_split_into_lines():
    runtime = DockerRuntime(FakeDockerClient(FakeContainer()))

    result = runtime.logs("container-full-id", tail=2)

    assert result["lines"] == ["line one", "line two"]
