"""Convenience entry point that runs the Core and local UI together."""

from __future__ import annotations

import threading
import time

import uvicorn

from noscape_core.api import create_app
from noscape_core.config import Settings
from noscape_ui.server import run as run_ui


def run() -> None:
    """Start one local Core worker and the loopback browser UI."""
    settings = Settings.from_env()
    config = uvicorn.Config(
        create_app(),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
        workers=1,
    )
    core = uvicorn.Server(config)
    thread = threading.Thread(target=core.run, name="noscape-core", daemon=True)
    thread.start()

    deadline = time.monotonic() + 20
    while not core.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.1)

    if not core.started:
        core.should_exit = True
        thread.join(timeout=5)
        raise RuntimeError("Noscape Core failed to start within 20 seconds")

    try:
        run_ui()
    finally:
        core.should_exit = True
        thread.join(timeout=10)


if __name__ == "__main__":
    run()
