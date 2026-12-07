"""Environment-backed settings for the Noscape Core API."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 8765
    log_level: str = "info"

    @classmethod
    def from_env(cls) -> "Settings":
        host = os.getenv("NOSCAPE_HOST", "127.0.0.1").strip().lower()
        try:
            port = int(os.getenv("NOSCAPE_PORT", "8765"))
        except ValueError as exc:
            raise ValueError("NOSCAPE_PORT must be an integer") from exc

        if not 1 <= port <= 65535:
            raise ValueError("NOSCAPE_PORT must be between 1 and 65535")
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError(
                "NOSCAPE_HOST must be loopback-only until API authentication is implemented"
            )

        return cls(
            host=host,
            port=port,
            log_level=os.getenv("NOSCAPE_LOG_LEVEL", "info").lower(),
        )
