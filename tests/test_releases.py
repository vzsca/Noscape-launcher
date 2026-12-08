import json
from urllib.error import HTTPError

import pytest

from noscape_core.releases import (
    GitHubReleaseClient,
    ReleaseProviderError,
    ReleaseRepositoryNotFound,
    _version_key,
)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self):
        return json.dumps(self.payload).encode()


def test_release_client_filters_drafts_prereleases_and_sorts(monkeypatch):
    payload = [
        {"tag_name": "v1.1.0", "draft": False, "prerelease": False},
        {"tag_name": "v2.0.0-rc.1", "draft": False, "prerelease": True},
        {"tag_name": "v1.10.0", "draft": False, "prerelease": False},
        {"tag_name": "v9.0.0", "draft": True, "prerelease": False},
        {"tag_name": "not-a-version", "draft": False, "prerelease": False},
    ]
    monkeypatch.setattr(
        "noscape_core.releases.urlopen", lambda *_args, **_kwargs: FakeResponse(payload)
    )

    releases = GitHubReleaseClient().list_releases("vzsca/sample-bot")

    assert [item["version"] for item in releases] == ["1.10.0", "1.1.0"]


def test_release_client_can_include_prereleases(monkeypatch):
    payload = [
        {"tag_name": "v1.2.0", "draft": False, "prerelease": False},
        {"tag_name": "v1.3.0-beta.1", "draft": False, "prerelease": True},
    ]
    monkeypatch.setattr(
        "noscape_core.releases.urlopen", lambda *_args, **_kwargs: FakeResponse(payload)
    )

    releases = GitHubReleaseClient().list_releases(
        "vzsca/sample-bot", include_prereleases=True
    )

    assert [item["version"] for item in releases] == ["1.3.0-beta.1", "1.2.0"]


@pytest.mark.parametrize("repository", ["someone/bot", "vzsca/../other", "vzsca/bot?x=1"])
def test_release_client_rejects_untrusted_repository_before_network(repository):
    with pytest.raises(ReleaseProviderError, match="vzsca namespace"):
        GitHubReleaseClient().list_releases(repository)


def test_release_client_maps_not_found(monkeypatch):
    def fail(*_args, **_kwargs):
        raise HTTPError("url", 404, "not found", {}, None)

    monkeypatch.setattr("noscape_core.releases.urlopen", fail)

    with pytest.raises(ReleaseRepositoryNotFound):
        GitHubReleaseClient().list_releases("vzsca/missing")


def test_release_client_maps_provider_errors(monkeypatch):
    def fail(*_args, **_kwargs):
        raise HTTPError("url", 403, "rate limited", {}, None)

    monkeypatch.setattr("noscape_core.releases.urlopen", fail)

    with pytest.raises(ReleaseProviderError, match="HTTP 403"):
        GitHubReleaseClient().list_releases("vzsca/sample-bot")


def test_semver_prerelease_precedes_stable_release():
    assert _version_key("1.2.3-rc.1") < _version_key("1.2.3")
    assert _version_key("1.2.3-beta.2") < _version_key("1.2.3-beta.10")

@pytest.mark.parametrize(
    "version",
    ["1.2.3-01", "1.2.3-alpha..1", "1.2.3-.alpha", "1.2.3-alpha."],
)
def test_semver_rejects_noncanonical_prerelease_identifiers(version):
    with pytest.raises(ValueError, match="Invalid semantic version"):
        _version_key(version)


def test_release_client_skips_noncanonical_prerelease_tags(monkeypatch):
    payload = [
        {"tag_name": "v1.2.3-01", "draft": False, "prerelease": True},
        {"tag_name": "v1.2.3-alpha.1", "draft": False, "prerelease": True},
    ]
    monkeypatch.setattr(
        "noscape_core.releases.urlopen", lambda *_args, **_kwargs: FakeResponse(payload)
    )

    releases = GitHubReleaseClient().list_releases(
        "vzsca/sample-bot", include_prereleases=True
    )

    assert [item["version"] for item in releases] == ["1.2.3-alpha.1"]
