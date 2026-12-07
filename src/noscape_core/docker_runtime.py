"""Narrow Docker Engine adapter for Noscape-managed containers.

The Core intentionally only operates on containers carrying the
io.noscape.managed=true label. This prevents accidental control of unrelated
containers on the host.
"""

from __future__ import annotations

import docker
from docker.errors import APIError, DockerException, NotFound

from typing import Any


MANAGED_LABEL = "io.noscape.managed"
BOT_ID_LABEL = "io.noscape.bot-id"


class DockerUnavailable(RuntimeError):
    """Docker Engine cannot be reached."""


class ContainerNotFound(RuntimeError):
    """The requested Noscape-managed container does not exist."""


class ContainerNotManaged(RuntimeError):
    """The container exists but is not owned by Noscape."""


class DockerOperationFailed(RuntimeError):
    """Docker rejected an operation."""


class DockerRuntime:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                self._client = docker.from_env(timeout=5)
            except DockerException as exc:
                raise DockerUnavailable("Unable to initialize the Docker client") from exc
        return self._client

    def ping(self) -> bool:
        try:
            return bool(self._get_client().ping())
        except DockerException:
            return False

    def list_managed(self) -> list[dict[str, Any]]:
        try:
            containers = self._get_client().containers.list(
                all=True,
                filters={"label": [f"{MANAGED_LABEL}=true"]},
            )
            return [self._serialize(container) for container in containers]
        except DockerException as exc:
            raise DockerUnavailable("Unable to list Docker containers") from exc

    def get_managed(self, container_id: str) -> Any:
        try:
            container = self._get_client().containers.get(container_id)
        except NotFound as exc:
            raise ContainerNotFound(container_id) from exc
        except DockerException as exc:
            raise DockerUnavailable("Unable to inspect Docker container") from exc

        if container.labels.get(MANAGED_LABEL) != "true":
            raise ContainerNotManaged(container_id)
        return container

    def start(self, container_id: str) -> dict[str, Any]:
        return self._act(container_id, "start")

    def stop(self, container_id: str) -> dict[str, Any]:
        return self._act(container_id, "stop")

    def restart(self, container_id: str) -> dict[str, Any]:
        return self._act(container_id, "restart")

    def logs(self, container_id: str, tail: int = 200) -> dict[str, Any]:
        container = self.get_managed(container_id)
        try:
            raw = container.logs(
                stdout=True,
                stderr=True,
                timestamps=True,
                tail=max(1, min(tail, 1000)),
            )
            decoded = raw.decode("utf-8", errors="replace")
            return {
                "id": container.id,
                "name": container.name,
                "lines": decoded.splitlines(),
            }
        except DockerException as exc:
            raise DockerOperationFailed("Unable to read container logs") from exc

    def _act(self, container_id: str, action: str) -> dict[str, Any]:
        container = self.get_managed(container_id)
        try:
            getattr(container, action)(timeout=10) if action != "start" else container.start()
            container.reload()
            return {
                "id": container.id,
                "name": container.name,
                "state": container.attrs.get("State", {}).get("Status", "unknown"),
                "action": action,
            }
        except (APIError, DockerException) as exc:
            raise DockerOperationFailed(f"Docker failed to {action} container") from exc

    @staticmethod
    def _serialize(container: Any) -> dict[str, Any]:
        attrs = container.attrs or {}
        config = attrs.get("Config") or {}
        image = config.get("Image") or (
            container.image.tags[0] if container.image.tags else "unknown"
        )
        return {
            "id": container.short_id,
            "name": container.name,
            "image": image,
            "status": container.status,
            "state": (attrs.get("State") or {}).get("Status", container.status),
            "created": attrs.get("Created"),
        }
