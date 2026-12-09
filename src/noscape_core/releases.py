"""Trusted GitHub Releases discovery for Noscape-managed bots."""
from __future__ import annotations

import json
import os
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

_REPOSITORY_PATTERN = re.compile(r"^vzsca/[A-Za-z0-9._-]{1,100}$")
_TAG_PATTERN = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9]\d*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*))*))?$"
)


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
    identifiers = tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in prerelease.split(".")
    )
    return int(major), int(minor), int(patch), 0, identifiers


class GitHubReleaseClient:
    """Read published releases from an explicitly allowlisted vzsca repository."""

    def __init__(self, timeout: float = 8.0, api_base: str | None = None) -> None:
        self.timeout = timeout
        self.api_base = self._validate_api_base(
            api_base or os.environ.get("NOSCAPE_GITHUB_API_BASE", "https://api.github.com")
        )

    @staticmethod
    def _validate_api_base(value: str) -> str:
        """Allow GitHub's API or a loopback-only HTTP endpoint for local tests."""
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError as exc:
            raise ReleaseProviderError("Invalid GitHub API base URL") from exc

        clean_url = (
            parsed.username is None
            and parsed.password is None
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
        )
        official_github = (
            parsed.scheme == "https"
            and parsed.hostname == "api.github.com"
            and port is None
        )
        loopback_http = parsed.scheme == "http" and parsed.hostname in {
            "localhost", "127.0.0.1", "::1"
        }
        if not clean_url or not (official_github or loopback_http):
            raise ReleaseProviderError("GitHub API base must use HTTPS or loopback HTTP")
        return value.rstrip("/")

    def list_releases(
        self, repository: str, *, include_prereleases: bool = False
    ) -> list[dict[str, Any]]:
        if not _REPOSITORY_PATTERN.fullmatch(repository):
            raise ReleaseProviderError("Release repository must be in the vzsca namespace")

        request = Request(
            f"{self.api_base}/repos/{repository}/releases?per_page=100",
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
            html_url = item.get("html_url")
            expected_path = f"/{repository}/releases/tag/{tag}"
            try:
                parsed_url = urlsplit(html_url) if isinstance(html_url, str) else None
                if (
                    parsed_url is None
                    or parsed_url.scheme != "https"
                    or parsed_url.netloc != "github.com"
                    or parsed_url.path != expected_path
                    or parsed_url.username is not None
                    or parsed_url.password is not None
                    or parsed_url.query
                    or parsed_url.fragment
                ):
                    html_url = None
            except ValueError:
                html_url = None

            releases.append(
                {
                    "tag": tag,
                    "version": version,
                    "name": item.get("name") or tag,
                    "body": item.get("body") or "",
                    "prerelease": prerelease,
                    "published_at": item.get("published_at"),
                    "html_url": html_url,
                }
            )

        releases.sort(key=lambda release: _version_key(release["version"]), reverse=True)
        return releases
