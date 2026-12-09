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
    "html_url",
    [
        "http://github.com/vzsca/sample-bot/releases/tag/v1.2.3",
        "https://evil.example/vzsca/sample-bot/releases/tag/v1.2.3",
        "https://github.com.evil.example/vzsca/sample-bot/releases/tag/v1.2.3",
        "https://github.com/vzsca/other/releases/tag/v1.2.3",
        "https://user@github.com/vzsca/sample-bot/releases/tag/v1.2.3",
        "https://github.com/vzsca/sample-bot/releases/tag/v1.2.3?redirect=evil",
    ],
)
def test_release_client_discards_untrusted_release_urls(monkeypatch, html_url):
    payload = [
        {
            "tag_name": "v1.2.3",
            "draft": False,
            "prerelease": False,
            "html_url": html_url,
        }
    ]
    monkeypatch.setattr(
        "noscape_core.releases.urlopen", lambda *_args, **_kwargs: FakeResponse(payload)
    )

    releases = GitHubReleaseClient().list_releases("vzsca/sample-bot")

    assert len(releases) == 1
    assert releases[0]["html_url"] is None


def test_release_client_keeps_canonical_github_release_url(monkeypatch):
    expected = "https://github.com/vzsca/sample-bot/releases/tag/v1.2.3"
    payload = [
        {
            "tag_name": "v1.2.3",
            "draft": False,
            "prerelease": False,
            "html_url": expected,
        }
    ]
    monkeypatch.setattr(
        "noscape_core.releases.urlopen", lambda *_args, **_kwargs: FakeResponse(payload)
    )

    releases = GitHubReleaseClient().list_releases("vzsca/sample-bot")

    assert releases[0]["html_url"] == expected


@pytest.mark.parametrize(
    "tag",
    [
        "v1.2.3-",
        "v1.2.3-.alpha",
        "v1.2.3-alpha.",
        "v1.2.3-alpha..beta",
        "v1.2.3-01",
        "v1.2.3-rc.001",
        "v01.2.3",
    ],
)
def test_release_client_ignores_invalid_semver_tags(monkeypatch, tag):
    payload = [
        {"tag_name": tag, "draft": False, "prerelease": False},
        {
            "tag_name": "v1.2.3-rc.1",
            "draft": False,
            "prerelease": True,
        },
    ]
    monkeypatch.setattr(
        "noscape_core.releases.urlopen", lambda *_args, **_kwargs: FakeResponse(payload)
    )

    releases = GitHubReleaseClient().list_releases(
        "vzsca/sample-bot", include_prereleases=True
    )

    assert [item["tag"] for item in releases] == ["v1.2.3-rc.1"]


@pytest.mark.parametrize(
    "api_base",
    [
        "https://api.github.com",
        "http://127.0.0.1:12345",
        "http://localhost:12345",
        "http://[::1]:12345",
    ],
)
def test_release_client_accepts_official_or_loopback_api_base(api_base):
    client = GitHubReleaseClient(api_base=api_base)
    assert client.api_base == api_base


@pytest.mark.parametrize(
    "api_base",
    [
        "https://example.com",
        "https://api.github.com.evil.example",
        "http://example.com",
        "http://127.0.0.1.evil.example",
        "https://user@api.github.com",
        "https://api.github.com:8443",
        "https://api.github.com/other",
        "https://api.github.com/?redirect=example.com",
        "https://api.github.com/#fragment",
        "http://127.0.0.1:invalid",
    ],
)
def test_release_client_rejects_untrusted_api_base(api_base):
    with pytest.raises(ReleaseProviderError, match="API base"):
        GitHubReleaseClient(api_base=api_base)


def test_release_client_uses_loopback_api_base_for_local_fixture(monkeypatch):
    payload = [{"tag_name": "v1.2.3", "draft": False, "prerelease": False}]
    requests = []

    def fake_urlopen(request, **_kwargs):
        requests.append(request.full_url)
        return FakeResponse(payload)

    monkeypatch.setattr("noscape_core.releases.urlopen", fake_urlopen)
    client = GitHubReleaseClient(api_base="http://127.0.0.1:12345")

    releases = client.list_releases("vzsca/sample-bot")

    assert [item["version"] for item in releases] == ["1.2.3"]
    assert requests == [
        "http://127.0.0.1:12345/repos/vzsca/sample-bot/releases?per_page=100"
    ]
