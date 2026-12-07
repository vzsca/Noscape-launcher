"""Controlled first-install workflow for manifest-declared bots."""

from __future__ import annotations

from typing import Any

from docker.errors import DockerException, ImageNotFound

from noscape_core.docker_runtime import (
    BOT_ID_LABEL,
    MANAGED_LABEL,
    DockerOperationFailed,
    DockerUnavailable,
)
from noscape_core.manifest import BotManifest


BOT_VERSION_LABEL = "io.noscape.bot-version"
IMAGE_DIGEST_LABEL = "io.noscape.image-digest"


class BotAlreadyInstalled(RuntimeError):
    """A managed container already exists for this bot."""


class InvalidBotConfiguration(ValueError):
    """Runtime configuration does not satisfy the bot manifest."""


class BotDeploymentService:
    """Deploys only manifest-approved images and named volumes."""

    def __init__(self, client: Any, state_store: Any | None = None) -> None:
        self.client = client
        self.state_store = state_store

    def install(
        self, manifest: BotManifest, supplied_environment: dict[str, str] | None = None
    ) -> dict[str, str]:
        environment = self._validate_environment(manifest, supplied_environment or {})
        try:
            existing = self.client.containers.list(
                all=True,
                filters={"label": [f"{BOT_ID_LABEL}={manifest.bot_id}"]},
            )
            if existing:
                raise BotAlreadyInstalled(manifest.bot_id)

            image = self.client.images.pull(manifest.image)
            image_id = image.id
            image_info = self.client.api.inspect_image(image_id)
            repo_digests = image_info.get("RepoDigests") or []
            digest = next(
                (
                    item.rsplit("@", 1)[1]
                    for item in repo_digests
                    if item.startswith(manifest.image.rsplit(":", 1)[0] + "@")
                ),
                None,
            )
            if not digest:
                raise DockerOperationFailed("Pulled image did not expose a verifiable digest")

            volumes: dict[str, dict[str, str | bool]] = {}
            for volume in manifest.volumes:
                volume_name = f"noscape-{manifest.bot_id}-{volume.name}"
                docker_volume = self.client.volumes.create(
                    name=volume_name,
                    labels={
                        MANAGED_LABEL: "true",
                        BOT_ID_LABEL: manifest.bot_id,
                    },
                )
                volume_labels = (docker_volume.attrs or {}).get("Labels") or {}
                if (
                    volume_labels.get(MANAGED_LABEL) != "true"
                    or volume_labels.get(BOT_ID_LABEL) != manifest.bot_id
                ):
                    raise DockerOperationFailed(
                        f"Named volume is not owned by bot {manifest.bot_id}: {volume_name}"
                    )
                volumes[volume_name] = {
                    "bind": volume.target,
                    "mode": "ro" if volume.read_only else "rw",
                }

            labels = {
                MANAGED_LABEL: "true",
                BOT_ID_LABEL: manifest.bot_id,
                BOT_VERSION_LABEL: manifest.version,
                IMAGE_DIGEST_LABEL: digest,
            }
            container = self.client.containers.create(
                image=image_id,
                name=f"noscape-{manifest.bot_id}",
                detach=True,
                environment=environment,
                volumes=volumes,
                labels=labels,
                restart_policy={"Name": "unless-stopped"},
                init=True,
                security_opt=["no-new-privileges:true"],
                cap_drop=["ALL"],
                pids_limit=256,
            )
            try:
                container.start()
            except Exception as exc:
                container.remove(force=True)
                raise DockerOperationFailed(
                    "Bot container was created but failed to start"
                ) from exc

            if self.state_store is not None:
                try:
                    self.state_store.record_deployment(
                        bot_id=manifest.bot_id,
                        container_id=container.id,
                        container_name=container.name,
                        version=manifest.version,
                        image=manifest.image,
                        image_digest=digest,
                        volume_names=list(volumes),
                        status="running",
                        action="install",
                    )
                except Exception as exc:
                    container.remove(force=True)
                    raise DockerOperationFailed(
                        "Deployment state could not be saved; the new container was removed"
                    ) from exc

            return {
                "bot_id": manifest.bot_id,
                "container_id": container.id,
                "name": container.name,
                "version": manifest.version,
                "image_digest": digest,
                "state": "running",
            }
        except (BotAlreadyInstalled, InvalidBotConfiguration, DockerOperationFailed):
            raise
        except ImageNotFound as exc:
            raise DockerOperationFailed(f"Bot image not found: {manifest.image}") from exc
        except DockerException as exc:
            raise DockerUnavailable("Docker deployment operation failed") from exc

    @staticmethod
    def _validate_environment(
        manifest: BotManifest, supplied: dict[str, str]
    ) -> dict[str, str]:
        declared = {item.name: item for item in manifest.environment}
        unknown = set(supplied) - set(declared)
        if unknown:
            raise InvalidBotConfiguration(
                f"Undeclared environment variables: {', '.join(sorted(unknown))}"
            )

        result: dict[str, str] = {}
        for name, setting in declared.items():
            value = supplied.get(name, setting.default)
            if value is None:
                if setting.required:
                    raise InvalidBotConfiguration(f"Missing required setting: {name}")
                continue
            if not isinstance(value, str):
                raise InvalidBotConfiguration(f"Setting must be a string: {name}")
            result[name] = value
        return result
