import pytest
from pydantic import ValidationError

from noscape_core.manifest import BotManifest, BotVolume


def valid_manifest(**overrides):
    data = {
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
    }
    data.update(overrides)
    return data


def test_manifest_accepts_a_pinned_ghcr_image():
    manifest = BotManifest.model_validate(valid_manifest())

    assert manifest.image == "ghcr.io/vzsca/sample-bot:1.2.3"
    assert manifest.manifest_version == 1


@pytest.mark.parametrize(
    "version",
    [
        "01.2.3",
        "1.02.3",
        "1.2.03",
        "1.2.3-",
        "1.2.3-alpha..beta",
        "1.2.3-alpha.",
        "1.2.3-01",
        "1.2.3-rc.001",
    ],
)
def test_manifest_rejects_invalid_semver_versions(version):
    data = valid_manifest(
        version=version,
        image=f"ghcr.io/vzsca/sample-bot:{version}",
    )

    with pytest.raises(ValidationError):
        BotManifest.model_validate(data)


def test_manifest_accepts_valid_semver_prerelease():
    version = "1.2.3-rc.1"
    manifest = BotManifest.model_validate(
        valid_manifest(version=version, image=f"ghcr.io/vzsca/sample-bot:{version}")
    )

    assert manifest.version == version


def test_manifest_rejects_an_image_outside_the_owned_namespace():
    data = valid_manifest(image="docker.io/example/sample-bot:1.2.3")

    with pytest.raises(ValidationError):
        BotManifest.model_validate(data)


def test_manifest_requires_image_to_match_id_and_version():
    data = valid_manifest(image="ghcr.io/vzsca/sample-bot:latest")

    with pytest.raises(ValidationError):
        BotManifest.model_validate(data)


def test_manifest_rejects_duplicate_environment_names():
    data = valid_manifest(
        environment=[
            {"name": "DISCORD_TOKEN", "secret": True},
            {"name": "DISCORD_TOKEN", "secret": True},
        ]
    )

    with pytest.raises(ValidationError):
        BotManifest.model_validate(data)


def test_secret_environment_variable_cannot_have_a_default():
    data = valid_manifest(
        environment=[{"name": "DISCORD_TOKEN", "secret": True, "default": "not-a-secret"}]
    )

    with pytest.raises(ValidationError):
        BotManifest.model_validate(data)


@pytest.mark.parametrize(
    "target",
    [
        "/",
        "/var/run/docker.sock",
        "/etc/config",
        "/data/../secrets",
        "/data/./secrets",
        "/data//secrets",
        "/data/",
        r"/data\\secrets",
    ],
)
def test_volume_target_rejects_host_sensitive_paths_traversal_and_noncanonical_paths(target):
    with pytest.raises(ValidationError):
        BotVolume(name="data", target=target)


def test_volume_target_accepts_a_normal_container_path():
    volume = BotVolume(name="data", target="/data")

    assert volume.target == "/data"


def test_manifest_accepts_optional_docker_healthcheck_policy():
    manifest = BotManifest.model_validate(
        valid_manifest(
            healthcheck={
                "startup_timeout_seconds": 90,
                "poll_interval_seconds": 1.5,
            }
        )
    )

    assert manifest.healthcheck.startup_timeout_seconds == 90
    assert manifest.healthcheck.poll_interval_seconds == 1.5


def test_manifest_rejects_unreasonable_healthcheck_timeouts():
    data = valid_manifest(healthcheck={"startup_timeout_seconds": 900})

    with pytest.raises(ValidationError):
        BotManifest.model_validate(data)


def test_manifest_can_list_a_bot_while_its_release_is_pending():
    manifest = BotManifest.model_validate(
        valid_manifest(installable=False, availability_note="Image release pending")
    )

    assert manifest.installable is False
    assert manifest.availability_note == "Image release pending"


def test_non_installable_manifest_requires_availability_note():
    with pytest.raises(ValidationError):
        BotManifest.model_validate(valid_manifest(installable=False))
