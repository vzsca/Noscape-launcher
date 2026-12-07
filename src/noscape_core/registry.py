"""Local JSON manifest registry."""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import ValidationError

from noscape_core.manifest import BotManifest


class ManifestRegistryError(RuntimeError):
    """The local bot catalogue cannot be read safely."""


class ManifestNotFound(LookupError):
    """No manifest exists for the requested bot ID."""


class ManifestRegistry:
    def __init__(self, directory: Path | str | None = None) -> None:
        configured = directory or os.getenv("NOSCAPE_MANIFEST_DIR", "manifests")
        self.directory = Path(configured)

    def list(self) -> list[BotManifest]:
        if not self.directory.exists():
            return []
        if not self.directory.is_dir():
            raise ManifestRegistryError("Manifest path must be a directory")

        manifests: list[BotManifest] = []
        seen_ids: set[str] = set()
        for path in sorted(self.directory.glob("*.json")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                manifest = BotManifest.model_validate(payload)
            except (OSError, json.JSONDecodeError, ValidationError) as exc:
                raise ManifestRegistryError(f"Invalid bot manifest: {path.name}") from exc

            if manifest.bot_id in seen_ids:
                raise ManifestRegistryError(f"Duplicate bot ID: {manifest.bot_id}")
            seen_ids.add(manifest.bot_id)
            manifests.append(manifest)

        return manifests

    def get(self, bot_id: str) -> BotManifest:
        for manifest in self.list():
            if manifest.bot_id == bot_id:
                return manifest
        raise ManifestNotFound(bot_id)
