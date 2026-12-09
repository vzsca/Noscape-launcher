"""Validated metadata contract for installable Noscape bots."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


_VERSION_PATTERN = (
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9]\d*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*))*))?$"
)
_BOT_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{1,62}$"


class BotEnvironmentVariable(BaseModel):
    """A runtime setting requested by a bot; secret values are never in manifests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")
    required: bool = True
    secret: bool = False
    description: str | None = Field(default=None, max_length=240)
    default: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_secret_default(self) -> BotEnvironmentVariable:
        if self.secret and self.default is not None:
            raise ValueError("Secret environment variables cannot define a default")
        return self


class BotVolume(BaseModel):
    """A named Docker volume mounted inside the bot; host bind mounts are forbidden."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,62}$")
    target: str = Field(min_length=2, max_length=200)
    read_only: bool = False

    @field_validator("target")
    @classmethod
    def validate_target(cls, value: str) -> str:
        forbidden = ("/proc", "/sys", "/dev", "/run", "/var/run", "/etc")
        components = value.split("/")
        if (
            not value.startswith("/")
            or value == "/"
            or "\\" in value
            or any(component in ("", ".", "..") for component in components[1:])
            or any(value == root or value.startswith(f"{root}/") for root in forbidden)
        ):
            raise ValueError("Volume target must be a safe absolute container path")
        return value


class BotHealthcheck(BaseModel):
    """Policy for waiting on the image's Docker HEALTHCHECK after startup."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    startup_timeout_seconds: int = Field(default=60, ge=1, le=600)
    poll_interval_seconds: float = Field(default=2.0, ge=0.1, le=10.0)


class ManifestNotInstallable(ValueError):
    """The bot is listed but its container release is not available yet."""


class BotManifest(BaseModel):
    """The declarative, security-constrained install contract for one bot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_version: Literal[1] = 1
    bot_id: str = Field(pattern=_BOT_ID_PATTERN)
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    version: str = Field(pattern=_VERSION_PATTERN)
    image: str = Field(min_length=1, max_length=255)
    release_repository: str | None = Field(default=None, pattern=r"^vzsca/[A-Za-z0-9._-]{1,100}$")
    min_core_version: str = Field(default="0.1.0", pattern=_VERSION_PATTERN)
    environment: list[BotEnvironmentVariable] = Field(default_factory=list)
    volumes: list[BotVolume] = Field(default_factory=list)
    healthcheck: BotHealthcheck | None = None
    installable: bool = True
    availability_note: str | None = Field(default=None, max_length=240)

    @field_validator("image")
    @classmethod
    def validate_image(cls, value: str) -> str:
        if not value.startswith("ghcr.io/vzsca/") or "@" in value:
            raise ValueError("Bot images must come from the ghcr.io/vzsca namespace")
        return value

    @model_validator(mode="after")
    def validate_manifest(self) -> BotManifest:
        if not self.installable and not self.availability_note:
            raise ValueError("A non-installable bot must explain why it is unavailable")
        if self.installable and self.availability_note is not None:
            raise ValueError("Installable bots cannot define an availability note")

        expected_image = f"ghcr.io/vzsca/{self.bot_id}:{self.version}"
        if self.image != expected_image:
            raise ValueError("Image must match the bot ID and immutable manifest version")

        environment_names = [item.name for item in self.environment]
        if len(environment_names) != len(set(environment_names)):
            raise ValueError("Environment variable names must be unique")

        volume_names = [item.name for item in self.volumes]
        volume_targets = [item.target for item in self.volumes]
        if len(volume_names) != len(set(volume_names)):
            raise ValueError("Volume names must be unique")
        if len(volume_targets) != len(set(volume_targets)):
            raise ValueError("Volume targets must be unique")
        return self
