"""Controlled installation, update and rollback workflows for Noscape bots."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from docker.errors import DockerException, ImageNotFound

from noscape_core.docker_runtime import (
    BOT_ID_LABEL,
    MANAGED_LABEL,
    ContainerNotFound,
    DockerOperationFailed,
)
from noscape_core.manifest import BotManifest

BOT_VERSION_LABEL = "io.noscape.bot-version"
IMAGE_DIGEST_LABEL = "io.noscape.image-digest"
INSTALL_TOKEN_LABEL = "io.noscape.install-token"

_operation_locks: dict[str, threading.Lock] = {}
_operation_locks_guard = threading.Lock()


class BotOperationInProgress(RuntimeError):
    """Another mutating operation is already running for this bot."""


@contextmanager
def _bot_operation(bot_id: str, state_store: Any | None = None):
    """Serialize a bot operation in-process and across Core processes."""
    with _operation_locks_guard:
        lock = _operation_locks.setdefault(bot_id, threading.Lock())
    if not lock.acquire(blocking=False):
        raise BotOperationInProgress(bot_id)

    lock_file = None
    try:
        database_path = getattr(state_store, "database_path", None)
        if database_path and database_path != ":memory:":
            lock_dir = Path(f"{database_path}.locks")
            lock_name = hashlib.sha256(bot_id.encode("utf-8")).hexdigest() + ".lock"
            try:
                lock_dir.mkdir(parents=True, exist_ok=True)
                lock_file = (lock_dir / lock_name).open("a+b")
            except OSError as exc:
                raise DeploymentStateUnavailable(
                    "Unable to open the persistent bot operation lock"
                ) from exc
            try:
                if os.name == "nt":
                    import msvcrt

                    lock_file.seek(0, os.SEEK_END)
                    if lock_file.tell() == 0:
                        lock_file.write(b"0")
                        lock_file.flush()
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                lock_file.close()
                lock_file = None
                if exc.errno in (11, 13, 36):
                    raise BotOperationInProgress(bot_id) from exc
                raise DeploymentStateUnavailable(
                    "Unable to acquire the persistent bot operation lock"
                ) from exc
        yield
    finally:
        try:
            if lock_file is not None:
                try:
                    if os.name == "nt":
                        import msvcrt

                        lock_file.seek(0)
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_file.close()
        finally:
            lock.release()


class BotAlreadyInstalled(RuntimeError):
    """A managed container already exists for this bot."""


class BotNotInstalled(RuntimeError):
    """No persisted deployment exists for this bot."""


class NoRollbackAvailable(RuntimeError):
    """No previous deployment is available for rollback."""


class DeploymentStateUnavailable(RuntimeError):
    """An operation requires the persistent deployment store."""


class InvalidBotConfiguration(ValueError):
    """Runtime configuration does not satisfy the bot manifest."""


class BotDeploymentService:
    """Deploys only manifest-approved images and named volumes."""

    def __init__(self, client: Any, state_store: Any | None = None) -> None:
        self.client = client
        self.state_store = state_store

    def reconcile_startup(self) -> dict[str, int]:
        """Restore SQLite's last committed deployment before the API serves traffic.

        Containers are never deleted here. For each recorded bot, non-current
        managed containers are stopped and verified before the committed
        container is started. Missing or mismatched committed containers fail
        closed and require manual recovery.
        """
        store = self._require_store()
        deployments = store.list_current()
        committed_bot_ids = {deployment["bot_id"] for deployment in deployments}
        summary = {
            "bots": 0,
            "stopped_uncommitted": 0,
            "restarted_committed": 0,
            "stopped_unrecorded": 0,
        }
        for deployment in deployments:
            bot_id = deployment["bot_id"]
            with _bot_operation(bot_id, store):
                try:
                    current = self._get_owned_container(
                        deployment["container_id"], bot_id, expected=deployment
                    )
                    containers = self.client.containers.list(
                        all=True,
                        filters={"label": [
                            f"{MANAGED_LABEL}=true",
                            f"{BOT_ID_LABEL}={bot_id}",
                        ]},
                    )
                    current_found = False
                    for container in containers:
                        labels = getattr(container, "labels", None) or (
                            (container.attrs or {}).get("Config", {}).get("Labels") or {}
                        )
                        if (
                            labels.get(MANAGED_LABEL) != "true"
                            or labels.get(BOT_ID_LABEL) != bot_id
                            or not labels.get(BOT_VERSION_LABEL)
                            or not labels.get(IMAGE_DIGEST_LABEL)
                        ):
                            raise DockerOperationFailed(
                                "A bot container has incomplete ownership metadata"
                            )
                        if container.id == deployment["container_id"]:
                            current_found = True
                            continue
                        container.reload()
                        if self._status(container) == "running":
                            container.stop(timeout=10)
                            container.reload()
                            if self._status(container) == "running":
                                raise DockerOperationFailed(
                                    "An uncommitted bot container could not be stopped"
                                )
                            summary["stopped_uncommitted"] += 1

                    if not current_found:
                        raise DockerOperationFailed(
                            "The committed bot container is missing from Docker"
                        )
                    current.reload()
                    if self._status(current) != "running":
                        current.start()
                        current.reload()
                        if self._status(current) != "running":
                            raise DockerOperationFailed(
                                "The committed bot container could not be restarted"
                            )
                        summary["restarted_committed"] += 1
                    summary["bots"] += 1
                except (DockerOperationFailed, DeploymentStateUnavailable):
                    raise
                except Exception as exc:
                    raise DockerOperationFailed(
                        "Startup deployment reconciliation failed; manual recovery may be required"
                    ) from exc

        # A first install can be interrupted after Docker starts the container
        # but before SQLite commits it. Stop such unrecorded managed containers,
        # but never remove them or their volumes automatically.
        try:
            unrecorded = self.client.containers.list(
                all=True, filters={"label": [f"{MANAGED_LABEL}=true"]}
            )
            for container in unrecorded:
                labels = getattr(container, "labels", None) or (
                    (container.attrs or {}).get("Config", {}).get("Labels") or {}
                )
                bot_id = labels.get(BOT_ID_LABEL)
                if (
                    labels.get(MANAGED_LABEL) != "true"
                    or not bot_id
                    or not labels.get(BOT_VERSION_LABEL)
                    or not labels.get(IMAGE_DIGEST_LABEL)
                ):
                    raise DockerOperationFailed(
                        "A managed container has incomplete ownership metadata"
                    )
                if bot_id in committed_bot_ids:
                    continue
                container.reload()
                if self._status(container) == "running":
                    container.stop(timeout=10)
                    container.reload()
                    if self._status(container) == "running":
                        raise DockerOperationFailed(
                            "An unrecorded managed container could not be stopped"
                        )
                    summary["stopped_unrecorded"] += 1
        except DockerOperationFailed:
            raise
        except Exception as exc:
            raise DockerOperationFailed(
                "Unrecorded managed containers could not be reconciled safely"
            ) from exc
        return summary

    def install(
        self, manifest: BotManifest, supplied_environment: dict[str, str] | None = None
    ) -> dict[str, str]:
        with _bot_operation(manifest.bot_id, self.state_store):
            return self._install_locked(manifest, supplied_environment)

    def _install_locked(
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

            image_id, digest = self._pull_image(manifest)
            volumes, created_volumes = self._create_volumes(manifest)
            container = None
            try:
                container = self.client.containers.create(
                    image=image_id,
                    name=f"noscape-{manifest.bot_id}",
                    detach=True,
                    environment=environment,
                    volumes=volumes,
                    labels=self._labels(manifest, digest),
                    **self._security_options(),
                )
                container.start()
                self._wait_for_healthcheck(container, manifest)
                self._record_state(
                    manifest, container, digest, list(volumes), action="install"
                )
                return self._result(manifest, container, digest)
            except Exception as exc:
                if container is not None:
                    try:
                        container.remove(force=True)
                    except Exception:
                        pass
                self._cleanup_created_volumes(created_volumes, manifest.bot_id)
                if isinstance(exc, DockerOperationFailed):
                    raise
                raise DockerOperationFailed(
                    "Bot installation failed; newly created unused volumes were cleaned up"
                ) from exc
        except (BotAlreadyInstalled, InvalidBotConfiguration, DockerOperationFailed):
            raise
        except ImageNotFound as exc:
            raise DockerOperationFailed(f"Bot image not found: {manifest.image}") from exc
        except DockerException as exc:
            raise DockerOperationFailed("Docker deployment operation failed") from exc

    def update(
        self, manifest: BotManifest, supplied_environment: dict[str, str] | None = None
    ) -> dict[str, str]:
        with _bot_operation(manifest.bot_id, self.state_store):
            return self._update_locked(manifest, supplied_environment)

    def update_configuration(
        self, manifest: BotManifest, supplied_environment: dict[str, str]
    ) -> dict[str, str]:
        """Apply configuration to the latest installed release under its bot lock."""
        with _bot_operation(manifest.bot_id, self.state_store):
            store = self._require_store()
            current = store.get_current(manifest.bot_id)
            if current is None:
                raise BotNotInstalled(manifest.bot_id)
            installed_manifest = manifest.model_copy(
                update={"version": current["version"], "image": current["image"]}
            )
            return self._update_locked(installed_manifest, supplied_environment)

    def _update_locked(
        self, manifest: BotManifest, supplied_environment: dict[str, str] | None = None
    ) -> dict[str, str]:
        """Replace the running version while retaining the stopped previous container."""
        store = self._require_store()
        current = store.get_current(manifest.bot_id)
        if current is None:
            raise BotNotInstalled(manifest.bot_id)
        same_version = current["version"] == manifest.version
        if same_version and not supplied_environment:
            raise DockerOperationFailed(
                "The requested bot version is already installed; "
                "provide configuration changes to recreate it"
            )

        candidate = None
        old_container = None
        old_was_stopped = False
        try:
            old_container = self._get_owned_container(
                current["container_id"], manifest.bot_id, expected=current
            )
            environment = self._updated_environment(
                manifest, old_container, supplied_environment or {}
            )
            volumes = self._reuse_volumes(manifest, old_container)
            if same_version:
                image_id = old_container.image.id
                digest = current["image_digest"]
            else:
                image_id, digest = self._pull_image(manifest)
            candidate = self.client.containers.create(
                image=image_id,
                name=f"noscape-{manifest.bot_id}-{manifest.version}-{uuid4().hex[:8]}",
                detach=True,
                environment=environment,
                volumes=volumes,
                labels=self._labels(manifest, digest),
                **self._security_options(),
            )

            old_container.reload()
            if self._status(old_container) == "running":
                old_container.stop(timeout=10)
                old_was_stopped = True

            candidate.start()
            self._wait_for_healthcheck(candidate, manifest)
            candidate.reload()
            if self._status(candidate) != "running":
                raise DockerOperationFailed("Updated bot did not reach running state")

            self._record_state(
                manifest, candidate, digest, list(volumes), action="update"
            )
            return self._result(manifest, candidate, digest)
        except Exception as exc:
            candidate_cleanup_error = None
            if candidate is not None:
                try:
                    candidate.remove(force=True)
                except Exception as remove_exc:
                    # Removal can fail after Docker has accepted a start request.
                    # Explicitly stop and inspect the candidate before restoring old.
                    try:
                        candidate.stop(timeout=10)
                        candidate.reload()
                        if self._status(candidate) == "running":
                            raise DockerOperationFailed(
                                "Candidate container is still running after stop request"
                            )
                    except Exception as stop_exc:
                        candidate_cleanup_error = stop_exc
                    else:
                        candidate_cleanup_error = remove_exc

            previous_restore_error = None
            if old_container is not None and old_was_stopped:
                try:
                    old_container.start()
                    old_container.reload()
                    if self._status(old_container) != "running":
                        raise DockerOperationFailed(
                            "Previous container did not return to running state"
                        )
                except Exception as restore_exc:
                    previous_restore_error = restore_exc

            if candidate_cleanup_error is not None or previous_restore_error is not None:
                details = []
                if candidate_cleanup_error is not None:
                    details.append("candidate cleanup incomplete")
                if previous_restore_error is not None:
                    details.append("previous deployment restoration failed")
                raise DockerOperationFailed(
                    "Update failed and recovery is incomplete: "
                    + "; ".join(details)
                    + ". Inspect both containers before retrying."
                ) from (previous_restore_error or candidate_cleanup_error)

            if isinstance(exc, (BotNotInstalled, InvalidBotConfiguration, DockerOperationFailed)):
                raise
            if isinstance(exc, DockerException):
                raise DockerOperationFailed(
                    "Docker update operation failed; previous version restored"
                ) from exc
            raise DockerOperationFailed("Bot update failed; previous version restored") from exc

    def rollback(self, bot_id: str) -> dict[str, str]:
        with _bot_operation(bot_id, self.state_store):
            return self._rollback_locked(bot_id)

    def _rollback_locked(self, bot_id: str) -> dict[str, str]:
        """Reactivate the most recent retained deployment for a bot."""
        store = self._require_store()
        current = store.get_current(bot_id)
        if current is None:
            raise BotNotInstalled(bot_id)
        previous = store.get_previous(bot_id, current["container_id"])
        if previous is None:
            raise NoRollbackAvailable(bot_id)

        current_container = None
        previous_container = None
        current_was_stopped = False
        previous_start_attempted = False
        try:
            current_container = self._get_owned_container(
                current["container_id"], bot_id, expected=current
            )
            previous_container = self._get_owned_container(
                previous["container_id"], bot_id, expected=previous
            )
            previous_container.reload()
            if self._status(previous_container) == "running":
                raise DockerOperationFailed("Previous deployment is unexpectedly running")

            current_container.reload()
            if self._status(current_container) == "running":
                current_container.stop(timeout=10)
                current_was_stopped = True

            previous_start_attempted = True
            previous_container.start()
            previous_container.reload()
            if self._status(previous_container) != "running":
                raise DockerOperationFailed("Previous bot did not reach running state")

            store.record_deployment(
                bot_id=bot_id,
                container_id=previous["container_id"],
                container_name=previous["container_name"],
                version=previous["version"],
                image=previous["image"],
                image_digest=previous["image_digest"],
                volume_names=previous["volume_names"],
                status="running",
                action="rollback",
            )
            return {
                "bot_id": bot_id,
                "container_id": previous["container_id"],
                "name": previous["container_name"],
                "version": previous["version"],
                "image_digest": previous["image_digest"],
                "state": "running",
            }
        except Exception as exc:
            recovery_errors = []

            # Only stop the previous deployment if this rollback attempted to
            # start it. In particular, never stop a container merely because
            # inspection found it already running before the operation began.
            if previous_container is not None and previous_start_attempted:
                stop_error = None
                try:
                    previous_container.stop(timeout=10)
                except Exception as stop_exc:
                    stop_error = stop_exc
                try:
                    previous_container.reload()
                    if self._status(previous_container) == "running":
                        recovery_errors.append(
                            stop_error
                            or DockerOperationFailed(
                                "Previous deployment is still running after rollback recovery"
                            )
                        )
                except Exception as inspect_exc:
                    recovery_errors.append(inspect_exc)

            if current_container is not None and current_was_stopped:
                try:
                    current_container.start()
                    current_container.reload()
                    if self._status(current_container) != "running":
                        raise DockerOperationFailed(
                            "Current deployment did not return to running state"
                        )
                except Exception as restore_exc:
                    recovery_errors.append(restore_exc)

            if recovery_errors:
                raise DockerOperationFailed(
                    "Rollback failed and recovery is incomplete; inspect both deployments"
                ) from recovery_errors[0]
            if isinstance(exc, (BotNotInstalled, NoRollbackAvailable, DockerOperationFailed)):
                raise
            if isinstance(exc, DockerException):
                raise DockerOperationFailed("Docker rollback operation failed") from exc
            raise DockerOperationFailed("Rollback failed; current version restored") from exc

    @staticmethod
    def _wait_for_healthcheck(container: Any, manifest: BotManifest) -> None:
        """Wait for an image-defined Docker HEALTHCHECK when the manifest requires it."""
        policy = manifest.healthcheck
        if policy is None:
            return

        deadline = time.monotonic() + policy.startup_timeout_seconds
        while True:
            container.reload()
            state = (container.attrs or {}).get("State") or {}
            health = state.get("Health")
            if not isinstance(health, dict):
                raise DockerOperationFailed(
                    "Bot manifest requires a Docker HEALTHCHECK, but the image has none"
                )

            status = health.get("Status")
            if status == "healthy":
                return
            if status == "unhealthy":
                raise DockerOperationFailed(
                    "Bot failed its Docker HEALTHCHECK during startup"
                )
            if status != "starting":
                raise DockerOperationFailed(
                    f"Bot reported an unsupported Docker health status: {status!r}"
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DockerOperationFailed(
                    "Bot did not become healthy before the startup timeout"
                )
            time.sleep(min(policy.poll_interval_seconds, remaining))

    def _require_store(self) -> Any:
        if self.state_store is None:
            raise DeploymentStateUnavailable("Persistent deployment state is required")
        return self.state_store

    def _record_state(
        self,
        manifest: BotManifest,
        container: Any,
        digest: str,
        volume_names: list[str],
        *,
        action: str,
    ) -> None:
        if self.state_store is None:
            return
        try:
            self.state_store.record_deployment(
                bot_id=manifest.bot_id,
                container_id=container.id,
                container_name=container.name,
                version=manifest.version,
                image=manifest.image,
                image_digest=digest,
                volume_names=volume_names,
                status="running",
                action=action,
            )
        except Exception as exc:
            try:
                container.remove(force=True)
            except Exception:
                pass
            raise DockerOperationFailed(
                "Deployment state could not be saved; the new container was removed"
            ) from exc

    def _pull_image(self, manifest: BotManifest) -> tuple[str, str]:
        image = self.client.images.pull(manifest.image)
        image_id = image.id
        image_info = self.client.api.inspect_image(image_id)
        repo_name = manifest.image.rsplit(":", 1)[0]
        digest = next(
            (
                item.rsplit("@", 1)[1]
                for item in image_info.get("RepoDigests") or []
                if item.startswith(repo_name + "@")
            ),
            None,
        )
        if not digest:
            raise DockerOperationFailed("Pulled image did not expose a verifiable digest")
        return image_id, digest

    def _create_volumes(
        self, manifest: BotManifest
    ) -> tuple[dict[str, dict[str, str | bool]], list[tuple[str, str]]]:
        volumes: dict[str, dict[str, str | bool]] = {}
        created_volumes: list[tuple[str, str]] = []
        install_token = uuid4().hex
        try:
            for volume in manifest.volumes:
                volume_name = f"noscape-{manifest.bot_id}-{volume.name}"
                docker_volume = self.client.volumes.create(
                    name=volume_name,
                    labels={
                        MANAGED_LABEL: "true",
                        BOT_ID_LABEL: manifest.bot_id,
                        INSTALL_TOKEN_LABEL: install_token,
                    },
                )
                self._verify_volume(docker_volume, volume_name, manifest.bot_id)
                labels = (docker_volume.attrs or {}).get("Labels") or {}
                if labels.get(INSTALL_TOKEN_LABEL) == install_token:
                    created_volumes.append((volume_name, install_token))
                volumes[volume_name] = {
                    "bind": volume.target,
                    "mode": "ro" if volume.read_only else "rw",
                }
        except Exception:
            self._cleanup_created_volumes(created_volumes, manifest.bot_id)
            raise
        return volumes, created_volumes

    def _cleanup_created_volumes(
        self, created_volumes: list[tuple[str, str]], bot_id: str
    ) -> None:
        """Remove only volumes tagged by this install attempt and not mounted anywhere."""
        for name, install_token in created_volumes:
            try:
                volume = self.client.volumes.get(name)
                labels = (volume.attrs or {}).get("Labels") or {}
                if (
                    labels.get(MANAGED_LABEL) != "true"
                    or labels.get(BOT_ID_LABEL) != bot_id
                    or labels.get(INSTALL_TOKEN_LABEL) != install_token
                ):
                    continue
                users = self.client.containers.list(
                    all=True, filters={"volume": name}
                )
                if users:
                    continue
                volume.remove(force=False)
            except Exception:
                # Cleanup is best-effort; uncertainty must never risk deleting data.
                continue

    def _reuse_volumes(
        self, manifest: BotManifest, container: Any
    ) -> dict[str, dict[str, str | bool]]:
        attrs = container.attrs or {}
        mounts = attrs.get("Mounts") or []
        expected = {
            f"noscape-{manifest.bot_id}-{volume.name}": volume
            for volume in manifest.volumes
        }
        actual = {
            mount.get("Name"): mount
            for mount in mounts
            if mount.get("Type") == "volume" and mount.get("Name")
        }
        if set(actual) != set(expected):
            raise DockerOperationFailed(
                "Bot volume definitions changed; automatic update is blocked to protect data"
            )

        volumes: dict[str, dict[str, str | bool]] = {}
        for name, volume in expected.items():
            mount = actual[name]
            if (
                mount.get("Destination") != volume.target
                or bool(mount.get("RW")) == volume.read_only
            ):
                raise DockerOperationFailed(
                    "Bot volume mount changed; automatic update is blocked to protect data"
                )
            docker_volume = self.client.volumes.get(name)
            self._verify_volume(docker_volume, name, manifest.bot_id)
            volumes[name] = {
                "bind": volume.target,
                "mode": "ro" if volume.read_only else "rw",
            }
        return volumes

    @staticmethod
    def _verify_volume(volume: Any, name: str, bot_id: str) -> None:
        labels = (volume.attrs or {}).get("Labels") or {}
        if labels.get(MANAGED_LABEL) != "true" or labels.get(BOT_ID_LABEL) != bot_id:
            raise DockerOperationFailed(f"Named volume is not owned by bot {bot_id}: {name}")

    def _get_owned_container(
        self,
        container_id: str,
        bot_id: str,
        *,
        expected: dict[str, Any] | None = None,
    ) -> Any:
        try:
            container = self.client.containers.get(container_id)
        except DockerException as exc:
            raise ContainerNotFound(container_id) from exc
        labels = getattr(container, "labels", None) or (
            (container.attrs or {}).get("Config", {}).get("Labels") or {}
        )
        if labels.get(MANAGED_LABEL) != "true" or labels.get(BOT_ID_LABEL) != bot_id:
            raise DockerOperationFailed("Deployment container ownership validation failed")
        if expected is not None:
            expected_labels = {
                BOT_VERSION_LABEL: expected["version"],
                IMAGE_DIGEST_LABEL: expected["image_digest"],
            }
            if any(labels.get(key) != value for key, value in expected_labels.items()):
                raise DockerOperationFailed(
                    "Deployment container metadata does not match the persisted state"
                )
        return container

    @staticmethod
    def _updated_environment(
        manifest: BotManifest, container: Any, supplied: dict[str, str]
    ) -> dict[str, str]:
        declared = {item.name for item in manifest.environment}
        existing: dict[str, str] = {}
        raw_environment = ((container.attrs or {}).get("Config") or {}).get("Env") or []
        for entry in raw_environment:
            if isinstance(entry, str) and "=" in entry:
                name, value = entry.split("=", 1)
                if name in declared:
                    existing[name] = value
        existing.update(supplied)
        return BotDeploymentService._validate_environment(manifest, existing)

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

    @staticmethod
    def _labels(manifest: BotManifest, digest: str) -> dict[str, str]:
        return {
            MANAGED_LABEL: "true",
            BOT_ID_LABEL: manifest.bot_id,
            BOT_VERSION_LABEL: manifest.version,
            IMAGE_DIGEST_LABEL: digest,
        }

    @staticmethod
    def _security_options() -> dict[str, Any]:
        return {
            "restart_policy": {"Name": "unless-stopped"},
            "init": True,
            "security_opt": ["no-new-privileges:true"],
            "cap_drop": ["ALL"],
            "pids_limit": 256,
        }

    @staticmethod
    def _status(container: Any) -> str:
        return (container.attrs or {}).get("State", {}).get(
            "Status", getattr(container, "status", "unknown")
        )

    @staticmethod
    def _result(manifest: BotManifest, container: Any, digest: str) -> dict[str, str]:
        return {
            "bot_id": manifest.bot_id,
            "container_id": container.id,
            "name": container.name,
            "version": manifest.version,
            "image_digest": digest,
            "state": "running",
        }
