"""Stable API response models. These are the first version of the launcher contract."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class HealthResponse(BaseModel):
    status: str
    version: str
    docker: str


class ContainerSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    image: str
    status: str
    state: str
    created: str | None = None


class ContainerActionResponse(BaseModel):
    id: str
    name: str
    state: str
    action: str


class ContainerLogsResponse(BaseModel):
    id: str
    name: str
    lines: list[str] = Field(default_factory=list)


class BotInstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environment: dict[str, str] = Field(default_factory=dict)


class BotInstallResponse(BaseModel):
    bot_id: str
    container_id: str
    name: str
    version: str
    image_digest: str
    state: str


class BotUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(pattern=r"^\\d+\\.\\d+\\.\\d+(?:-[0-9A-Za-z.-]+)?$")
    environment: dict[str, str] = Field(default_factory=dict)
