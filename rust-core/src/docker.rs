#![allow(deprecated)]

use bollard::{
    container::{Config, CreateContainerOptions, InspectContainerOptions, ListContainersOptions, LogsOptions, RemoveContainerOptions, RestartContainerOptions, StartContainerOptions, StopContainerOptions},
    image::CreateImageOptions,
    volume::{CreateVolumeOptions, RemoveVolumeOptions},
    errors::Error,
    models::{ContainerSummary as DockerContainerSummary, HostConfig},
    Docker,
};
use futures_util::TryStreamExt;
use crate::manifest::BotManifest;
use serde::Serialize;
use std::{collections::HashMap, sync::atomic::{AtomicU64, Ordering}, time::{Duration, SystemTime, UNIX_EPOCH}};
use thiserror::Error as ThisError;

fn new_install_operation_id() -> String {
    let timestamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let sequence = INSTALL_OPERATION_SEQUENCE.fetch_add(1, Ordering::Relaxed);
    format!("{}-{timestamp}-{sequence}", std::process::id())
}

pub const MANAGED_LABEL: &str = "io.noscape.managed";


pub const BOT_ID_LABEL: &str = "io.noscape.bot-id";
pub const BOT_VERSION_LABEL: &str = "io.noscape.bot-version";
pub const IMAGE_DIGEST_LABEL: &str = "io.noscape.image-digest";
pub const INSTALL_OPERATION_LABEL: &str = "io.noscape.install-operation";
static INSTALL_OPERATION_SEQUENCE: AtomicU64 = AtomicU64::new(1);

#[derive(Clone, Copy)]
pub struct DeploymentIdentity<'a> {
    pub container_id: &'a str,
    pub version: &'a str,
    pub image_digest: &'a str,
}

#[derive(Debug, Serialize)]
pub struct InstalledBot {
    pub bot_id: String,
    pub container_id: String,
    pub container_name: String,
    pub version: String,
    pub image: String,
    pub image_digest: String,
    pub volume_names: Vec<String>,
    pub state: String,
    #[serde(skip)]
    pub install_operation_id: String,
}

#[derive(Debug, ThisError)]
pub enum DockerRuntimeError {
    #[error("Docker Engine is unavailable: {0}")]
    Unavailable(Error),
    #[error("Docker operation failed: {0}")]
    Operation(#[from] Error),
    #[error("Container was not found: {0}")]
    NotFound(String),
    #[error("Container is not managed by Noscape")]
    NotManaged,
    #[error("Unsupported container action")]
    UnsupportedAction,
    #[error("Bot is already installed")]
    AlreadyInstalled,
    #[error("Named volume is not owned by the requested bot")]
    VolumeOwnership,
    #[error("Pulled image has invalid metadata")]
    InvalidImageMetadata,
    #[error("Pulled image does not expose a verifiable repository digest")]
    UnverifiableImageDigest,
    #[error("Container metadata is invalid")]
    InvalidContainerMetadata,
    #[error("Image does not define the required Docker HEALTHCHECK")]
    MissingHealthcheck,
    #[error("Bot failed its Docker HEALTHCHECK")]
    Unhealthy,
    #[error("Bot healthcheck timed out")]
    HealthcheckTimeout,
    #[error("Bot container did not reach running state")]
    ContainerNotRunning,
    #[error("Bot returned an unsupported health status")]
    InvalidHealthStatus,
    #[error("Previous deployment is unexpectedly running")]
    PreviousDeploymentRunning,
    #[error("Automatic recovery failed; manual intervention is required")]
    RecoveryFailed,
}

#[derive(Debug, Clone)]
pub struct ManagedBotContainer {
    pub bot_id: String,
    pub id: String,
    pub version: String,
    pub image_digest: String,
    pub state: String,
}

#[derive(Debug, Serialize)]
pub struct ContainerSummary {
    pub id: String,
    pub name: String,
    pub image: String,
    pub status: String,
    pub state: String,
    pub created: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct ContainerAction {
    pub id: String,
    pub name: String,
    pub state: String,
    pub action: String,
}

#[derive(Debug, Serialize)]
pub struct ContainerLogs {
    pub id: String,
    pub name: String,
    pub lines: Vec<String>,
}

#[derive(Clone)]
pub struct DockerRuntime {
    client: Docker,
}

impl DockerRuntime {
    pub fn connect() -> Result<Self, DockerRuntimeError> {
        let client = Docker::connect_with_local_defaults()
            .map_err(DockerRuntimeError::Unavailable)?;
        Ok(Self { client })
    }


    /// Pull, verify and start a manifest-approved bot image.
    /// On any failure after container creation, the candidate container is removed.
    pub async fn install_bot(
        &self,
        manifest: &BotManifest,
        environment: &HashMap<String, String>,
    ) -> Result<InstalledBot, DockerRuntimeError> {
        let mut filters = HashMap::new();
        filters.insert("label".to_owned(), vec![format!("{BOT_ID_LABEL}={}", manifest.bot_id)]);
        let existing = self.client.list_containers(Some(ListContainersOptions {
            all: true, filters, ..Default::default()
        })).await?;
        if !existing.is_empty() {
            return Err(DockerRuntimeError::AlreadyInstalled);
        }

        self.client.create_image(
            Some(CreateImageOptions { from_image: manifest.image.as_str(), ..Default::default() }),
            None,
            None,
        ).try_collect::<Vec<_>>().await?;

        let image_info = self.client.inspect_image(&manifest.image).await?;
        let image_json = serde_json::to_value(&image_info)
            .map_err(|_| DockerRuntimeError::InvalidImageMetadata)?;
        let image_id = image_json.get("Id").and_then(serde_json::Value::as_str)
            .ok_or(DockerRuntimeError::InvalidImageMetadata)?.to_owned();
        let repo_digests = image_json.get("RepoDigests").and_then(serde_json::Value::as_array);
        let repository = manifest.image.rsplit_once(':').map(|(name, _)| name)
            .ok_or(DockerRuntimeError::InvalidImageMetadata)?;
        let digest = repo_digests.and_then(|items| items.iter().filter_map(serde_json::Value::as_str)
            .find_map(|value| value.strip_prefix(&format!("{repository}@"))))
            .ok_or(DockerRuntimeError::UnverifiableImageDigest)?.to_owned();

        let mut labels = HashMap::new();
        labels.insert(MANAGED_LABEL.to_owned(), "true".to_owned());
        labels.insert(BOT_ID_LABEL.to_owned(), manifest.bot_id.clone());
        labels.insert(BOT_VERSION_LABEL.to_owned(), manifest.version.clone());
        labels.insert(IMAGE_DIGEST_LABEL.to_owned(), digest.clone());

        // Validate every pre-existing named volume before creating any volume.
        // Docker's create-volume endpoint is idempotent: it may return an existing
        // volume, so ownership must be checked before the first side effect.
        for volume in &manifest.volumes {
            let name = format!("noscape-{}-{}", manifest.bot_id, volume.name);
            match self.client.inspect_volume(&name).await {
                Ok(inspected_volume) => {
                    let volume_json = serde_json::to_value(inspected_volume)
                        .map_err(|_| DockerRuntimeError::InvalidContainerMetadata)?;
                    validate_volume_owner(&volume_json, &manifest.bot_id)?;
                }
                Err(Error::DockerResponseServerError { status_code: 404, .. }) => {}
                Err(error) => return Err(DockerRuntimeError::Operation(error)),
            }
        }

        let install_operation_id = new_install_operation_id();
        let mut volume_names = Vec::new();
        let mut binds = Vec::new();
        let mut volume_candidates = Vec::new();
        let prepare_volumes = async {
            for volume in &manifest.volumes {
                let name = format!("noscape-{}-{}", manifest.bot_id, volume.name);
                // Track the name before the request in case Docker creates the
                // volume but the client loses the response.
                volume_candidates.push(name.clone());
                let mut volume_labels = HashMap::new();
                volume_labels.insert(MANAGED_LABEL.to_owned(), "true".to_owned());
                volume_labels.insert(BOT_ID_LABEL.to_owned(), manifest.bot_id.clone());
                volume_labels.insert(INSTALL_OPERATION_LABEL.to_owned(), install_operation_id.clone());
                self.client.create_volume(CreateVolumeOptions {
                    name: name.clone(),
                    driver: "local".to_owned(),
                    driver_opts: HashMap::new(),
                    labels: volume_labels,
                }).await?;
                let inspected_volume = self.client.inspect_volume(&name).await?;
                let volume_json = serde_json::to_value(inspected_volume)
                    .map_err(|_| DockerRuntimeError::InvalidContainerMetadata)?;
                validate_volume_owner(&volume_json, &manifest.bot_id)?;
                binds.push(format!("{}:{}:{}", name, volume.target, if volume.read_only { "ro" } else { "rw" }));
                volume_names.push(name);
            }
            Ok::<(), DockerRuntimeError>(())
        }.await;
        if let Err(error) = prepare_volumes {
            self.cleanup_failed_install_volumes(&volume_candidates, &manifest.bot_id, &install_operation_id).await?;
            return Err(error);
        }

        let env = environment.iter().map(|(key, value)| format!("{key}={value}")).collect::<Vec<_>>();
        let config = Config {
            // Pin the created container to the immutable image ID, not a mutable tag.
            image: Some(image_id),
            env: Some(env),
            labels: Some(labels),
            host_config: Some(HostConfig {
                binds: Some(binds),
                init: Some(true),
                security_opt: Some(vec!["no-new-privileges:true".to_owned()]),
                cap_drop: Some(vec!["ALL".to_owned()]),
                pids_limit: Some(256),
                restart_policy: Some(bollard::models::RestartPolicy {
                    name: Some(bollard::models::RestartPolicyNameEnum::UNLESS_STOPPED),
                    maximum_retry_count: None,
                }),
                ..Default::default()
            }),
            ..Default::default()
        };
        let name = format!("noscape-{}", manifest.bot_id);
        let created = match self.client.create_container(
            Some(CreateContainerOptions { name: name.clone(), platform: None }),
            config,
        ).await {
            Ok(created) => created,
            Err(error) => {
                self.cleanup_failed_install_volumes(&volume_candidates, &manifest.bot_id, &install_operation_id).await?;
                return Err(DockerRuntimeError::Operation(error));
            }
        };

        let startup = async {
            self.client.start_container(&created.id, None::<StartContainerOptions<String>>).await?;
            if let Some(policy) = &manifest.healthcheck {
                let deadline = tokio::time::Instant::now()
                    + Duration::from_secs(policy.startup_timeout_seconds);
                loop {
                    let state = self.client.inspect_container(&created.id, None::<InspectContainerOptions>).await?;
                    let value = serde_json::to_value(state)
                        .map_err(|_| DockerRuntimeError::InvalidContainerMetadata)?;
                    let health = value.pointer("/State/Health/Status").and_then(serde_json::Value::as_str)
                        .ok_or(DockerRuntimeError::MissingHealthcheck)?;
                    match health {
                        "healthy" => break,
                        "unhealthy" => return Err(DockerRuntimeError::Unhealthy),
                        "starting" => {}
                        _ => return Err(DockerRuntimeError::InvalidHealthStatus),
                    }
                    if tokio::time::Instant::now() >= deadline {
                        return Err(DockerRuntimeError::HealthcheckTimeout);
                    }
                    tokio::time::sleep(Duration::from_secs_f64(policy.poll_interval_seconds)).await;
                }
            }
            let state = self.client.inspect_container(&created.id, None::<InspectContainerOptions>).await?;
            let value = serde_json::to_value(state)
                .map_err(|_| DockerRuntimeError::InvalidContainerMetadata)?;
            let status = value.pointer("/State/Status").and_then(serde_json::Value::as_str).unwrap_or("unknown");
            if status != "running" {
                return Err(DockerRuntimeError::ContainerNotRunning);
            }
            Ok::<(), DockerRuntimeError>(())
        }.await;

        if let Err(error) = startup {
            self.remove_failed_install_candidate(&created.id).await?;
            self.cleanup_failed_install_volumes(&volume_candidates, &manifest.bot_id, &install_operation_id).await?;
            return Err(error);
        }

        Ok(InstalledBot {
            bot_id: manifest.bot_id.clone(),
            container_id: created.id,
            container_name: name,
            version: manifest.version.clone(),
            image: manifest.image.clone(),
            image_digest: digest,
            volume_names,
            state: "running".to_owned(),
            install_operation_id,
        })
    }



    /// Remove only volumes carrying this install attempt's unique label and not
    /// referenced by any container. Non-force removal is the final race guard.
    pub async fn cleanup_failed_install_volumes(
        &self,
        volume_names: &[String],
        bot_id: &str,
        install_operation_id: &str,
    ) -> Result<(), DockerRuntimeError> {
        for name in volume_names {
            let inspected = match self.client.inspect_volume(name).await {
                Ok(volume) => volume,
                Err(Error::DockerResponseServerError { status_code: 404, .. }) => continue,
                Err(_) => return Err(DockerRuntimeError::RecoveryFailed),
            };
            let value = serde_json::to_value(inspected)
                .map_err(|_| DockerRuntimeError::RecoveryFailed)?;
            let labels = value.get("Labels").and_then(serde_json::Value::as_object);
            let belongs_to_attempt = labels.is_some_and(|labels| {
                labels.get(INSTALL_OPERATION_LABEL).and_then(serde_json::Value::as_str)
                    == Some(install_operation_id)
                    && labels.get(BOT_ID_LABEL).and_then(serde_json::Value::as_str)
                        == Some(bot_id)
                    && labels.get(MANAGED_LABEL).and_then(serde_json::Value::as_str)
                        == Some("true")
            });
            if !belongs_to_attempt {
                continue;
            }

            let containers = self.client.list_containers(Some(ListContainersOptions::<String> {
                all: true,
                ..Default::default()
            })).await.map_err(|_| DockerRuntimeError::RecoveryFailed)?;
            let mut in_use = false;
            for container in containers {
                let container_id = container.id.as_deref()
                    .ok_or(DockerRuntimeError::RecoveryFailed)?;
                let inspected = self.client.inspect_container(
                    container_id, None::<InspectContainerOptions>,
                ).await.map_err(|_| DockerRuntimeError::RecoveryFailed)?;
                let container_json = serde_json::to_value(inspected)
                    .map_err(|_| DockerRuntimeError::RecoveryFailed)?;
                let mounts = container_json.get("Mounts").and_then(serde_json::Value::as_array);
                if mounts.is_some_and(|mounts| mounts.iter().any(|mount| {
                    mount.get("Type").and_then(serde_json::Value::as_str) == Some("volume")
                        && mount.get("Name").and_then(serde_json::Value::as_str) == Some(name.as_str())
                })) {
                    in_use = true;
                    break;
                }
            }
            if in_use {
                continue;
            }
            self.client.remove_volume(name, None::<RemoveVolumeOptions>)
                .await.map_err(|_| DockerRuntimeError::RecoveryFailed)?;
        }
        Ok(())
    }

    /// Remove a candidate whose installation did not reach a verified running state.
    /// If Docker cannot remove it, surface a recovery failure instead of hiding an orphan.
    async fn remove_failed_install_candidate(
        &self,
        container_id: &str,
    ) -> Result<(), DockerRuntimeError> {
        self.client.remove_container(container_id, Some(RemoveContainerOptions {
            force: true,
            v: false,
            link: false,
        })).await.map_err(|_| DockerRuntimeError::RecoveryFailed)?;
        Ok(())
    }

    /// Read the environment of an owned deployment without exposing it through the API.
    pub async fn deployment_environment(
        &self,
        container_id: &str,
        bot_id: &str,
        expected_version: &str,
        expected_digest: &str,
    ) -> Result<Vec<String>, DockerRuntimeError> {
        let inspected = self.inspect_managed(container_id).await?;
        let labels = inspected.config.as_ref().and_then(|config| config.labels.as_ref());
        if !labels.is_some_and(|values| {
            values.get(BOT_ID_LABEL).is_some_and(|value| value == bot_id)
                && values.get(BOT_VERSION_LABEL).is_some_and(|value| value == expected_version)
                && values.get(IMAGE_DIGEST_LABEL).is_some_and(|value| value == expected_digest)
        }) {
            return Err(DockerRuntimeError::NotManaged);
        }
        Ok(inspected.config.and_then(|config| config.env).unwrap_or_default())
    }

    /// Replace a running deployment while retaining the old container stopped for rollback.
    pub async fn update_bot(
        &self,
        manifest: &BotManifest,
        current_container_id: &str,
        current_version: &str,
        current_digest: &str,
        environment: &HashMap<String, String>,
    ) -> Result<InstalledBot, DockerRuntimeError> {
        let current = self.inspect_managed(current_container_id).await?;
        let current_labels = current.config.as_ref().and_then(|config| config.labels.as_ref());
        if !current_labels.is_some_and(|labels| {
            labels.get(BOT_ID_LABEL).is_some_and(|value| value == &manifest.bot_id)
                && labels.get(BOT_VERSION_LABEL).is_some_and(|value| value == current_version)
                && labels.get(IMAGE_DIGEST_LABEL).is_some_and(|value| value == current_digest)
        }) {
            return Err(DockerRuntimeError::NotManaged);
        }

        let current_json = serde_json::to_value(&current)
            .map_err(|_| DockerRuntimeError::InvalidContainerMetadata)?;
        let mounts = current_json.pointer("/Mounts").and_then(serde_json::Value::as_array)
            .ok_or(DockerRuntimeError::VolumeOwnership)?;
        let expected: HashMap<String, (&str, bool)> = manifest.volumes.iter().map(|volume| (
            format!("noscape-{}-{}", manifest.bot_id, volume.name),
            (volume.target.as_str(), volume.read_only),
        )).collect();
        let actual: HashMap<String, &serde_json::Value> = mounts.iter().filter_map(|mount| {
            if mount.get("Type").and_then(serde_json::Value::as_str) != Some("volume") {
                return None;
            }
            let name = mount.get("Name")?.as_str()?.to_owned();
            Some((name, mount))
        }).collect();
        if mounts.len() != expected.len()
            || actual.len() != expected.len()
            || expected.keys().any(|name| !actual.contains_key(name))
        {
            return Err(DockerRuntimeError::VolumeOwnership);
        }

        let mut binds = Vec::new();
        let mut volume_names = Vec::new();
        for (name, (target, read_only)) in &expected {
            let mount = actual.get(name).ok_or(DockerRuntimeError::VolumeOwnership)?;
            let destination = mount.get("Destination").and_then(serde_json::Value::as_str);
            let writable = mount.get("RW").and_then(serde_json::Value::as_bool);
            if destination != Some(*target) || writable != Some(!*read_only) {
                return Err(DockerRuntimeError::VolumeOwnership);
            }
            let volume = self.client.inspect_volume(name).await?;
            let volume_json = serde_json::to_value(volume)
                .map_err(|_| DockerRuntimeError::InvalidContainerMetadata)?;
            let labels = volume_json.get("Labels").and_then(serde_json::Value::as_object);
            if !labels.is_some_and(|labels| {
                labels.get(MANAGED_LABEL).and_then(serde_json::Value::as_str) == Some("true")
                    && labels.get(BOT_ID_LABEL).and_then(serde_json::Value::as_str) == Some(manifest.bot_id.as_str())
            }) {
                return Err(DockerRuntimeError::VolumeOwnership);
            }
            binds.push(format!("{name}:{target}:{}", if *read_only { "ro" } else { "rw" }));
            volume_names.push(name.clone());
        }

        self.client.create_image(
            Some(CreateImageOptions { from_image: manifest.image.as_str(), ..Default::default() }),
            None,
            None,
        ).try_collect::<Vec<_>>().await?;
        let image_info = self.client.inspect_image(&manifest.image).await?;
        let image_json = serde_json::to_value(image_info)
            .map_err(|_| DockerRuntimeError::InvalidImageMetadata)?;
        let image_id = image_json.get("Id").and_then(serde_json::Value::as_str)
            .ok_or(DockerRuntimeError::InvalidImageMetadata)?.to_owned();
        let repository = manifest.image.rsplit_once(':').map(|(name, _)| name)
            .ok_or(DockerRuntimeError::InvalidImageMetadata)?;
        let digest = image_json.get("RepoDigests").and_then(serde_json::Value::as_array)
            .and_then(|items| items.iter().filter_map(serde_json::Value::as_str)
                .find_map(|value| value.strip_prefix(&format!("{repository}@"))))
            .ok_or(DockerRuntimeError::UnverifiableImageDigest)?.to_owned();

        let mut labels = HashMap::new();
        labels.insert(MANAGED_LABEL.to_owned(), "true".to_owned());
        labels.insert(BOT_ID_LABEL.to_owned(), manifest.bot_id.clone());
        labels.insert(BOT_VERSION_LABEL.to_owned(), manifest.version.clone());
        labels.insert(IMAGE_DIGEST_LABEL.to_owned(), digest.clone());
        let env = environment.iter().map(|(key, value)| format!("{key}={value}")).collect::<Vec<_>>();
        let current_short = current_container_id.chars().take(8).collect::<String>();
        let name = format!("noscape-{}-{}-{current_short}", manifest.bot_id, manifest.version);
        let config = Config {
            image: Some(image_id),
            env: Some(env),
            labels: Some(labels),
            host_config: Some(HostConfig {
                binds: Some(binds),
                init: Some(true),
                security_opt: Some(vec!["no-new-privileges:true".to_owned()]),
                cap_drop: Some(vec!["ALL".to_owned()]),
                pids_limit: Some(256),
                restart_policy: Some(bollard::models::RestartPolicy {
                    name: Some(bollard::models::RestartPolicyNameEnum::UNLESS_STOPPED),
                    maximum_retry_count: None,
                }),
                ..Default::default()
            }),
            ..Default::default()
        };
        let candidate = self.client.create_container(
            Some(CreateContainerOptions { name: name.clone(), platform: None }),
            config,
        ).await?;

        let old_was_running = current.state.as_ref().and_then(|state| state.status.as_ref())
            .is_some_and(|status| status.to_string() == "running");
        let operation = async {
            if old_was_running {
                self.client.stop_container(current_container_id, Some(StopContainerOptions { t: 10 })).await?;
            }
            self.client.start_container(&candidate.id, None::<StartContainerOptions<String>>).await?;
            if let Some(policy) = &manifest.healthcheck {
                let deadline = tokio::time::Instant::now() + Duration::from_secs(policy.startup_timeout_seconds);
                loop {
                    let state = self.client.inspect_container(&candidate.id, None::<InspectContainerOptions>).await?;
                    let value = serde_json::to_value(state).map_err(|_| DockerRuntimeError::InvalidContainerMetadata)?;
                    let health = value.pointer("/State/Health/Status").and_then(serde_json::Value::as_str)
                        .ok_or(DockerRuntimeError::MissingHealthcheck)?;
                    match health {
                        "healthy" => break,
                        "unhealthy" => return Err(DockerRuntimeError::Unhealthy),
                        "starting" => {}
                        _ => return Err(DockerRuntimeError::InvalidHealthStatus),
                    }
                    if tokio::time::Instant::now() >= deadline {
                        return Err(DockerRuntimeError::HealthcheckTimeout);
                    }
                    tokio::time::sleep(Duration::from_secs_f64(policy.poll_interval_seconds)).await;
                }
            }
            let state = self.client.inspect_container(&candidate.id, None::<InspectContainerOptions>).await?;
            let value = serde_json::to_value(state).map_err(|_| DockerRuntimeError::InvalidContainerMetadata)?;
            if value.pointer("/State/Status").and_then(serde_json::Value::as_str) != Some("running") {
                return Err(DockerRuntimeError::ContainerNotRunning);
            }
            Ok::<(), DockerRuntimeError>(())
        }.await;

        if let Err(error) = operation {
            // Reuse the independently-tested recovery path: candidate cleanup and
            // previous-container restoration must both be attempted, even if one fails.
            if let Err(recovery_error) = self.recover_failed_update(
                &candidate.id,
                current_container_id,
                &manifest.bot_id,
                old_was_running,
            ).await {
                tracing::error!(
                    error = %recovery_error,
                    bot_id = %manifest.bot_id,
                    "Failed to recover deployment after candidate startup failure"
                );
                return Err(DockerRuntimeError::RecoveryFailed);
            }
            return Err(error);
        }

        Ok(InstalledBot {
            bot_id: manifest.bot_id.clone(),
            container_id: candidate.id,
            container_name: name,
            version: manifest.version.clone(),
            image: manifest.image.clone(),
            image_digest: digest,
            volume_names,
            state: "running".to_owned(),
            install_operation_id: String::new(),
        })
    }

    /// Undo an update whose SQLite state write failed: remove the candidate and restart old.
    pub async fn recover_failed_update(
        &self,
        candidate_id: &str,
        previous_id: &str,
        bot_id: &str,
        previous_was_running: bool,
    ) -> Result<(), DockerRuntimeError> {
        // Validate ownership before touching the candidate. If removal fails,
        // try to stop it and inspect its final state before restoring the old bot.
        // The previous deployment restoration is attempted independently below.
        let cleanup_result = async {
            let candidate = match self.inspect_managed(candidate_id).await {
                Ok(candidate) => candidate,
                Err(DockerRuntimeError::NotFound(_)) => return Ok(()),
                Err(error) => return Err(error),
            };
            let labels = candidate.config.as_ref().and_then(|config| config.labels.as_ref());
            if !labels
                .and_then(|values| values.get(BOT_ID_LABEL))
                .is_some_and(|value| value == bot_id)
            {
                return Err(DockerRuntimeError::NotManaged);
            }

            match self.remove_bot_container(candidate_id, bot_id).await {
                Ok(()) | Err(DockerRuntimeError::NotFound(_)) => Ok(()),
                Err(remove_error) => {
                    tracing::error!(
                        error = %remove_error,
                        bot_id,
                        "Candidate removal failed; attempting to stop it before restoring previous deployment"
                    );
                    // A failed remove may still have left a live candidate. Do not
                    // risk stopping a foreign container: ownership was checked above.
                    let _ = self.client
                        .stop_container(candidate_id, Some(StopContainerOptions { t: 10 }))
                        .await;
                    match self.inspect_managed(candidate_id).await {
                        Err(DockerRuntimeError::NotFound(_)) => Ok(()),
                        Ok(stopped) => {
                            let is_running = stopped.state
                                .and_then(|state| state.status)
                                .is_some_and(|status| status.to_string() == "running");
                            if is_running {
                                Err(DockerRuntimeError::RecoveryFailed)
                            } else {
                                // It is safe from double-running, but the orphan
                                // remains and needs explicit cleanup.
                                Err(DockerRuntimeError::RecoveryFailed)
                            }
                        }
                        Err(_) => Err(DockerRuntimeError::RecoveryFailed),
                    }
                }
            }
        }.await;

        let previous_result = async {
            let previous = self.inspect_managed(previous_id).await?;
            let labels = previous.config.as_ref().and_then(|config| config.labels.as_ref());
            if !labels
                .and_then(|values| values.get(BOT_ID_LABEL))
                .is_some_and(|value| value == bot_id)
            {
                return Err(DockerRuntimeError::NotManaged);
            }
            if previous_was_running {
                self.client
                    .start_container(previous_id, None::<StartContainerOptions<String>>)
                    .await?;
                let restored = self.inspect_managed(previous_id).await?;
                if !restored.state.as_ref()
                    .and_then(|state| state.status.as_ref())
                    .is_some_and(|status| status.to_string() == "running")
                {
                    return Err(DockerRuntimeError::ContainerNotRunning);
                }
            }
            Ok::<(), DockerRuntimeError>(())
        }.await;

        if cleanup_result.is_err() || previous_result.is_err() {
            if let Err(error) = cleanup_result {
                tracing::error!(error = %error, bot_id, "Failed to remove candidate container during update recovery");
            }
            if let Err(error) = previous_result {
                tracing::error!(error = %error, bot_id, "Failed to restore previous deployment during update recovery");
            }
            return Err(DockerRuntimeError::RecoveryFailed);
        }
        Ok(())
    }

    /// Activate a retained previous container and leave the current one stopped.
    pub async fn rollback_bot(
        &self,
        bot_id: &str,
        current_deployment: DeploymentIdentity<'_>,
        previous_deployment: DeploymentIdentity<'_>,
    ) -> Result<(), DockerRuntimeError> {
        let current_id = current_deployment.container_id;
        let previous_id = previous_deployment.container_id;
        let current = self.inspect_managed(current_id).await?;
        let previous = self.inspect_managed(previous_id).await?;
        for (container, version, digest) in [
            (&current, current_deployment.version, current_deployment.image_digest),
            (&previous, previous_deployment.version, previous_deployment.image_digest),
        ] {
            let labels = container.config.as_ref().and_then(|config| config.labels.as_ref());
            if !labels.is_some_and(|labels| {
                labels.get(BOT_ID_LABEL).is_some_and(|value| value == bot_id)
                    && labels.get(BOT_VERSION_LABEL).is_some_and(|value| value == version)
                    && labels.get(IMAGE_DIGEST_LABEL).is_some_and(|value| value == digest)
            }) {
                return Err(DockerRuntimeError::NotManaged);
            }
        }
        let previous_running = previous.state.as_ref().and_then(|state| state.status.as_ref())
            .is_some_and(|status| status.to_string() == "running");
        if previous_running {
            return Err(DockerRuntimeError::PreviousDeploymentRunning);
        }
        let current_running = current.state.as_ref().and_then(|state| state.status.as_ref())
            .is_some_and(|status| status.to_string() == "running");
        if current_running {
            self.client.stop_container(current_id, Some(StopContainerOptions { t: 10 })).await?;
        }
        let result = async {
            self.client.start_container(previous_id, None::<StartContainerOptions<String>>).await?;
            let started = self.inspect_managed(previous_id).await?;
            if !started.state.as_ref().and_then(|state| state.status.as_ref())
                .is_some_and(|status| status.to_string() == "running") {
                return Err(DockerRuntimeError::ContainerNotRunning);
            }
            Ok::<(), DockerRuntimeError>(())
        }.await;
        if let Err(error) = result {
            // A failed start can leave the previous container in an uncertain state.
            // Try to stop it, then inspect it: a stop request may fail harmlessly if
            // Docker already considers the container stopped, but a still-running
            // previous deployment must never be reported as a successful recovery.
            let previous_stop = self.client
                .stop_container(previous_id, Some(StopContainerOptions { t: 10 }))
                .await;
            let previous_state = self.inspect_managed(previous_id).await;
            let previous_is_stopped = previous_state
                .ok()
                .and_then(|container| container.state)
                .and_then(|state| state.status)
                .is_some_and(|status| status.to_string() != "running");

            let current_restore = if current_running {
                self.client
                    .start_container(current_id, None::<StartContainerOptions<String>>)
                    .await
            } else {
                Ok(())
            };

            if !previous_is_stopped || current_restore.is_err() {
                if let Err(stop_error) = previous_stop {
                    tracing::error!(error = %stop_error, bot_id = %bot_id, "Failed to stop previous deployment after rollback failure");
                }
                if let Err(restore_error) = current_restore {
                    tracing::error!(error = %restore_error, bot_id = %bot_id, "Failed to restore current deployment after rollback failure");
                }
                return Err(DockerRuntimeError::RecoveryFailed);
            }
            return Err(error);
        }
        Ok(())
    }

    /// Remove a deployment container only after verifying its Noscape and bot ownership labels.
    pub async fn remove_bot_container(
        &self,
        container_id: &str,
        bot_id: &str,
    ) -> Result<(), DockerRuntimeError> {
        let inspected = self.inspect_managed(container_id).await?;
        let labels = inspected.config.as_ref().and_then(|config| config.labels.as_ref());
        if !labels.and_then(|values| values.get(BOT_ID_LABEL)).is_some_and(|value| value == bot_id) {
            return Err(DockerRuntimeError::NotManaged);
        }
        self.client.remove_container(container_id, Some(RemoveContainerOptions {
            force: true, v: false, link: false,
        })).await?;
        Ok(())
    }

    pub async fn ping(&self) -> bool {
        self.client.ping().await.is_ok()
    }

    #[allow(deprecated)]
    pub async fn list_managed(&self) -> Result<Vec<ContainerSummary>, DockerRuntimeError> {
        let mut filters = HashMap::new();
        filters.insert("label".to_owned(), vec![format!("{MANAGED_LABEL}=true")]);
        let containers = self
            .client
            .list_containers(Some(ListContainersOptions::<String> {
                all: true,
                filters,
                ..Default::default()
            }))
            .await
            .map_err(DockerRuntimeError::Unavailable)?;

        Ok(containers.into_iter().map(serialize_container).collect())
    }

    /// Inspect every Noscape-managed container, including stopped containers.
    #[allow(deprecated)]
    pub async fn list_all_managed_containers(
        &self,
    ) -> Result<Vec<ManagedBotContainer>, DockerRuntimeError> {
        let mut filters = HashMap::new();
        filters.insert("label".to_owned(), vec![format!("{MANAGED_LABEL}=true")]);
        let containers = self.client.list_containers(Some(ListContainersOptions::<String> {
            all: true,
            filters,
            ..Default::default()
        })).await.map_err(DockerRuntimeError::Unavailable)?;

        let mut result = Vec::with_capacity(containers.len());
        for summary in containers {
            let id = summary.id.ok_or(DockerRuntimeError::InvalidContainerMetadata)?;
            let inspected = self.inspect_managed(&id).await?;
            let labels = inspected.config.as_ref().and_then(|config| config.labels.as_ref());
            let bot_id = labels.and_then(|values| values.get(BOT_ID_LABEL))
                .cloned().filter(|value| !value.is_empty())
                .ok_or(DockerRuntimeError::InvalidContainerMetadata)?;
            let version = labels.and_then(|values| values.get(BOT_VERSION_LABEL))
                .cloned().ok_or(DockerRuntimeError::InvalidContainerMetadata)?;
            let image_digest = labels.and_then(|values| values.get(IMAGE_DIGEST_LABEL))
                .cloned().ok_or(DockerRuntimeError::InvalidContainerMetadata)?;
            let state = inspected.state.and_then(|value| value.status)
                .map(|value| value.to_string()).unwrap_or_else(|| "unknown".to_owned());
            result.push(ManagedBotContainer {
                bot_id,
                id: inspected.id.unwrap_or(id),
                version,
                image_digest,
                state,
            });
        }
        Ok(result)
    }

    /// Inspect every Noscape-managed container, including stopped containers.
    #[allow(deprecated)]
    pub async fn list_all_managed_containers(
        &self,
    ) -> Result<Vec<ManagedBotContainer>, DockerRuntimeError> {
        let mut filters = HashMap::new();
        filters.insert("label".to_owned(), vec![format!("{MANAGED_LABEL}=true")]);
        let containers = self.client.list_containers(Some(ListContainersOptions::<String> {
            all: true,
            filters,
            ..Default::default()
        })).await.map_err(DockerRuntimeError::Unavailable)?;

        let mut result = Vec::with_capacity(containers.len());
        for summary in containers {
            let id = summary.id.ok_or(DockerRuntimeError::InvalidContainerMetadata)?;
            let inspected = self.inspect_managed(&id).await?;
            let labels = inspected.config.as_ref().and_then(|config| config.labels.as_ref());
            let bot_id = labels.and_then(|values| values.get(BOT_ID_LABEL))
                .cloned().filter(|value| !value.is_empty())
                .ok_or(DockerRuntimeError::InvalidContainerMetadata)?;
            let version = labels.and_then(|values| values.get(BOT_VERSION_LABEL))
                .cloned().ok_or(DockerRuntimeError::InvalidContainerMetadata)?;
            let image_digest = labels.and_then(|values| values.get(IMAGE_DIGEST_LABEL))
                .cloned().ok_or(DockerRuntimeError::InvalidContainerMetadata)?;
            let state = inspected.state.and_then(|value| value.status)
                .map(|value| value.to_string()).unwrap_or_else(|| "unknown".to_owned());
            result.push(ManagedBotContainer {
                bot_id,
                id: inspected.id.unwrap_or(id),
                version,
                image_digest,
                state,
            });
        }
        Ok(result)
    }

    /// Inspect every Noscape container belonging to one bot, including stopped containers.
    pub async fn list_bot_containers(
        &self,
        bot_id: &str,
    ) -> Result<Vec<ManagedBotContainer>, DockerRuntimeError> {
        Ok(self.list_all_managed_containers().await?
            .into_iter().filter(|container| container.bot_id == bot_id).collect())
    }

    /// Enforce a desired running/stopped state and verify Docker's resulting state.
    #[allow(deprecated)]
    pub async fn ensure_container_running(
        &self,
        container_id: &str,
        running: bool,
    ) -> Result<(), DockerRuntimeError> {
        let inspected = self.inspect_managed(container_id).await?;
        let current = inspected.state.as_ref().and_then(|state| state.status.as_ref())
            .is_some_and(|status| status.to_string() == "running");
        if running && !current {
            self.client.start_container(container_id, None::<StartContainerOptions<String>>).await?;
        } else if !running && current {
            self.client.stop_container(container_id, Some(StopContainerOptions { t: 10 })).await?;
        }
        let verified = self.inspect_managed(container_id).await?;
        let actual = verified.state.and_then(|state| state.status)
            .is_some_and(|status| status.to_string() == "running");
        if actual != running {
            return Err(DockerRuntimeError::RecoveryFailed);
        }
        Ok(())
    }

    #[allow(deprecated)]
    async fn inspect_managed(
        &self,
        container_id: &str,
    ) -> Result<bollard::models::ContainerInspectResponse, DockerRuntimeError> {
        let inspected = match self.client.inspect_container(container_id, None::<InspectContainerOptions>).await {
            Ok(value) => value,
            Err(Error::DockerResponseServerError { status_code: 404, .. }) => {
                return Err(DockerRuntimeError::NotFound(container_id.to_owned()));
            }
            Err(error) => return Err(DockerRuntimeError::Unavailable(error)),
        };

        let labels = inspected
            .config
            .as_ref()
            .and_then(|config| config.labels.as_ref());
        if !labels
            .and_then(|values| values.get(MANAGED_LABEL))
            .is_some_and(|value| value == "true")
        {
            return Err(DockerRuntimeError::NotManaged);
        }
        Ok(inspected)
    }

    /// Resolve the bot identity for a managed container before acquiring its operation lock.
    pub async fn managed_bot_id(
        &self,
        container_id: &str,
    ) -> Result<String, DockerRuntimeError> {
        let inspected = self.inspect_managed(container_id).await?;
        inspected
            .config
            .and_then(|config| config.labels)
            .and_then(|labels| labels.get(BOT_ID_LABEL).cloned())
            .filter(|bot_id| !bot_id.is_empty())
            .ok_or(DockerRuntimeError::NotManaged)
    }

    #[allow(deprecated)]
    pub async fn act(
        &self,
        container_id: &str,
        action: &str,
    ) -> Result<ContainerAction, DockerRuntimeError> {
        self.inspect_managed(container_id).await?;
        match action {
            "start" => self.client.start_container(container_id, Some(StartContainerOptions::<String>::default())).await?,
            "stop" => self.client.stop_container(container_id, Some(StopContainerOptions { t: 10 })).await?,
            "restart" => self.client.restart_container(container_id, Some(RestartContainerOptions { t: 10 })).await?,
            _ => return Err(DockerRuntimeError::UnsupportedAction),
        }

        let inspected = self.inspect_managed(container_id).await.map_err(|error| {
            match error {
                DockerRuntimeError::Unavailable(error)
                | DockerRuntimeError::Operation(error) => DockerRuntimeError::Operation(error),
                DockerRuntimeError::NotFound(_) => DockerRuntimeError::Operation(
                    Error::DockerResponseServerError {
                        status_code: 404,
                        message: "Container disappeared after the action".to_owned(),
                    },
                ),
                other => other,
            }
        })?;
        Ok(ContainerAction {
            id: inspected.id.unwrap_or_else(|| container_id.to_owned()),
            name: inspected.name.unwrap_or_default().trim_start_matches('/').to_owned(),
            state: inspected
                .state
                .and_then(|state| state.status)
                .map(|status| status.to_string())
                .unwrap_or_else(|| "unknown".to_owned()),
            action: action.to_owned(),
        })
    }

    #[allow(deprecated)]
    pub async fn logs(
        &self,
        container_id: &str,
        tail: u64,
    ) -> Result<ContainerLogs, DockerRuntimeError> {
        let inspected = self.inspect_managed(container_id).await?;
        let options = LogsOptions::<String> {
            follow: false,
            stdout: true,
            stderr: true,
            timestamps: true,
            tail: tail.clamp(1, 1000).to_string(),
            ..Default::default()
        };
        let chunks = self
            .client
            .logs(container_id, Some(options))
            .try_collect::<Vec<_>>()
            .await?;
        let text = chunks.into_iter().map(|chunk| chunk.to_string()).collect::<String>();
        Ok(ContainerLogs {
            id: inspected.id.unwrap_or_else(|| container_id.to_owned()),
            name: inspected.name.unwrap_or_default().trim_start_matches('/').to_owned(),
            lines: text.lines().map(str::to_owned).collect(),
        })
    }
}

fn validate_volume_owner(
    volume: &serde_json::Value,
    bot_id: &str,
) -> Result<(), DockerRuntimeError> {
    let labels = volume.get("Labels").and_then(serde_json::Value::as_object);
    if !labels.is_some_and(|labels| {
        labels.get(MANAGED_LABEL).and_then(serde_json::Value::as_str) == Some("true")
            && labels.get(BOT_ID_LABEL).and_then(serde_json::Value::as_str) == Some(bot_id)
    }) {
        return Err(DockerRuntimeError::VolumeOwnership);
    }
    Ok(())
}

#[cfg(test)]
mod volume_ownership_tests {
    use super::*;

    #[test]
    fn accepts_only_volumes_owned_by_the_requested_bot() {
        let owned = serde_json::json!({"Labels": {
            "io.noscape.managed": "true",
            "io.noscape.bot-id": "bot-a"
        }});
        let foreign = serde_json::json!({"Labels": {
            "io.noscape.managed": "true",
            "io.noscape.bot-id": "bot-b"
        }});
        let unmanaged = serde_json::json!({"Labels": {
            "io.noscape.bot-id": "bot-a"
        }});
        let missing_labels = serde_json::json!({});
        let null_labels = serde_json::json!({"Labels": null});
        let malformed_labels = serde_json::json!({"Labels": {
            "io.noscape.managed": true,
            "io.noscape.bot-id": "bot-a"
        }});
        assert!(validate_volume_owner(&owned, "bot-a").is_ok());
        for invalid in [&foreign, &unmanaged, &missing_labels, &null_labels, &malformed_labels] {
            assert!(matches!(
                validate_volume_owner(invalid, "bot-a"),
                Err(DockerRuntimeError::VolumeOwnership)
            ));
        }
    }
}

fn serialize_container(container: DockerContainerSummary) -> ContainerSummary {
    let name = container
        .names
        .and_then(|names| names.into_iter().next())
        .unwrap_or_default()
        .trim_start_matches('/')
        .to_owned();
    let created = container.created.and_then(|timestamp| {
        chrono::DateTime::from_timestamp(timestamp, 0).map(|value| value.to_rfc3339())
    });
    let state = container.state.map(|value| value.to_string()).unwrap_or_else(|| "unknown".to_owned());
    ContainerSummary {
        id: container.id.unwrap_or_default().chars().take(12).collect(),
        name,
        image: container.image.unwrap_or_else(|| "unknown".to_owned()),
        status: container.status.unwrap_or_else(|| state.clone()),
        state,
        created,
    }
}


#[cfg(test)]
mod recovery_tests {
    use super::*;
    use axum::{
        body::Body,
        extract::State,
        http::{Request, Response, StatusCode},
        routing::any,
        Router,
    };
    use bollard::API_DEFAULT_VERSION;
    use std::{net::SocketAddr, sync::Arc};
    use tokio::{net::TcpListener, sync::Mutex};

    #[derive(Clone)]
    struct MockDockerState {
        calls: Arc<Mutex<Vec<String>>>,
        fail_candidate_removal: bool,
        invalidate_previous_owner: bool,
        previous_start_noop: bool,
    }

    async fn docker_api(
        State(state): State<MockDockerState>,
        request: Request<Body>,
    ) -> Response<Body> {
        let method = request.method().to_string();
        let path = request.uri().path().to_owned();
        state.calls.lock().await.push(format!("{method} {path}"));

        if method == "GET" && path.ends_with("/containers/candidate/json") {
            return json_response(
                StatusCode::OK,
                serde_json::json!({
                    "Id": "candidate",
                    "Config": {"Labels": {
                        "io.noscape.managed": "true",
                        "io.noscape.bot-id": "bot"
                    }},
                    "State": {"Status": "running"}
                }),
            );
        }

        if method == "DELETE" && path.ends_with("/containers/candidate") {
            if state.fail_candidate_removal {
                return json_response(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    serde_json::json!({"message": "injected candidate removal failure"}),
                );
            }
            return Response::builder()
                .status(StatusCode::NO_CONTENT)
                .body(Body::empty())
                .expect("valid mock response");
        }

        if method == "GET" && path.ends_with("/containers/previous/json") {
            let bot_id = if state.invalidate_previous_owner { "another-bot" } else { "bot" };
            return json_response(
                StatusCode::OK,
                serde_json::json!({
                    "Id": "previous",
                    "Config": {"Labels": {
                        "io.noscape.managed": "true",
                        "io.noscape.bot-id": bot_id
                    }},
                    "State": {"Status": if state.previous_start_noop { "exited" } else { "running" }}
                }),
            );
        }

        if method == "POST" && path.ends_with("/containers/previous/start") {
            return Response::builder()
                .status(StatusCode::NO_CONTENT)
                .body(Body::empty())
                .expect("valid mock response");
        }

        json_response(
            StatusCode::NOT_FOUND,
            serde_json::json!({"message": format!("unexpected Docker API request: {method} {path}")}),
        )
    }

    fn json_response(status: StatusCode, value: serde_json::Value) -> Response<Body> {
        Response::builder()
            .status(status)
            .header("content-type", "application/json")
            .body(Body::from(value.to_string()))
            .expect("valid mock response")
    }

    async fn run_recovery_case(
        fail_candidate_removal: bool,
        invalidate_previous_owner: bool,
        previous_start_noop: bool,
    ) -> (Result<(), DockerRuntimeError>, Vec<String>) {
        let calls = Arc::new(Mutex::new(Vec::new()));
        let state = MockDockerState {
            calls: calls.clone(),
            fail_candidate_removal,
            invalidate_previous_owner,
            previous_start_noop,
        };
        let app = Router::new().fallback(any(docker_api)).with_state(state);
        let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind mock Docker API");
        let address: SocketAddr = listener.local_addr().expect("mock address");
        let server = tokio::spawn(async move {
            axum::serve(listener, app).await.expect("mock Docker API server");
        });

        let client = Docker::connect_with_http(
            &format!("http://{address}"),
            4,
            API_DEFAULT_VERSION,
        )
        .expect("connect Bollard to mock Docker API");
        let runtime = DockerRuntime { client };
        let result = runtime
            .recover_failed_update("candidate", "previous", "bot", true)
            .await;

        server.abort();
        let recorded = calls.lock().await.clone();
        (result, recorded)
    }

    async fn run_install_cleanup_case(
        fail_candidate_removal: bool,
    ) -> (Result<(), DockerRuntimeError>, Vec<String>) {
        let calls = Arc::new(Mutex::new(Vec::new()));
        let state = MockDockerState {
            calls: calls.clone(),
            fail_candidate_removal,
            invalidate_previous_owner: false,
            previous_start_noop: false,
        };
        let app = Router::new().fallback(any(docker_api)).with_state(state);
        let listener = TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind mock Docker API");
        let address: SocketAddr = listener.local_addr().expect("mock address");
        let server = tokio::spawn(async move {
            axum::serve(listener, app).await.expect("mock Docker API server");
        });
        let client = Docker::connect_with_http(
            &format!("http://{address}"),
            4,
            API_DEFAULT_VERSION,
        )
        .expect("connect Bollard to mock Docker API");
        let runtime = DockerRuntime { client };
        let result = runtime.remove_failed_install_candidate("candidate").await;

        server.abort();
        let recorded = calls.lock().await.clone();
        (result, recorded)
    }

    #[tokio::test]
    async fn failed_install_candidate_cleanup_is_reported_as_recovery_failure() {
        let (result, calls) = run_install_cleanup_case(true).await;

        assert!(matches!(result, Err(DockerRuntimeError::RecoveryFailed)));
        assert!(calls.iter().any(|call| {
            call.starts_with("DELETE ") && call.contains("/containers/candidate")
        }));
    }

    #[tokio::test]
    async fn failed_install_candidate_is_removed_after_startup_failure() {
        let (result, calls) = run_install_cleanup_case(false).await;

        assert!(result.is_ok());
        assert!(calls.iter().any(|call| {
            call.starts_with("DELETE ") && call.contains("/containers/candidate")
        }));
    }

    async fn operation_failure_api(request: Request<Body>) -> Response<Body> {
        let method = request.method().to_string();
        let path = request.uri().path().to_owned();

        if method == "GET" && path.ends_with("/containers/managed/json") {
            return json_response(
                StatusCode::OK,
                serde_json::json!({
                    "Id": "managed",
                    "Name": "/noscape-managed",
                    "Config": {"Labels": {
                        "io.noscape.managed": "true",
                        "io.noscape.bot-id": "bot"
                    }},
                    "State": {"Status": "running"}
                }),
            );
        }

        if (method == "POST" && path.ends_with("/containers/managed/start"))
            || (method == "GET" && path.ends_with("/containers/managed/logs"))
        {
            return json_response(
                StatusCode::INTERNAL_SERVER_ERROR,
                serde_json::json!({"message": "injected operation failure"}),
            );
        }

        json_response(
            StatusCode::NOT_FOUND,
            serde_json::json!({"message": format!("unexpected Docker API request: {method} {path}")}),
        )
    }

    async fn run_operation_failure_case(logs: bool) -> Result<(), DockerRuntimeError> {
        let app = Router::new().fallback(any(operation_failure_api));
        let listener = TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind mock Docker API");
        let address = listener.local_addr().expect("mock address");
        let server = tokio::spawn(async move {
            axum::serve(listener, app).await.expect("mock Docker API server");
        });
        let client = Docker::connect_with_http(
            &format!("http://{address}"),
            4,
            API_DEFAULT_VERSION,
        )
        .expect("connect Bollard to mock Docker API");
        let runtime = DockerRuntime { client };
        let result = if logs {
            runtime.logs("managed", 10).await.map(|_| ())
        } else {
            runtime.act("managed", "start").await.map(|_| ())
        };
        server.abort();
        result
    }

    #[tokio::test]
    async fn container_action_failure_is_an_operation_error() {
        let result = run_operation_failure_case(false).await;
        assert!(matches!(result, Err(DockerRuntimeError::Operation(_))));
    }

    #[tokio::test]
    async fn container_log_failure_is_an_operation_error() {
        let result = run_operation_failure_case(true).await;
        assert!(matches!(result, Err(DockerRuntimeError::Operation(_))));
    }

    async fn run_docker_error_request(
        status: StatusCode,
        inspect: bool,
    ) -> Result<(), DockerRuntimeError> {
        let app = Router::new()
            .fallback(any(move || async move {
                json_response(status, serde_json::json!({"message": "injected Docker error"}))
            }));
        let listener = TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind mock Docker API");
        let address = listener.local_addr().expect("mock address");
        let server = tokio::spawn(async move {
            axum::serve(listener, app).await.expect("mock Docker API server");
        });
        let client = Docker::connect_with_http(
            &format!("http://{address}"),
            4,
            API_DEFAULT_VERSION,
        )
        .expect("connect Bollard to mock Docker API");
        let runtime = DockerRuntime { client };
        let result = if inspect {
            runtime.inspect_managed("container").await.map(|_| ())
        } else {
            runtime.list_managed().await.map(|_| ())
        };
        server.abort();
        result
    }

    #[tokio::test]
    async fn inspect_distinguishes_missing_container_from_daemon_failure() {
        let missing = run_docker_error_request(StatusCode::NOT_FOUND, true).await;
        assert!(matches!(missing, Err(DockerRuntimeError::NotFound(id)) if id == "container"));

        let unavailable = run_docker_error_request(StatusCode::INTERNAL_SERVER_ERROR, true).await;
        assert!(matches!(unavailable, Err(DockerRuntimeError::Unavailable(_))));
    }

    #[tokio::test]
    async fn container_listing_reports_daemon_failure_as_unavailable() {
        let result = run_docker_error_request(StatusCode::INTERNAL_SERVER_ERROR, false).await;
        assert!(matches!(result, Err(DockerRuntimeError::Unavailable(_))));
    }

    #[tokio::test]
    async fn candidate_cleanup_failure_does_not_skip_previous_container_restore() {
        let (result, calls) = run_recovery_case(true, false, false).await;

        assert!(matches!(result, Err(DockerRuntimeError::RecoveryFailed)));
        assert!(calls.iter().any(|call| call.starts_with("DELETE ") && call.contains("/containers/candidate")));
        assert!(calls.iter().any(|call| call.starts_with("GET ") && call.contains("/containers/previous/json")));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/previous/start")));
    }

    #[tokio::test]
    async fn previous_restore_failure_is_reported_after_candidate_cleanup() {
        let (result, calls) = run_recovery_case(false, true, false).await;

        assert!(matches!(result, Err(DockerRuntimeError::RecoveryFailed)));
        assert!(calls.iter().any(|call| call.starts_with("DELETE ") && call.contains("/containers/candidate")));
        assert!(calls.iter().any(|call| call.starts_with("GET ") && call.contains("/containers/previous/json")));
        assert!(!calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/previous/start")));
    }

    #[tokio::test]
    async fn previous_restore_must_be_running_after_successful_start_request() {
        let (result, calls) = run_recovery_case(false, false, true).await;

        assert!(matches!(result, Err(DockerRuntimeError::RecoveryFailed)));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/previous/start")));
        assert!(calls.iter().filter(|call| call.starts_with("GET ") && call.contains("/containers/previous/json")).count() >= 2);
    }
}


#[cfg(test)]
mod rollback_recovery_tests {
    use super::*;
    use axum::{
        body::Body,
        extract::State,
        http::{Request, Response, StatusCode},
        routing::any,
        Router,
    };
    use bollard::API_DEFAULT_VERSION;
    use std::{net::SocketAddr, sync::Arc};
    use tokio::{net::TcpListener, sync::Mutex};

    #[derive(Clone)]
    struct MockRollbackState {
        calls: Arc<Mutex<Vec<String>>>,
        fail_current_restore: bool,
        previous_remains_running: bool,
        previous_stop_attempted: Arc<Mutex<bool>>,
        fail_previous_stop: bool,
    }

    async fn rollback_api(
        State(state): State<MockRollbackState>,
        request: Request<Body>,
    ) -> Response<Body> {
        let method = request.method().to_string();
        let path = request.uri().path().to_owned();
        state.calls.lock().await.push(format!("{method} {path}"));

        if method == "GET" && path.ends_with("/containers/current/json") {
            return rollback_json(StatusCode::OK, serde_json::json!({
                "Id": "current",
                "Config": {"Labels": {
                    "io.noscape.managed": "true",
                    "io.noscape.bot-id": "bot",
                    "io.noscape.bot-version": "2.0.0",
                    "io.noscape.image-digest": "sha256:new"
                }},
                "State": {"Status": "running"}
            }));
        }

        if method == "GET" && path.ends_with("/containers/previous/json") {
            return rollback_json(StatusCode::OK, serde_json::json!({
                "Id": "previous",
                "Config": {"Labels": {
                    "io.noscape.managed": "true",
                    "io.noscape.bot-id": "bot",
                    "io.noscape.bot-version": "1.0.0",
                    "io.noscape.image-digest": "sha256:old"
                }},
                "State": {"Status": if state.previous_remains_running && *state.previous_stop_attempted.lock().await { "running" } else { "exited" }}
            }));
        }

        if method == "POST" && path.ends_with("/containers/current/stop") {
            return rollback_empty(StatusCode::NO_CONTENT);
        }

        if method == "POST" && path.ends_with("/containers/previous/start") {
            return rollback_json(
                StatusCode::INTERNAL_SERVER_ERROR,
                serde_json::json!({"message": "injected previous deployment start failure"}),
            );
        }

        if method == "POST" && path.ends_with("/containers/previous/stop") {
            *state.previous_stop_attempted.lock().await = true;
            if state.fail_previous_stop {
                return rollback_json(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    serde_json::json!({"message": "injected previous deployment stop failure"}),
                );
            }
            return rollback_empty(StatusCode::NO_CONTENT);
        }

        if method == "POST" && path.ends_with("/containers/current/start") {
            if state.fail_current_restore {
                return rollback_json(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    serde_json::json!({"message": "injected current deployment restore failure"}),
                );
            }
            return rollback_empty(StatusCode::NO_CONTENT);
        }

        rollback_json(
            StatusCode::NOT_FOUND,
            serde_json::json!({"message": format!("unexpected Docker API request: {method} {path}")}),
        )
    }

    fn rollback_json(status: StatusCode, value: serde_json::Value) -> Response<Body> {
        Response::builder()
            .status(status)
            .header("content-type", "application/json")
            .body(Body::from(value.to_string()))
            .expect("valid mock response")
    }

    fn rollback_empty(status: StatusCode) -> Response<Body> {
        Response::builder()
            .status(status)
            .body(Body::empty())
            .expect("valid mock response")
    }

    async fn run_rollback_failure_case(
        fail_current_restore: bool,
        previous_remains_running: bool,
        fail_previous_stop: bool,
    ) -> (Result<(), DockerRuntimeError>, Vec<String>) {
        let calls = Arc::new(Mutex::new(Vec::new()));
        let app = Router::new()
            .fallback(any(rollback_api))
            .with_state(MockRollbackState {
                calls: calls.clone(),
                fail_current_restore,
                previous_remains_running,
                previous_stop_attempted: Arc::new(Mutex::new(false)),
                fail_previous_stop,
            });
        let listener = TcpListener::bind("127.0.0.1:0")
            .await
            .expect("bind mock Docker API");
        let address: SocketAddr = listener.local_addr().expect("mock address");
        let server = tokio::spawn(async move {
            axum::serve(listener, app).await.expect("mock Docker API server");
        });

        let client = Docker::connect_with_http(
            &format!("http://{address}"),
            4,
            API_DEFAULT_VERSION,
        )
        .expect("connect Bollard to mock Docker API");
        let runtime = DockerRuntime { client };
        let result = runtime.rollback_bot(
            "bot",
            DeploymentIdentity {
                container_id: "current",
                version: "2.0.0",
                image_digest: "sha256:new",
            },
            DeploymentIdentity {
                container_id: "previous",
                version: "1.0.0",
                image_digest: "sha256:old",
            },
        ).await;

        server.abort();
        let recorded = calls.lock().await.clone();
        (result, recorded)
    }

    #[tokio::test]
    async fn rollback_start_failure_restores_current_deployment() {
        let (result, calls) = run_rollback_failure_case(false, false, false).await;

        assert!(matches!(result, Err(DockerRuntimeError::Operation(_))));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/current/stop")));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/previous/start")));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/previous/stop")));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/current/start")));
    }

    #[tokio::test]
    async fn rollback_reports_recovery_failed_when_current_restore_also_fails() {
        let (result, calls) = run_rollback_failure_case(true, false, false).await;

        assert!(matches!(result, Err(DockerRuntimeError::RecoveryFailed)));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/previous/start")));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/current/start")));
    }

    #[tokio::test]
    async fn rollback_reports_recovery_failed_when_previous_container_keeps_running() {
        let (result, calls) = run_rollback_failure_case(false, true, true).await;

        assert!(matches!(result, Err(DockerRuntimeError::RecoveryFailed)));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/previous/stop")));
        assert!(calls.iter().any(|call| call.starts_with("GET ") && call.contains("/containers/previous/json")));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/current/start")));
    }
}

#[cfg(test)]
mod failed_update_recovery_tests {
    use super::*;
    use axum::{
        body::Body,
        extract::State,
        http::{Request, Response, StatusCode},
        routing::any,
        Router,
    };
    use bollard::API_DEFAULT_VERSION;
    use std::{net::SocketAddr, sync::Arc};
    use tokio::{net::TcpListener, sync::Mutex};

    #[derive(Clone)]
    struct StateData {
        calls: Arc<Mutex<Vec<String>>>,
        candidate_stopped: Arc<Mutex<bool>>,
        previous_started: Arc<Mutex<bool>>,
    }

    async fn docker_api(
        State(state): State<StateData>,
        request: Request<Body>,
    ) -> Response<Body> {
        let method = request.method().to_string();
        let path = request.uri().path().to_owned();
        state.calls.lock().await.push(format!("{method} {path}"));

        if method == "GET" && path.ends_with("/containers/candidate/json") {
            let stopped = *state.candidate_stopped.lock().await;
            return json_response(StatusCode::OK, serde_json::json!({
                "Id": "candidate",
                "Config": { "Labels": {
                    "io.noscape.managed": "true",
                    "io.noscape.bot-id": "bot"
                }},
                "State": { "Status": if stopped { "exited" } else { "running" } }
            }));
        }
        if method == "GET" && path.ends_with("/containers/previous/json") {
            let started = *state.previous_started.lock().await;
            return json_response(StatusCode::OK, serde_json::json!({
                "Id": "previous",
                "Config": { "Labels": {
                    "io.noscape.managed": "true",
                    "io.noscape.bot-id": "bot"
                }},
                "State": { "Status": if started { "running" } else { "exited" } }
            }));
        }
        if method == "DELETE" && path.ends_with("/containers/candidate") {
            return json_response(StatusCode::INTERNAL_SERVER_ERROR,
                serde_json::json!({"message":"injected remove failure"}));
        }
        if method == "POST" && path.ends_with("/containers/candidate/stop") {
            *state.candidate_stopped.lock().await = true;
            return empty_response(StatusCode::NO_CONTENT);
        }
        if method == "POST" && path.ends_with("/containers/previous/start") {
            *state.previous_started.lock().await = true;
            return empty_response(StatusCode::NO_CONTENT);
        }
        json_response(StatusCode::NOT_FOUND,
            serde_json::json!({"message": format!("unexpected request: {method} {path}")}))
    }

    fn json_response(status: StatusCode, value: serde_json::Value) -> Response<Body> {
        Response::builder()
            .status(status)
            .header("content-type", "application/json")
            .body(Body::from(value.to_string()))
            .expect("valid mock response")
    }

    fn empty_response(status: StatusCode) -> Response<Body> {
        Response::builder().status(status).body(Body::empty())
            .expect("valid mock response")
    }

    #[tokio::test]
    async fn failed_candidate_removal_still_stops_candidate_and_restores_previous() {
        let state = StateData {
            calls: Arc::new(Mutex::new(Vec::new())),
            candidate_stopped: Arc::new(Mutex::new(false)),
            previous_started: Arc::new(Mutex::new(false)),
        };
        let app = Router::new().fallback(any(docker_api)).with_state(state.clone());
        let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind mock Docker API");
        let address: SocketAddr = listener.local_addr().expect("mock address");
        let server = tokio::spawn(async move {
            axum::serve(listener, app).await.expect("mock Docker API server");
        });
        let client = Docker::connect_with_http(
            &format!("http://{address}"), 4, API_DEFAULT_VERSION,
        ).expect("connect Bollard to mock Docker API");
        let runtime = DockerRuntime { client };

        let result = runtime.recover_failed_update("candidate", "previous", "bot", true).await;

        assert!(matches!(result, Err(DockerRuntimeError::RecoveryFailed)));
        assert!(*state.candidate_stopped.lock().await);
        assert!(*state.previous_started.lock().await);
        let calls = state.calls.lock().await.clone();
        assert!(calls.iter().any(|call| call.starts_with("DELETE ") && call.contains("/containers/candidate")));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/candidate/stop")));
        assert!(calls.iter().any(|call| call.starts_with("POST ") && call.contains("/containers/previous/start")));
        server.abort();
    }
}
