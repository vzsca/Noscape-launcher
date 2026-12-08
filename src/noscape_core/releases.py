"""Trusted GitHub Releases discovery for Noscape-managed bots."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

_REPOSITORY_PATTERN = re.compile(r"^vzsca/[A-Za-z0-9._-]{1,100}$")
_TAG_PATTERN = re.compile(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?$")


class ReleaseProviderError(RuntimeError):
    """GitHub Releases could not be queried or returned invalid data."""


class ReleaseRepositoryNotFound(ReleaseProviderError):
    """The configured GitHub repository does not exist or is inaccessible."""


def _version_key(version: str) -> tuple[Any, ...]:
    match = _TAG_PATTERN.fullmatch(version)
    if match is None:
        raise ValueError("Invalid semantic version")
    major, minor, patch, prerelease = match.groups()
    if prerelease is None:
        return int(major), int(minor), int(patch), 1, ()
    parts = prerelease.split(".")
    if any(
        not part or (part.isdigit() and len(part) > 1 and part.startswith("0"))
        for part in parts
    ):
        raise ValueError("Invalid semantic version")
    identifiers = tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in parts
    )
    return int(major), int(minor), int(patch), 0, identifiers


class GitHubReleaseClient:
    """Read published releases from an explicitly allowlisted vzsca repository."""

    def __init__(self, timeout: float = 8.0) -> None:
        self.timeout = timeout

    def list_releases(
        self, repository: str, *, include_prereleases: bool = False
    ) -> list[dict[str, Any]]:
        if not _REPOSITORY_PATTERN.fullmatch(repository):
            raise ReleaseProviderError("Release repository must be in the vzsca namespace")

        request = Request(
            f"https://api.github.com/repos/{repository}/releases?per_page=100",
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "Noscape-Launcher",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code == 404:
                raise ReleaseRepositoryNotFound(
                    f"GitHub release repository is unavailable: {repository}"
                ) from exc
            raise ReleaseProviderError(
                f"GitHub Releases request failed with HTTP {exc.code}"
            ) from exc
        except (URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ReleaseProviderError("Unable to retrieve GitHub Releases") from exc

        if not isinstance(payload, list):
            raise ReleaseProviderError("GitHub returned an invalid Releases response")

        releases: list[dict[str, Any]] = []
        for item in payload:
            if not isinstance(item, dict) or item.get("draft") is True:
                continue
            prerelease = item.get("prerelease") is True
            if prerelease and not include_prereleases:
                continue
            tag = item.get("tag_name")
            if not isinstance(tag, str) or not _TAG_PATTERN.fullmatch(tag):
                continue
            version = tag[1:] if tag.startswith("v") else tag
            try:
                _version_key(version)
            except ValueError:
                continue
            releases.append(
                {
                    "tag": tag,
                    "version": version,
                    "name": item.get("name") or tag,
                    "body": item.get("body") or "",
                    "prerelease": prerelease,
                    "published_at": item.get("published_at"),
                    "html_url": item.get("html_url"),
                }
            )

        releases.sort(key=lambda release: _version_key(release["version"]), reverse=True)
        return releases
