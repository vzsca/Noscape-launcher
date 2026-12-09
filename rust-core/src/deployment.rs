//! Shared deployment invariants used by install, update and rollback workflows.
//!
//! Docker orchestration is intentionally added in later slices. Keeping input
//! validation and per-bot serialization here prevents API handlers from
//! implementing subtly different safety rules.

use crate::manifest::BotManifest;
use std::{
    collections::HashMap,
    fs::{self, File, OpenOptions},
    path::Path,
    sync::{Arc, Mutex, OnceLock},
};
use fs2::FileExt;
use sha2::{Digest, Sha256};
use thiserror::Error;
use tokio::sync::{Mutex as AsyncMutex, OwnedMutexGuard};

#[derive(Debug, Error, PartialEq, Eq)]
pub enum DeploymentError {
    #[error("Bot is not installable")]
    NotInstallable,
    #[error("Undeclared environment variable: {0}")]
    UndeclaredEnvironment(String),
    #[error("Missing required environment variable: {0}")]
    MissingRequiredEnvironment(String),
    #[error("Environment value must be a string: {0}")]
    InvalidEnvironment(String),
    #[error("Another operation is already running for this bot")]
    OperationInProgress,
    #[error("Persistent bot operation lock is unavailable")]
    LockUnavailable,
    #[error("Persistent volume definitions changed; automatic update is blocked")]
    VolumeContractChanged,
}

type BotLocks = HashMap<String, Arc<AsyncMutex<()>>>;
static BOT_LOCKS: OnceLock<Mutex<BotLocks>> = OnceLock::new();

/// Acquire a non-blocking, process-wide lock for one bot ID.
pub fn try_lock_bot(bot_id: &str) -> Result<OwnedMutexGuard<()>, DeploymentError> {
    let locks = BOT_LOCKS.get_or_init(|| Mutex::new(HashMap::new()));
    let lock = {
        let mut locks = locks.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        Arc::clone(locks.entry(bot_id.to_owned()).or_insert_with(|| Arc::new(AsyncMutex::new(()))))
    };
    lock.try_lock_owned().map_err(|_| DeploymentError::OperationInProgress)
}

/// Acquire the shared per-bot lock file used by Python and Rust Core processes.
pub fn try_lock_bot_file(lock_dir: &Path, bot_id: &str) -> Result<File, DeploymentError> {
    fs::create_dir_all(lock_dir).map_err(|_| DeploymentError::LockUnavailable)?;
    let digest = Sha256::digest(bot_id.as_bytes());
    let lock_path = lock_dir.join(format!("{digest:x}.lock"));
    let file = OpenOptions::new()
        .create(true)
        .truncate(false)
        .read(true)
        .write(true)
        .open(lock_path)
        .map_err(|_| DeploymentError::LockUnavailable)?;
    match file.try_lock_exclusive() {
        Ok(()) => Ok(file),
        Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
            Err(DeploymentError::OperationInProgress)
        }
        Err(_) => Err(DeploymentError::LockUnavailable),
    }
}

/// Validate supplied values against the manifest and return only declared keys.
/// Secrets are accepted as runtime values but are never included in deployment
/// metadata or logs by this module.
pub fn validate_environment(
    manifest: &BotManifest,
    supplied: &HashMap<String, String>,
) -> Result<HashMap<String, String>, DeploymentError> {
    if !manifest.installable {
        return Err(DeploymentError::NotInstallable);
    }

    for name in supplied.keys() {
        if !manifest.environment.iter().any(|item| &item.name == name) {
            return Err(DeploymentError::UndeclaredEnvironment(name.clone()));
        }
    }

    let mut result = HashMap::new();
    for setting in &manifest.environment {
        match supplied.get(&setting.name) {
            Some(value) => {
                if value.len() > 4096 || value.contains('\0') {
                    return Err(DeploymentError::InvalidEnvironment(setting.name.clone()));
                }
                result.insert(setting.name.clone(), value.clone());
            }
            None if setting.default.is_some() => {
                if let Some(value) = &setting.default {
                    result.insert(setting.name.clone(), value.clone());
                }
            }
            None if setting.required => {
                return Err(DeploymentError::MissingRequiredEnvironment(setting.name.clone()));
            }
            None => {}
        }
    }
    Ok(result)
}

/// Merge an existing container environment with explicitly supplied updates.
///
/// Only variables declared by the new manifest are retained. This mirrors the
/// Python Core update behavior: omitted settings keep their current value,
/// while newly declared settings receive manifest defaults and required
/// settings still have to be present.
pub fn merge_update_environment(
    manifest: &BotManifest,
    existing: &[String],
    supplied: &HashMap<String, String>,
) -> Result<HashMap<String, String>, DeploymentError> {
    let declared: std::collections::HashSet<&str> =
        manifest.environment.iter().map(|setting| setting.name.as_str()).collect();

    let mut merged = HashMap::new();
    for entry in existing {
        if let Some((name, value)) = entry.split_once('=') {
            if declared.contains(name) {
                merged.insert(name.to_owned(), value.to_owned());
            }
        }
    }

    for name in supplied.keys() {
        if !declared.contains(name.as_str()) {
            return Err(DeploymentError::UndeclaredEnvironment(name.clone()));
        }
    }
    merged.extend(supplied.iter().map(|(name, value)| (name.clone(), value.clone())));
    validate_environment(manifest, &merged)
}

/// Verify that an update keeps the exact persistent-volume contract.
///
/// Changing a volume name, target, or read-only mode can silently detach or
/// expose existing data. The first Rust update implementation therefore
/// blocks such changes instead of attempting an implicit migration.
pub fn validate_volume_compatibility(
    current: &BotManifest,
    requested: &BotManifest,
) -> Result<(), DeploymentError> {
    let mut current_volumes: Vec<_> = current.volumes.iter()
        .map(|volume| (&volume.name, &volume.target, volume.read_only))
        .collect();
    let mut requested_volumes: Vec<_> = requested.volumes.iter()
        .map(|volume| (&volume.name, &volume.target, volume.read_only))
        .collect();
    current_volumes.sort();
    requested_volumes.sort();
    if current_volumes != requested_volumes {
        return Err(DeploymentError::VolumeContractChanged);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::manifest::{BotEnvironmentVariable, BotManifest};

    fn manifest() -> BotManifest {
        BotManifest {
            manifest_version: 1,
            bot_id: "sample-bot".into(),
            name: "Sample".into(),
            description: None,
            version: "1.2.3".into(),
            image: "ghcr.io/vzsca/sample-bot:1.2.3".into(),
            release_repository: None,
            min_core_version: "0.1.0".into(),
            environment: vec![
                BotEnvironmentVariable {
                    name: "BOT_TOKEN".into(), required: true, secret: true,
                    description: None, default: None,
                },
                BotEnvironmentVariable {
                    name: "LOG_LEVEL".into(), required: false, secret: false,
                    description: None, default: Some("info".into()),
                },
            ],
            volumes: vec![],
            healthcheck: None,
            installable: true,
            availability_note: None,
        }
    }

    #[test]
    fn update_environment_preserves_existing_declared_values_and_applies_defaults() {
        let existing = vec![
            "BOT_TOKEN=existing-secret".to_owned(),
            "LOG_LEVEL=debug".to_owned(),
            "UNDECLARED=discard-me".to_owned(),
            "MALFORMED".to_owned(),
        ];
        let supplied = HashMap::from([("LOG_LEVEL".into(), "warn".into())]);
        let result = merge_update_environment(&manifest(), &existing, &supplied).unwrap();
        assert_eq!(result.get("BOT_TOKEN").map(String::as_str), Some("existing-secret"));
        assert_eq!(result.get("LOG_LEVEL").map(String::as_str), Some("warn"));
        assert!(!result.contains_key("UNDECLARED"));
    }

    #[test]
    fn update_environment_rejects_new_required_settings_without_a_value() {
        let existing = vec!["LOG_LEVEL=debug".to_owned()];
        assert_eq!(
            merge_update_environment(&manifest(), &existing, &HashMap::new()).unwrap_err(),
            DeploymentError::MissingRequiredEnvironment("BOT_TOKEN".into())
        );
    }

    #[test]
    fn update_environment_rejects_undeclared_overrides() {
        let supplied = HashMap::from([("EXTRA".into(), "value".into())]);
        assert!(matches!(
            merge_update_environment(&manifest(), &[], &supplied),
            Err(DeploymentError::UndeclaredEnvironment(name)) if name == "EXTRA"
        ));
    }

    #[test]
    fn volume_contract_accepts_identical_definitions_independent_of_order() {
        let mut current = manifest();
        current.volumes = vec![
            crate::manifest::BotVolume { name: "cache".into(), target: "/app/cache".into(), read_only: false },
            crate::manifest::BotVolume { name: "data".into(), target: "/app/data".into(), read_only: false },
        ];
        let mut requested = current.clone();
        requested.volumes.reverse();
        assert_eq!(validate_volume_compatibility(&current, &requested), Ok(()));
    }

    #[test]
    fn volume_contract_rejects_removed_added_or_changed_mounts() {
        let mut current = manifest();
        current.volumes = vec![
            crate::manifest::BotVolume { name: "data".into(), target: "/app/data".into(), read_only: false },
        ];
        let mut requested = current.clone();
        requested.volumes[0].target = "/app/new-data".into();
        assert_eq!(
            validate_volume_compatibility(&current, &requested),
            Err(DeploymentError::VolumeContractChanged)
        );
        requested = current.clone();
        requested.volumes[0].read_only = true;
        assert_eq!(
            validate_volume_compatibility(&current, &requested),
            Err(DeploymentError::VolumeContractChanged)
        );
        requested = current.clone();
        requested.volumes.clear();
        assert_eq!(
            validate_volume_compatibility(&current, &requested),
            Err(DeploymentError::VolumeContractChanged)
        );
    }

    #[test]
    fn persistent_bot_locks_are_shared_per_bot_and_released_on_drop() {
        let directory = tempfile::tempdir().expect("lock directory");
        let first = try_lock_bot_file(directory.path(), "sample-bot")
            .expect("first persistent lock");
        assert!(matches!(
            try_lock_bot_file(directory.path(), "sample-bot"),
            Err(DeploymentError::OperationInProgress)
        ));
        let other = try_lock_bot_file(directory.path(), "another-bot")
            .expect("different bot lock");
        drop(other);
        drop(first);
        assert!(try_lock_bot_file(directory.path(), "sample-bot").is_ok());
    }

    #[test]
    fn bot_locks_are_non_blocking_and_scoped_per_bot() {
        let first = try_lock_bot("sample-bot").expect("first operation lock");
        assert!(matches!(try_lock_bot("sample-bot"), Err(DeploymentError::OperationInProgress)));
        let other = try_lock_bot("another-bot").expect("different bot can proceed");
        drop(other);
        drop(first);
        assert!(try_lock_bot("sample-bot").is_ok());
    }

    #[test]
    fn validates_required_values_and_applies_defaults() {
        let supplied = HashMap::from([("BOT_TOKEN".into(), "runtime-secret".into())]);
        let result = validate_environment(&manifest(), &supplied).unwrap();
        assert_eq!(result.get("BOT_TOKEN").map(String::as_str), Some("runtime-secret"));
        assert_eq!(result.get("LOG_LEVEL").map(String::as_str), Some("info"));
    }

    #[test]
    fn rejects_unknown_and_missing_values() {
        let unknown = HashMap::from([("UNDECLARED".into(), "value".into())]);
        assert!(matches!(
            validate_environment(&manifest(), &unknown),
            Err(DeploymentError::UndeclaredEnvironment(_))
        ));
        assert_eq!(
            validate_environment(&manifest(), &HashMap::new()).unwrap_err(),
            DeploymentError::MissingRequiredEnvironment("BOT_TOKEN".into())
        );
    }

    #[test]
    fn rejects_non_installable_manifest() {
        let mut value = manifest();
        value.installable = false;
        value.availability_note = Some("Not released".into());
        assert_eq!(
            validate_environment(&value, &HashMap::new()).unwrap_err(),
            DeploymentError::NotInstallable
        );
    }

    #[test]
    fn rejects_oversized_or_nul_values() {
        let oversized = HashMap::from([("BOT_TOKEN".into(), "x".repeat(4097))]);
        assert!(matches!(
            validate_environment(&manifest(), &oversized),
            Err(DeploymentError::InvalidEnvironment(_))
        ));
        let nul = HashMap::from([("BOT_TOKEN".into(), "bad\0value".into())]);
        assert!(matches!(
            validate_environment(&manifest(), &nul),
            Err(DeploymentError::InvalidEnvironment(_))
        ));
    }
}
