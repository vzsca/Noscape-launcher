import json

import pytest

from noscape_core.registry import ManifestNotFound, ManifestRegistry, ManifestRegistryError


def manifest_data(bot_id="sample-bot"):
    return {
        "bot_id": bot_id,
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": f"ghcr.io/vzsca/{bot_id}:1.2.3",
    }


def test_missing_manifest_directory_is_an_empty_catalogue(tmp_path):
    registry = ManifestRegistry(tmp_path / "missing")

    assert registry.list() == []


def test_registry_loads_and_finds_manifests(tmp_path):
    (tmp_path / "sample.json").write_text(
        json.dumps(manifest_data()), encoding="utf-8"
    )
    registry = ManifestRegistry(tmp_path)

    assert registry.list()[0].bot_id == "sample-bot"
    assert registry.get("sample-bot").version == "1.2.3"


def test_registry_rejects_duplicate_bot_ids(tmp_path):
    payload = json.dumps(manifest_data())
    (tmp_path / "one.json").write_text(payload, encoding="utf-8")
    (tmp_path / "two.json").write_text(payload, encoding="utf-8")

    with pytest.raises(ManifestRegistryError, match="Duplicate bot ID"):
        ManifestRegistry(tmp_path).list()


def test_registry_rejects_invalid_json(tmp_path):
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")

    with pytest.raises(ManifestRegistryError, match="Invalid bot manifest"):
        ManifestRegistry(tmp_path).list()


def test_registry_reports_unknown_bot_id(tmp_path):
    with pytest.raises(ManifestNotFound):
        ManifestRegistry(tmp_path).get("missing-bot")
