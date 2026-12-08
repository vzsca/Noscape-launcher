"""Deterministic Core API process used by the Playwright UI integration test."""

from __future__ import annotations

import uvicorn

from noscape_core.api import create_app
from noscape_core.config import Settings
from noscape_core.state_store import DeploymentStore


class BrowserSmokeRuntime:
    def ping(self) -> bool:
        return True

    def list_managed(self) -> list[dict]:
        return [{
            "id": "abc123",
            "name": "noscape-sample-bot",
            "image": "ghcr.io/vzsca/sample-bot:1.2.3",
            "status": "Up",
            "state": "running",
            "created": None,
        }]

    def start(self, container_id: str) -> dict:
        return {
            "id": container_id,
            "name": "noscape-sample-bot",
            "state": "running",
            "action": "start",
        }

    def stop(self, container_id: str) -> dict:
        return {
            "id": container_id,
            "name": "noscape-sample-bot",
            "state": "exited",
            "action": "stop",
        }

    def restart(self, container_id: str) -> dict:
        return {
            "id": container_id,
            "name": "noscape-sample-bot",
            "state": "running",
            "action": "restart",
        }

    def logs(self, container_id: str, tail: int = 200) -> dict:
        return {
            "id": container_id,
            "name": "noscape-sample-bot",
            "lines": ["browser smoke fixture"],
        }


def main() -> None:
    settings = Settings.from_env()
    store = DeploymentStore(settings.state_db)
    store.record_deployment(
        bot_id="sample-bot",
        container_id="abc123",
        container_name="noscape-sample-bot",
        version="1.2.3",
        image="ghcr.io/vzsca/sample-bot:1.2.3",
        image_digest="sha256:browser-smoke-fixture",
        volume_names=["noscape-sample-bot-data"],
    )
    uvicorn.run(
        create_app(
            runtime_factory=BrowserSmokeRuntime,
            state_store_factory=lambda: DeploymentStore(settings.state_db),
        ),
        host=settings.host,
        port=settings.port,
        log_level="error",
        access_log=False,
    )


if __name__ == "__main__":
    main()
