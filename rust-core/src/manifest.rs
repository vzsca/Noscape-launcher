use regex::Regex;
use serde::{Deserialize, Serialize};
use std::sync::OnceLock;
use thiserror::Error;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotEnvironmentVariable {
    pub name: String,
    #[serde(default = "default_true")]
    pub required: bool,
    #[serde(default)]
    pub secret: bool,
    pub description: Option<String>,
    pub default: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotVolume {
    pub name: String,
    pub target: String,
    #[serde(default)]
    pub read_only: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotHealthcheck {
    #[serde(default = "default_startup_timeout")]
    pub startup_timeout_seconds: u64,
    #[serde(default = "default_poll_interval")]
    pub poll_interval_seconds: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BotManifest {
    #[serde(default = "manifest_version")]
    pub manifest_version: u8,
    pub bot_id: String,
    pub name: String,
    pub description: Option<String>,
    pub version: String,
    pub image: String,
    pub release_repository: Option<String>,
    #[serde(default = "default_core_version")]
    pub min_core_version: String,
    #[serde(default)]
    pub environment: Vec<BotEnvironmentVariable>,
    #[serde(default)]
    pub volumes: Vec<BotVolume>,
    pub healthcheck: Option<BotHealthcheck>,
    #[serde(default = "default_true")]
    pub installable: bool,
    pub availability_note: Option<String>,
}

#[derive(Debug, Error, PartialEq, Eq)]
pub enum ManifestError {
    #[error("Invalid manifest version")] ManifestVersion,
    #[error("Invalid bot ID")] BotId,
    #[error("Invalid bot name")] Name,
    #[error("Invalid bot description")] Description,
    #[error("Invalid availability note")] AvailabilityNote,
    #[error("Invalid semantic version")] SemanticVersion,
    #[error("Bot image must match the bot ID and version")] ImageReference,
    #[error("Invalid release repository")] ReleaseRepository,
    #[error("A non-installable bot must explain why it is unavailable")] MissingAvailabilityNote,
    #[error("Installable bots cannot define an availability note")] UnexpectedAvailabilityNote,
    #[error("Secret environment variables cannot define a default")] SecretDefault,
    #[error("Invalid or duplicate environment variable name")] EnvironmentName,
    #[error("Invalid or duplicate volume name or target")] Volume,
    #[error("Volume target must be a safe absolute container path")] UnsafeVolumeTarget,
    #[error("Invalid healthcheck bounds")] Healthcheck,
}

fn default_true() -> bool { true }
fn manifest_version() -> u8 { 1 }
fn default_startup_timeout() -> u64 { 60 }
fn default_poll_interval() -> f64 { 2.0 }
fn default_core_version() -> String { "0.1.0".into() }
fn char_count(value: &str) -> usize { value.chars().count() }

impl BotManifest {
    pub fn validate(&self) -> Result<(), ManifestError> {
        static BOT_ID: OnceLock<Regex> = OnceLock::new();
        static ENV_NAME: OnceLock<Regex> = OnceLock::new();
        static VOLUME_NAME: OnceLock<Regex> = OnceLock::new();
        static REPOSITORY: OnceLock<Regex> = OnceLock::new();
        let bot_id = BOT_ID.get_or_init(|| Regex::new(r"^[a-z0-9][a-z0-9-]{1,62}$").expect("constant regex"));
        let env_name = ENV_NAME.get_or_init(|| Regex::new(r"^[A-Z][A-Z0-9_]{0,63}$").expect("constant regex"));
        let volume_name = VOLUME_NAME.get_or_init(|| Regex::new(r"^[a-z][a-z0-9-]{0,62}$").expect("constant regex"));
        let repository = REPOSITORY.get_or_init(|| Regex::new(r"^vzsca/[A-Za-z0-9._-]{1,100}$").expect("constant regex"));

        if self.manifest_version != 1 { return Err(ManifestError::ManifestVersion); }
        if !bot_id.is_match(&self.bot_id) { return Err(ManifestError::BotId); }
        if self.name.is_empty() || char_count(&self.name) > 80 { return Err(ManifestError::Name); }
        if self.description.as_ref().is_some_and(|value| char_count(value) > 500) {
            return Err(ManifestError::Description);
        }
        if self.availability_note.as_ref().is_some_and(|value| char_count(value) > 240) {
            return Err(ManifestError::AvailabilityNote);
        }
        static VERSION: OnceLock<Regex> = OnceLock::new();
        let version = VERSION.get_or_init(|| {
            Regex::new(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$").expect("constant regex")
        });
        if !version.is_match(&self.version)
            || !version.is_match(&self.min_core_version)
            || semver::Version::parse(&self.version).is_err()
            || semver::Version::parse(&self.min_core_version).is_err()
        {
            return Err(ManifestError::SemanticVersion);
        }
        if char_count(&self.image) > 255 || self.image != format!("ghcr.io/vzsca/{}:{}", self.bot_id, self.version) {
            return Err(ManifestError::ImageReference);
        }
        if self.release_repository.as_ref().is_some_and(|value| !repository.is_match(value)) {
            return Err(ManifestError::ReleaseRepository);
        }
        if !self.installable && self.availability_note.as_deref().unwrap_or("").is_empty() {
            return Err(ManifestError::MissingAvailabilityNote);
        }
        if self.installable && self.availability_note.is_some() {
            return Err(ManifestError::UnexpectedAvailabilityNote);
        }

        let mut env_names = std::collections::HashSet::new();
        for item in &self.environment {
            if !env_name.is_match(&item.name) || !env_names.insert(&item.name) {
                return Err(ManifestError::EnvironmentName);
            }
            if item.secret && item.default.is_some() { return Err(ManifestError::SecretDefault); }
            if item.description.as_ref().is_some_and(|s| char_count(s) > 240)
                || item.default.as_ref().is_some_and(|s| char_count(s) > 500) {
                return Err(ManifestError::EnvironmentName);
            }
        }

        let mut volume_names = std::collections::HashSet::new();
        let mut volume_targets = std::collections::HashSet::new();
        for volume in &self.volumes {
            if !volume_name.is_match(&volume.name)
                || !volume_names.insert(&volume.name)
                || !volume_targets.insert(&volume.target) {
                return Err(ManifestError::Volume);
            }
            if char_count(&volume.target) > 200 || !safe_volume_target(&volume.target) {
                return Err(ManifestError::UnsafeVolumeTarget);
            }
        }
        if let Some(check) = &self.healthcheck {
            if !(1..=600).contains(&check.startup_timeout_seconds)
                || !(0.1..=10.0).contains(&check.poll_interval_seconds)
                || !check.poll_interval_seconds.is_finite() {
                return Err(ManifestError::Healthcheck);
            }
        }
        Ok(())
    }
}

fn safe_volume_target(value: &str) -> bool {
    if !value.starts_with('/') || value == "/" || value.contains('\\') { return false; }
    let components: Vec<&str> = value.split('/').collect();
    // Require canonical path components so Docker cannot interpret multiple
    // textual targets as the same mount location.
    if components.iter().skip(1).any(|component| component.is_empty() || *component == "." || *component == "..") {
        return false;
    }
    let forbidden = ["/proc", "/sys", "/dev", "/run", "/var/run", "/etc"];
    !forbidden.iter().any(|root| value == *root || value.starts_with(&format!("{root}/")))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> BotManifest {
        BotManifest {
            manifest_version: 1, bot_id: "sample-bot".into(), name: "Sample".into(),
            description: None, version: "1.2.3".into(),
            image: "ghcr.io/vzsca/sample-bot:1.2.3".into(),
            release_repository: Some("vzsca/sample-bot".into()), min_core_version: "0.1.0".into(),
            environment: vec![], volumes: vec![], healthcheck: None,
            installable: true, availability_note: None,
        }
    }
    #[test]
    fn accepts_valid_manifest() { assert!(sample().validate().is_ok()); }
    #[test]
    fn rejects_non_semver_numeric_components() {
        let mut value = sample();
        value.min_core_version = "01.2.3".into();
        assert_eq!(value.validate(), Err(ManifestError::SemanticVersion));
        value = sample();
        value.version = "1.02.3".into();
        value.image = "ghcr.io/vzsca/sample-bot:1.02.3".into();
        assert_eq!(value.validate(), Err(ManifestError::SemanticVersion));
    }

    #[test]
    fn rejects_image_mismatch() {
        let mut value = sample();
        value.image = "docker.io/untrusted/image:latest".into();
        assert_eq!(value.validate(), Err(ManifestError::ImageReference));
    }
    #[test]
    fn enforces_python_manifest_field_length_limits() {
        let mut value = sample();
        value.name = "x".repeat(81);
        assert_eq!(value.validate(), Err(ManifestError::Name));

        value = sample();
        value.description = Some("x".repeat(501));
        assert_eq!(value.validate(), Err(ManifestError::Description));

        value = sample();
        value.availability_note = Some("x".repeat(241));
        assert_eq!(value.validate(), Err(ManifestError::AvailabilityNote));
        value.installable = false;
        assert_eq!(value.validate(), Err(ManifestError::AvailabilityNote));

        value = sample();
        value.availability_note = Some("Temporarily unavailable".into());
        assert_eq!(value.validate(), Err(ManifestError::UnexpectedAvailabilityNote));

        value = sample();
        value.volumes.push(BotVolume {
            name: "data".into(),
            target: format!("/{}", "x".repeat(200)),
            read_only: false,
        });
        assert_eq!(value.validate(), Err(ManifestError::UnsafeVolumeTarget));
    }

    #[test]
    fn matches_python_character_counting_for_unicode_fields() {
        let mut value = sample();
        value.name = "é".repeat(80);
        value.description = Some("é".repeat(500));
        value.availability_note = None;
        value.environment.push(BotEnvironmentVariable {
            name: "DISPLAY_NAME".into(), required: false, secret: false,
            description: Some("é".repeat(240)), default: Some("é".repeat(500)),
        });
        value.volumes.push(BotVolume {
            name: "data".into(), target: format!("/{}", "é".repeat(199)), read_only: false,
        });
        assert!(value.validate().is_ok());

        value.name = "é".repeat(81);
        assert_eq!(value.validate(), Err(ManifestError::Name));
    }

    #[test]
    fn rejects_images_longer_than_python_manifest_limit() {
        let mut value = sample();
        value.version = format!("1.2.3-{}", "a".repeat(240));
        value.image = format!("ghcr.io/vzsca/{}:{}", value.bot_id, value.version);
        assert!(value.image.chars().count() > 255);
        assert_eq!(value.validate(), Err(ManifestError::ImageReference));
    }

    #[test]
    fn rejects_unsafe_volume_targets() {
        assert!(!safe_volume_target("/var/run/docker.sock"));
        assert!(!safe_volume_target("/data/../etc"));
        assert!(!safe_volume_target("/app/./data"));
        assert!(!safe_volume_target("/app//data"));
        assert!(!safe_volume_target("/app/data/"));
        assert!(safe_volume_target("/app/data"));
    }
}
