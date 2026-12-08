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
    RepositoryNotFound,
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
        Regex::new(r"^v?(0|[1-9]\\d*)\\.(0|[1-9]\\d*)\\.(0|[1-9]\\d*)(?:-([0-9A-Za-z.-]+))?$")
            .expect("constant release tag regex")
    });
    if !pattern.is_match(tag) {
        return None;
    }
    let version = tag.strip_prefix('v').unwrap_or(tag);
    Version::parse(version).ok()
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
        let parsed = reqwest::Url::parse(&api_base).map_err(|_| ReleaseError::InvalidApiBase)?;
        let loopback_http = parsed.scheme() == "http"
            && parsed.host_str().is_some_and(|host| {
                host == "localhost" || host == "127.0.0.1" || host == "[::1]"
            });
        if parsed.scheme() != "https" && !loopback_http {
            return Err(ReleaseError::InvalidApiBase);
        }
        let api_base = api_base.trim_end_matches('/').to_owned();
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
            return Err(ReleaseError::RepositoryNotFound);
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
            releases.push((parsed_version, ReleaseInfo {
                tag: tag.clone(),
                version: version.clone(),
                name: item.name.filter(|name| !name.is_empty()).unwrap_or(tag),
                body: item.body.unwrap_or_default(),
                prerelease: item.prerelease,
                published_at: item.published_at,
                html_url: item.html_url,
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
    use super::parse_release_version;

    #[test]
    fn release_tags_match_python_semver_format() {
        for valid in ["1.2.3", "v1.2.3", "1.2.3-rc.1", "v0.0.1-alpha"] {
            assert!(parse_release_version(valid).is_some(), "{valid}");
        }
        for invalid in ["v01.2.3", "1.02.3", "1.2.03", "1.2.3+build.7", "v1", "latest"] {
            assert!(parse_release_version(invalid).is_none(), "{invalid}");
        }
    }
}
