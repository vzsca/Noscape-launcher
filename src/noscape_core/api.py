"""FastAPI application factory and versioned Core API."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import FastAPI, Query, Request, status
from fastapi.responses import JSONResponse

from noscape_core import __version__
from noscape_core.config import Settings
from noscape_core.state_store import DeploymentStore
from noscape_core.deployment import (
    _bot_operation,
    BotAlreadyInstalled,
    BotOperationInProgress,
    BotDeploymentService,
    BotNotInstalled,
    DeploymentStateUnavailable,
    InvalidBotConfiguration,
    NoRollbackAvailable,
)
from noscape_core.docker_runtime import (
    BOT_ID_LABEL,
    ContainerNotFound,
    ContainerNotManaged,
    DockerOperationFailed,
    DockerRuntime,
    DockerUnavailable,
)
from noscape_core.manifest import BotManifest, ManifestNotInstallable
from noscape_core.registry import ManifestNotFound, ManifestRegistry, ManifestRegistryError
from noscape_core.releases import GitHubReleaseClient, ReleaseProviderError
from noscape_core.schemas import (
    ContainerActionResponse,
    ContainerLogsResponse,
    BotInstallRequest,
    BotInstallResponse,
    BotUpdateRequest,
    ContainerSummary,
    HealthResponse,
    DeploymentSnapshot,
    DeploymentHistoryEntry,
)


def create_app(
    runtime_factory: Callable[[], DockerRuntime] = DockerRuntime,
    registry_factory: Callable[[], ManifestRegistry] = ManifestRegistry,
    deployment_factory: Callable[[DockerRuntime], BotDeploymentService] | None = None,
    release_client_factory: Callable[[], GitHubReleaseClient] = GitHubReleaseClient,
    state_store_factory: Callable[[], DeploymentStore] | None = None,
) -> FastAPI:
    app = FastAPI(
        title="Noscape Launcher Core",
        version=__version__,
        summary="Local control API for Noscape-managed Docker containers.",
    )
    reconcile_default_runtime = (
        runtime_factory is DockerRuntime
        and deployment_factory is None
        and state_store_factory is None
    )
    app.state.runtime_factory = runtime_factory
    app.state.registry_factory = registry_factory
    app.state.release_client_factory = release_client_factory
    app.state.state_store_factory = state_store_factory or (
        lambda: DeploymentStore(Settings.from_env().state_db)
    )

    if reconcile_default_runtime:
        @app.on_event("startup")
        def reconcile_persisted_deployments() -> None:
            store = app.state.state_store_factory()
            docker_runtime = app.state.runtime_factory()
            app.state.runtime = docker_runtime
            if not docker_runtime.ping():
                if store.list_current():
                    raise RuntimeError(
                        "Docker is unavailable while persisted deployments require reconciliation"
                    )
                return
            summary = BotDeploymentService(
                docker_runtime._get_client(), store
            ).reconcile_startup()
            app.state.startup_reconciliation = summary

    def runtime(request: Request) -> DockerRuntime:
        instance = getattr(request.app.state, "runtime", None)
        if instance is None:
            instance = request.app.state.runtime_factory()
            request.app.state.runtime = instance
        return instance

    def registry(request: Request) -> ManifestRegistry:
        instance = getattr(request.app.state, "registry", None)
        if instance is None:
            instance = request.app.state.registry_factory()
            request.app.state.registry = instance
        return instance

    def mutate_container(request: Request, container_id: str, action: str):
        docker_runtime = runtime(request)
        container = docker_runtime.get_managed(container_id)
        bot_id = (container.labels or {}).get(BOT_ID_LABEL)
        if not bot_id:
            raise ContainerNotManaged(container_id)
        with _bot_operation(bot_id, request.app.state.state_store_factory()):
            return getattr(docker_runtime, action)(container_id)

    @app.exception_handler(BotOperationInProgress)
    async def bot_operation_in_progress_handler(_request: Request, exc: BotOperationInProgress):
        return JSONResponse(
            status_code=409,
            content={"detail": f"Bot operation already in progress: {exc}"},
        )

    @app.exception_handler(BotAlreadyInstalled)
    async def bot_already_installed_handler(_request: Request, exc: BotAlreadyInstalled):
        return JSONResponse(status_code=409, content={"detail": f"Bot already installed: {exc}"})

    @app.exception_handler(BotNotInstalled)
    async def bot_not_installed_handler(_request: Request, exc: BotNotInstalled):
        return JSONResponse(status_code=404, content={"detail": f"Bot not installed: {exc}"})

    @app.exception_handler(NoRollbackAvailable)
    async def no_rollback_handler(_request: Request, exc: NoRollbackAvailable):
        return JSONResponse(status_code=409, content={"detail": f"No rollback available: {exc}"})

    @app.exception_handler(DeploymentStateUnavailable)
    async def deployment_state_handler(_request: Request, exc: DeploymentStateUnavailable):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(InvalidBotConfiguration)
    async def invalid_bot_configuration_handler(_request: Request, exc: InvalidBotConfiguration):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(ManifestNotInstallable)
    async def manifest_not_installable_handler(_request: Request, exc: ManifestNotInstallable):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ManifestNotFound)
    async def manifest_not_found_handler(_request: Request, exc: ManifestNotFound):
        return JSONResponse(status_code=404, content={"detail": f"Bot not found: {exc}"})

    @app.exception_handler(ManifestRegistryError)
    async def manifest_registry_handler(_request: Request, exc: ManifestRegistryError):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(DockerUnavailable)
    async def docker_unavailable_handler(_request: Request, exc: DockerUnavailable):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(ContainerNotFound)
    async def container_not_found_handler(_request: Request, exc: ContainerNotFound):
        return JSONResponse(status_code=404, content={"detail": f"Container not found: {exc}"})

    @app.exception_handler(ContainerNotManaged)
    async def container_not_managed_handler(_request: Request, exc: ContainerNotManaged):
        return JSONResponse(
            status_code=403,
            content={"detail": f"Container is not managed by Noscape: {exc}"},
        )

    @app.exception_handler(DockerOperationFailed)
    async def docker_operation_handler(_request: Request, exc: DockerOperationFailed):
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.get("/api/v1/health", response_model=HealthResponse, tags=["system"])
    def health(request: Request) -> HealthResponse:
        docker_ok = runtime(request).ping()
        return HealthResponse(
            status="ok" if docker_ok else "degraded",
            version=__version__,
            docker="available" if docker_ok else "unavailable",
        )

    @app.exception_handler(ReleaseProviderError)
    async def release_provider_handler(_request: Request, exc: ReleaseProviderError):
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    def deployment_service(request: Request) -> BotDeploymentService:
        if deployment_factory is not None:
            return deployment_factory(runtime(request))
        return BotDeploymentService(
            runtime(request)._get_client(), request.app.state.state_store_factory()
        )

    @app.get("/api/v1/bots", response_model=list[BotManifest], tags=["bots"])
    def list_bots(request: Request) -> list[BotManifest]:
        return registry(request).list()

    @app.post(
        "/api/v1/bots/{bot_id}/install",
        response_model=BotInstallResponse,
        status_code=status.HTTP_201_CREATED,
        tags=["bots"],
    )
    def install_bot(
        bot_id: str, payload: BotInstallRequest, request: Request
    ) -> BotInstallResponse:
        manifest = registry(request).get(bot_id)
        if not manifest.installable:
            raise ManifestNotInstallable(
                manifest.availability_note or "Bot release is not available"
            )
        result = deployment_service(request).install(manifest, payload.environment)
        return BotInstallResponse(**result)

    @app.post(
        "/api/v1/bots/{bot_id}/configuration",
        response_model=BotInstallResponse,
        tags=["bots"],
    )
    def update_bot_configuration(
        bot_id: str, payload: BotInstallRequest, request: Request
    ) -> BotInstallResponse:
        if not payload.environment:
            return JSONResponse(
                status_code=422,
                content={"detail": "Provide at least one configuration value to change"},
            )
        manifest = registry(request).get(bot_id)
        if request.app.state.state_store_factory().get_current(bot_id) is None:
            return JSONResponse(
                status_code=404,
                content={"detail": "Bot has no deployment"},
            )
        # This preflight only checks existence; the service re-reads the exact
        # installed release after acquiring the cross-process lock.
        # The service reads the installed release after acquiring the per-bot
        # cross-process lock, avoiding a stale version read racing an update.
        result = deployment_service(request).update_configuration(
            manifest, payload.environment
        )
        return BotInstallResponse(**result)

    @app.get("/api/v1/bots/{bot_id}/releases", tags=["bots"])
    def list_bot_releases(bot_id: str, request: Request, include_prereleases: bool = False):
        manifest = registry(request).get(bot_id)
        if manifest.release_repository is None:
            return JSONResponse(
                status_code=409,
                content={"detail": "No release_repository configured for this bot"},
            )
        releases = request.app.state.release_client_factory().list_releases(
            manifest.release_repository, include_prereleases=include_prereleases
        )
        deployment = request.app.state.state_store_factory().get_current(bot_id)
        current_version = deployment["version"] if deployment else manifest.version
        for release in releases:
            release["image"] = "ghcr.io/vzsca/" + bot_id + ":" + release["version"]
            release["current"] = release["version"] == current_version
        return releases

    @app.post(
        "/api/v1/bots/{bot_id}/update",
        response_model=BotInstallResponse,
        tags=["bots"],
    )
    def update_bot(bot_id: str, payload: BotUpdateRequest, request: Request):
        manifest = registry(request).get(bot_id)
        current = request.app.state.state_store_factory().get_current(bot_id)
        if current is None:
            return JSONResponse(
                status_code=404,
                content={"detail": f"Bot not installed: {bot_id}"},
            )
        if manifest.release_repository is None:
            return JSONResponse(
                status_code=409,
                content={"detail": "No release_repository configured for this bot"},
            )
        releases = request.app.state.release_client_factory().list_releases(
            manifest.release_repository
        )
        if not any(item["version"] == payload.version for item in releases):
            return JSONResponse(
                status_code=404,
                content={"detail": f"Published stable release not found: {payload.version}"},
            )
        target_manifest = manifest.model_copy(
            update={
                "version": payload.version,
                "image": f"ghcr.io/vzsca/{bot_id}:{payload.version}",
            }
        )
        result = deployment_service(request).update(target_manifest, payload.environment)
        return BotInstallResponse(**result)
    @app.post(
        "/api/v1/bots/{bot_id}/rollback",
        response_model=BotInstallResponse,
        tags=["bots"],
    )
    def rollback_bot(bot_id: str, request: Request):
        result = deployment_service(request).rollback(bot_id)
        return BotInstallResponse(**result)

    @app.get(
        "/api/v1/bots/{bot_id}/deployment",
        response_model=DeploymentSnapshot,
        tags=["bots"],
    )
    def get_bot_deployment(bot_id: str, request: Request) -> DeploymentSnapshot:
        registry(request).get(bot_id)
        deployment = request.app.state.state_store_factory().get_current(bot_id)
        if deployment is None:
            return JSONResponse(status_code=404, content={"detail": "Bot has no deployment"})
        return DeploymentSnapshot(**deployment)

    @app.get(
        "/api/v1/bots/{bot_id}/history",
        response_model=list[DeploymentHistoryEntry],
        tags=["bots"],
    )
    def get_bot_history(
        bot_id: str,
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> list[DeploymentHistoryEntry]:
        registry(request).get(bot_id)
        entries = request.app.state.state_store_factory().list_history(bot_id, limit)
        return [DeploymentHistoryEntry(**entry) for entry in entries]

    @app.get("/api/v1/bots/{bot_id}", response_model=BotManifest, tags=["bots"])
    def get_bot(bot_id: str, request: Request) -> BotManifest:
        return registry(request).get(bot_id)

    @app.get("/api/v1/containers", response_model=list[ContainerSummary], tags=["containers"])
    def list_containers(request: Request):
        return runtime(request).list_managed()

    @app.post(
        "/api/v1/containers/{container_id}/start",
        response_model=ContainerActionResponse,
        tags=["containers"],
    )
    def start_container(container_id: str, request: Request):
        return mutate_container(request, container_id, "start")

    @app.post(
        "/api/v1/containers/{container_id}/stop",
        response_model=ContainerActionResponse,
        tags=["containers"],
    )
    def stop_container(container_id: str, request: Request):
        return mutate_container(request, container_id, "stop")

    @app.post(
        "/api/v1/containers/{container_id}/restart",
        response_model=ContainerActionResponse,
        tags=["containers"],
    )
    def restart_container(container_id: str, request: Request):
        return mutate_container(request, container_id, "restart")

    @app.get(
        "/api/v1/containers/{container_id}/logs",
        response_model=ContainerLogsResponse,
        tags=["containers"],
    )
    def container_logs(
        container_id: str,
        request: Request,
        tail: Annotated[int, Query(ge=1, le=1000)] = 200,
    ):
        return runtime(request).logs(container_id, tail=tail)

    return app
