use regex::Regex;
use reqwest::{header, Client, StatusCode};
use semver::Version;
use serde::{Deserialize, Serialize};
use std::{sync::OnceLock, time::Duration};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum ReleaseError {
    #[error("Release repository must be in the vzsca namespace")]
    InvalidRepository,
    #[error("GitHub release repository is unavailable")]
    RepositoryNotFound(String),
    #[error("GitHub Releases request failed")]
    Request(#[from] reqwest::Error),
    #[error("GitHub API base URL must use HTTPS or loopback HTTP")]
    InvalidApiBase,
    #[error("GitHub returned an invalid Releases response")]
    InvalidResponse,
}

fn parse_release_version(tag: &str) -> Option<Version> {
    static TAG_PATTERN: OnceLock<Regex> = OnceLock::new();
    let pattern = TAG_PATTERN.get_or_init(|| {
        Regex::new(r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?$")
            .expect("constant release tag regex")
    });
    if !pattern.is_match(tag) {
        return None;
    }
    let version = tag.strip_prefix('v').unwrap_or(tag);
    Version::parse(version).ok()
}

fn trusted_release_url(value: &str, repository: &str, tag: &str) -> bool {
    let Ok(url) = reqwest::Url::parse(value) else {
        return false;
    };
    url.scheme() == "https"
        && url.host_str() == Some("github.com")
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && url.path() == format!("/{repository}/releases/tag/{tag}")
        && url.query().is_none()
        && url.fragment().is_none()
}

#[derive(Debug, Deserialize)]
struct GitHubRelease {
    #[serde(default)]
    draft: bool,
    #[serde(default)]
    prerelease: bool,
    tag_name: Option<String>,
    name: Option<String>,
    body: Option<String>,
    published_at: Option<String>,
    html_url: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct ReleaseInfo {
    pub tag: String,
    pub version: String,
    pub name: String,
    pub body: String,
    pub prerelease: bool,
    pub published_at: Option<String>,
    pub html_url: Option<String>,
    pub image: String,
    pub current: bool,
}

fn validate_api_base(api_base: &str) -> Result<String, ReleaseError> {
    let parsed = reqwest::Url::parse(api_base).map_err(|_| ReleaseError::InvalidApiBase)?;
    let clean_url = parsed.username().is_empty()
        && parsed.password().is_none()
        && parsed.path() == "/"
        && parsed.query().is_none()
        && parsed.fragment().is_none();
    let official_github = parsed.scheme() == "https"
        && parsed.host_str() == Some("api.github.com")
        && parsed.port().is_none();
    let loopback_http = parsed.scheme() == "http"
        && parsed.host_str().is_some_and(|host| {
            host == "localhost" || host == "127.0.0.1" || host == "[::1]"
        });
    if !clean_url || (!official_github && !loopback_http) {
        return Err(ReleaseError::InvalidApiBase);
    }
    Ok(api_base.trim_end_matches('/').to_owned())
}

#[derive(Clone)]
pub struct GitHubReleaseClient {
    client: Client,
    api_base: String,
}

impl GitHubReleaseClient {
    pub fn new() -> Result<Self, ReleaseError> {
        let mut headers = header::HeaderMap::new();
        headers.insert(
            header::ACCEPT,
            header::HeaderValue::from_static("application/vnd.github+json"),
        );
        headers.insert(
            "X-GitHub-Api-Version",
            header::HeaderValue::from_static("2022-11-28"),
        );
        let client = Client::builder()
            .timeout(Duration::from_secs(8))
            .user_agent("Noscape-Launcher")
            .default_headers(headers)
            .build()?;
        let api_base = std::env::var("NOSCAPE_GITHUB_API_BASE")
            .unwrap_or_else(|_| "https://api.github.com".to_owned());
        let api_base = validate_api_base(&api_base)?;
        Ok(Self { client, api_base })
    }

    pub async fn list_releases(
        &self,
        repository: &str,
        bot_id: &str,
        current_version: &str,
        include_prereleases: bool,
    ) -> Result<Vec<ReleaseInfo>, ReleaseError> {
        static REPOSITORY: OnceLock<Regex> = OnceLock::new();
        let repository_pattern = REPOSITORY.get_or_init(|| {
            Regex::new(r"^vzsca/[A-Za-z0-9._-]{1,100}$").expect("constant regex")
        });
        if !repository_pattern.is_match(repository) {
            return Err(ReleaseError::InvalidRepository);
        }

        let url = format!("{}/repos/{repository}/releases?per_page=100", self.api_base);
        let response = self.client.get(url).send().await?;
        if response.status() == StatusCode::NOT_FOUND {
            return Err(ReleaseError::RepositoryNotFound(repository.to_owned()));
        }
        let response = response.error_for_status()?;
        let payload = response.json::<Vec<GitHubRelease>>().await
            .map_err(|_| ReleaseError::InvalidResponse)?;

        let mut releases = Vec::new();
        for item in payload {
            if item.draft || (item.prerelease && !include_prereleases) {
                continue;
            }
            let Some(tag) = item.tag_name else { continue };
            let Some(parsed_version) = parse_release_version(&tag) else { continue };
            let version = tag.strip_prefix('v').unwrap_or(&tag).to_owned();
            let name = item.name.filter(|name| !name.is_empty()).unwrap_or_else(|| tag.clone());
            let html_url = item.html_url
                .filter(|url| trusted_release_url(url, repository, &tag));
            releases.push((parsed_version, ReleaseInfo {
                tag: tag.clone(),
                version: version.clone(),
                name,
                body: item.body.unwrap_or_default(),
                prerelease: item.prerelease,
                published_at: item.published_at,
                html_url,
                image: format!("ghcr.io/vzsca/{bot_id}:{version}"),
                current: version == current_version,
            }));
        }
        releases.sort_by(|left, right| right.0.cmp(&left.0));
        Ok(releases.into_iter().map(|(_, release)| release).collect())
    }
}

#[cfg(test)]
mod tests {
    use super::{parse_release_version, validate_api_base, GitHubReleaseClient, ReleaseError};
    use reqwest::Client;
    use std::{
        io::{Read, Write},
        net::TcpListener,
        thread,
    };

    fn mock_github_api(status: &'static str, body: &'static str) -> (String, thread::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind mock GitHub API");
        let address = listener.local_addr().expect("mock address");
        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().expect("accept request");
            let mut request = [0_u8; 4096];
            let length = stream.read(&mut request).expect("read request");
            let request = String::from_utf8_lossy(&request[..length]).into_owned();
            let response = format!(
                "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            stream.write_all(response.as_bytes()).expect("write response");
            request
        });
        (format!("http://{address}"), handle)
    }

    fn client_for(api_base: String) -> GitHubReleaseClient {
        GitHubReleaseClient {
            client: Client::builder().build().expect("HTTP client"),
            api_base,
        }
    }

    #[test]
    fn api_base_allows_only_github_and_loopback_test_servers() {
        for valid in [
            "https://api.github.com",
            "https://api.github.com/",
            "http://127.0.0.1:12345",
            "http://localhost:12345",
            "http://[::1]:12345",
        ] {
            assert!(validate_api_base(valid).is_ok(), "{valid}");
        }
        for invalid in [
            "https://example.com",
            "https://api.github.com.evil.example",
            "http://example.com",
            "https://user@api.github.com",
            "https://api.github.com:8443",
            "https://api.github.com/other",
            "https://api.github.com/?redirect=example.com",
            "https://api.github.com/#fragment",
        ] {
            assert!(
                matches!(validate_api_base(invalid), Err(ReleaseError::InvalidApiBase)),
                "{invalid}"
            );
        }
    }

    #[test]
    fn release_html_urls_must_match_the_canonical_github_release_page() {
        for trusted in [
            "https://github.com/vzsca/sample-bot/releases/tag/v1.2.3",
        ] {
            assert!(super::trusted_release_url(
                trusted, "vzsca/sample-bot", "v1.2.3"
            ));
        }
        for untrusted in [
            "http://github.com/vzsca/sample-bot/releases/tag/v1.2.3",
            "https://github.com.evil.example/vzsca/sample-bot/releases/tag/v1.2.3",
            "https://user@github.com/vzsca/sample-bot/releases/tag/v1.2.3",
            "https://github.com/vzsca/other/releases/tag/v1.2.3",
            "https://github.com/vzsca/sample-bot/releases/tag/v1.2.3?next=evil",
            "https://github.com/vzsca/sample-bot/releases/tag/v1.2.3#fragment",
        ] {
            assert!(!super::trusted_release_url(
                untrusted, "vzsca/sample-bot", "v1.2.3"
            ), "{untrusted}");
        }
    }

    #[test]
    fn release_tags_match_python_semver_format() {
        for valid in ["1.2.3", "v1.2.3", "1.2.3-rc.1", "v0.0.1-alpha"] {
            assert!(parse_release_version(valid).is_some(), "{valid}");
        }
        for invalid in ["v01.2.3", "1.02.3", "1.2.03", "1.2.3+build.7", "v1", "latest"] {
            assert!(parse_release_version(invalid).is_none(), "{invalid}");
        }
    }

    #[tokio::test]
    async fn release_client_filters_and_sorts_real_http_response() {
        let body = r#"[
            {"tag_name":"v1.1.0","draft":false,"prerelease":false},
            {"tag_name":"v2.0.0-rc.1","draft":false,"prerelease":true},
            {"tag_name":"v1.10.0","draft":false,"prerelease":false},
            {"tag_name":"v9.0.0","draft":true,"prerelease":false},
            {"tag_name":"v8.0.0+build.1","draft":false,"prerelease":false}
        ]"#;
        let (api_base, server) = mock_github_api("200 OK", body);
        let client = client_for(api_base);

        let stable = client
            .list_releases("vzsca/sample-bot", "sample-bot", "1.1.0", false)
            .await
            .expect("stable releases");
        assert_eq!(
            stable.iter().map(|release| release.version.as_str()).collect::<Vec<_>>(),
            ["1.10.0", "1.1.0"]
        );
        assert!(stable[1].current);
        assert_eq!(stable[0].image, "ghcr.io/vzsca/sample-bot:1.10.0");

        let request = server.join().expect("mock server thread");
        assert!(request.starts_with(
            "GET /repos/vzsca/sample-bot/releases?per_page=100 HTTP/1.1"
        ));
    }

    #[tokio::test]
    async fn release_client_maps_not_found_from_real_http_response() {
        let (api_base, server) = mock_github_api("404 Not Found", r#"{"message":"Not Found"}"#);
        let client = client_for(api_base);

        let error = client
            .list_releases("vzsca/missing", "missing", "", false)
            .await
            .expect_err("missing repository");
        assert!(matches!(error, ReleaseError::RepositoryNotFound(ref repository) if repository == "vzsca/missing"));
        server.join().expect("mock server thread");
    }

    #[tokio::test]
    async fn release_client_can_include_prereleases_from_real_http_response() {
        let body = r#"[
            {"tag_name":"v1.2.0","draft":false,"prerelease":false},
            {"tag_name":"v1.3.0-beta.1","draft":false,"prerelease":true},
            {"tag_name":"v1.3.0-beta.10","draft":false,"prerelease":true}
        ]"#;
        let (api_base, server) = mock_github_api("200 OK", body);
        let client = client_for(api_base);

        let releases = client
            .list_releases("vzsca/sample-bot", "sample-bot", "", true)
            .await
            .expect("releases including prereleases");
        assert_eq!(
            releases.iter().map(|release| release.version.as_str()).collect::<Vec<_>>(),
            ["1.3.0-beta.10", "1.3.0-beta.1", "1.2.0"]
        );
        assert!(releases[0].prerelease);
        server.join().expect("mock server thread");
    }

    #[tokio::test]
    async fn release_client_rejects_invalid_json_from_real_http_response() {
        let (api_base, server) = mock_github_api("200 OK", "not-json");
        let client = client_for(api_base);

        let error = client
            .list_releases("vzsca/sample-bot", "sample-bot", "", false)
            .await
            .expect_err("invalid JSON response");
        assert!(matches!(error, ReleaseError::InvalidResponse));
        server.join().expect("mock server thread");
    }

    #[tokio::test]
    async fn release_client_maps_provider_http_errors() {
        for (status, body) in [
            ("403 Forbidden", r#"{"message":"rate limited"}"#),
            ("500 Internal Server Error", r#"{"message":"server error"}"#),
        ] {
            let (api_base, server) = mock_github_api(status, body);
            let client = client_for(api_base);
            let error = client
                .list_releases("vzsca/sample-bot", "sample-bot", "", false)
                .await
                .expect_err("provider error");
            assert!(matches!(error, ReleaseError::Request(_)), "{status}");
            server.join().expect("mock server thread");
        }
    }

    #[tokio::test]
    async fn release_client_rejects_untrusted_repository_before_network() {
        let client = client_for("http://127.0.0.1:1".to_owned());
        let error = client
            .list_releases("attacker/other-repo", "sample-bot", "", false)
            .await
            .expect_err("untrusted repository");
        assert!(matches!(error, ReleaseError::InvalidRepository));
    }

}
