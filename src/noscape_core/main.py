"""CLI entry point for the Noscape Core API."""

from __future__ import annotations

import uvicorn

from noscape_core.api import create_app
from noscape_core.config import Settings


def run() -> None:
    settings = Settings.from_env()
    uvicorn.run(
        create_app(),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
    )


app = create_app()

if __name__ == "__main__":
    run()
