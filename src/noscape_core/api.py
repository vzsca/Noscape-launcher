"""FastAPI application factory and versioned Core API."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from noscape_core import __version__
from noscape_core.docker_runtime import (
    ContainerNotFound,
    ContainerNotManaged,
    DockerOperationFailed,
    DockerRuntime,
    DockerUnavailable,
)
from noscape_core.manifest import BotManifest
from noscape_core.registry import ManifestNotFound, ManifestRegistry, ManifestRegistryError
from noscape_core.schemas import (
    ContainerActionResponse,
    ContainerLogsResponse,
    ContainerSummary,
    HealthResponse,
)


def create_app(
    runtime_factory: Callable[[], DockerRuntime] = DockerRuntime,
    registry_factory: Callable[[], ManifestRegistry] = ManifestRegistry,
) -> FastAPI:
    app = FastAPI(
        title="Noscape Launcher Core",
        version=__version__,
        summary="Local control API for Noscape-managed Docker containers.",
    )
    app.state.runtime_factory = runtime_factory
    app.state.registry_factory = registry_factory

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

    @app.get("/api/v1/bots", response_model=list[BotManifest], tags=["bots"])
    def list_bots(request: Request) -> list[BotManifest]:
        return registry(request).list()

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
        return runtime(request).start(container_id)

    @app.post(
        "/api/v1/containers/{container_id}/stop",
        response_model=ContainerActionResponse,
        tags=["containers"],
    )
    def stop_container(container_id: str, request: Request):
        return runtime(request).stop(container_id)

    @app.post(
        "/api/v1/containers/{container_id}/restart",
        response_model=ContainerActionResponse,
        tags=["containers"],
    )
    def restart_container(container_id: str, request: Request):
        return runtime(request).restart(container_id)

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
