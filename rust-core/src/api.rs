use crate::{
    docker::{ContainerAction, ContainerLogs, ContainerSummary, DeploymentIdentity, DockerRuntime, DockerRuntimeError},
    deployment::{try_lock_bot, try_lock_bot_file, validate_environment, merge_update_environment, DeploymentError},
    store::{DeploymentHistoryEntry, DeploymentRecord, DeploymentStore, DeploymentWrite, StoreError},
    releases::{GitHubReleaseClient, ReleaseError, ReleaseInfo},
    manifest::BotManifest,
};
use axum::{
    extract::{Path, Query, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{
    collections::{HashMap, HashSet},
    fs,
    path::{Path as FsPath, PathBuf},
    sync::Arc,
};

#[derive(Clone)]
pub struct AppState {
    pub docker: Arc<DockerRuntime>,
    pub manifest_dir: PathBuf,
    pub lock_dir: PathBuf,
    pub store: Arc<DeploymentStore>,
    pub releases: Arc<GitHubReleaseClient>,
}

pub fn router(state: AppState) -> Router {
    Router::new()
        .route("/api/v1/health", get(health))
        .route("/api/v1/bots", get(list_bots))
        .route("/api/v1/bots/{bot_id}", get(get_bot))
        .route("/api/v1/bots/{bot_id}/deployment", get(get_bot_deployment))
        .route("/api/v1/bots/{bot_id}/history", get(get_bot_history))
        .route("/api/v1/bots/{bot_id}/releases", get(list_bot_releases))
        .route("/api/v1/bots/{bot_id}/install", post(install_bot))
        .route("/api/v1/bots/{bot_id}/configuration", post(update_bot_configuration))
        .route("/api/v1/bots/{bot_id}/update", post(update_bot))
        .route("/api/v1/bots/{bot_id}/rollback", post(rollback_bot))
        .route("/api/v1/containers", get(list_containers))
        .route("/api/v1/containers/{container_id}/start", post(start_container))
        .route("/api/v1/containers/{container_id}/stop", post(stop_container))
        .route("/api/v1/containers/{container_id}/restart", post(restart_container))
        .route("/api/v1/containers/{container_id}/logs", get(container_logs))
        .with_state(state)
}

#[derive(serde::Serialize)]
struct HealthResponse {
    status: &'static str,
    version: &'static str,
    docker: &'static str,
}

async fn health(State(state): State<AppState>) -> Json<HealthResponse> {
    let available = state.docker.ping().await;
    Json(HealthResponse {
        status: if available { "ok" } else { "degraded" },
        version: env!("CARGO_PKG_VERSION"),
        docker: if available { "available" } else { "unavailable" },
    })
}

fn load_manifests(directory: &FsPath) -> Result<Vec<BotManifest>, ApiError> {
    if !directory.exists() {
        return Ok(Vec::new());
    }
    if !directory.is_dir() {
        return Err(ApiError::new(
            StatusCode::SERVICE_UNAVAILABLE,
            "Bot manifest path must be a directory",
        ));
    }
    let entries = fs::read_dir(directory).map_err(|_| {
        ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "Bot manifest catalogue is unavailable")
    })?;
    let mut manifests = Vec::new();
    let mut bot_ids = HashSet::new();

    for entry in entries {
        let entry = entry.map_err(|_| {
            ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "Unable to read bot manifest catalogue")
        })?;
        let file_type = entry.file_type().map_err(|_| {
            ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "Unable to inspect bot manifest")
        })?;
        if file_type.is_symlink() || !file_type.is_file() {
            continue;
        }
        if entry.path().extension().and_then(|value| value.to_str()) != Some("json") {
            continue;
        }

        let file_name = entry.file_name();
        let bytes = fs::read(entry.path()).map_err(|_| {
            ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "Unable to read bot manifest")
        })?;
        let manifest: BotManifest = serde_json::from_slice(&bytes).map_err(|_| {
            ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "A bot manifest contains invalid data")
        })?;
        manifest.validate().map_err(|_| {
            ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "A bot manifest failed validation")
        })?;
        if !bot_ids.insert(manifest.bot_id.clone()) {
            return Err(ApiError::new(
                StatusCode::SERVICE_UNAVAILABLE,
                "Duplicate bot ID in manifest catalogue",
            ));
        }
        manifests.push((file_name, manifest));
    }

    // Match Python ManifestRegistry.list(), which orders entries by JSON filename.
    manifests.sort_by(|left, right| left.0.cmp(&right.0));
    Ok(manifests.into_iter().map(|(_, manifest)| manifest).collect())
}

async fn list_bots(State(state): State<AppState>) -> Result<Json<Vec<BotManifest>>, ApiError> {
    Ok(Json(load_manifests(&state.manifest_dir)?))
}

async fn get_bot(
    State(state): State<AppState>,
    Path(bot_id): Path<String>,
) -> Result<Json<BotManifest>, ApiError> {
    let manifests = load_manifests(&state.manifest_dir)?;
    manifests
        .into_iter()
        .find(|manifest| manifest.bot_id == bot_id)
        .map(Json)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not found: {bot_id}")))
}

async fn get_bot_deployment(
    State(state): State<AppState>,
    Path(bot_id): Path<String>,
) -> Result<Json<crate::store::DeploymentRecord>, ApiError> {
    load_manifests(&state.manifest_dir)?
        .into_iter()
        .find(|manifest| manifest.bot_id == bot_id)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not found: {bot_id}")))?;
    state.store.get_current(&bot_id).await
        .map_err(ApiError::from_store)?
        .map(Json)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, "Bot has no deployment"))
}

#[derive(Deserialize)]
struct HistoryQuery {
    limit: Option<u32>,
}

async fn get_bot_history(
    State(state): State<AppState>,
    Path(bot_id): Path<String>,
    query: Result<Query<HistoryQuery>, axum::extract::rejection::QueryRejection>,
) -> Result<Json<Vec<DeploymentHistoryEntry>>, ApiError> {
    let Query(query) = query.map_err(|_| {
        ApiError::new(StatusCode::UNPROCESSABLE_ENTITY, "Invalid query parameters")
    })?;
    load_manifests(&state.manifest_dir)?
        .into_iter()
        .find(|manifest| manifest.bot_id == bot_id)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not found: {bot_id}")))?;
    let limit = query.limit.unwrap_or(20);
    if !(1..=100).contains(&limit) {
        return Err(ApiError::new(StatusCode::UNPROCESSABLE_ENTITY, "limit must be between 1 and 100"));
    }
    state.store.list_history(&bot_id, limit).await
        .map(Json)
        .map_err(ApiError::from_store)
}

#[derive(Deserialize)]
struct ReleasesQuery {
    include_prereleases: Option<bool>,
}

async fn list_bot_releases(
    State(state): State<AppState>,
    Path(bot_id): Path<String>,
    query: Result<Query<ReleasesQuery>, axum::extract::rejection::QueryRejection>,
) -> Result<Json<Vec<ReleaseInfo>>, ApiError> {
    let Query(query) = query.map_err(|_| {
        ApiError::new(StatusCode::UNPROCESSABLE_ENTITY, "Invalid query parameters")
    })?;
    let manifest = load_manifests(&state.manifest_dir)?
        .into_iter()
        .find(|manifest| manifest.bot_id == bot_id)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not found: {bot_id}")))?;
    let repository = manifest.release_repository.as_deref().ok_or_else(|| {
        ApiError::new(StatusCode::CONFLICT, "No release_repository configured for this bot")
    })?;
    let current = state.store.get_current(&bot_id).await.map_err(ApiError::from_store)?;
    let current_version = current.map(|deployment| deployment.version)
        .unwrap_or_else(|| manifest.version.clone());
    state.releases.list_releases(
        repository,
        &bot_id,
        &current_version,
        query.include_prereleases.unwrap_or(false),
    ).await.map(Json).map_err(ApiError::from_release)
}


#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct InstallRequest {
    #[serde(default)]
    environment: HashMap<String, String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct UpdateRequest {
    version: String,
    #[serde(default)]
    environment: HashMap<String, String>,
}

#[derive(Serialize)]
struct BotInstallResponse {
    bot_id: String,
    container_id: String,
    name: String,
    version: String,
    image_digest: String,
    state: String,
}

impl From<crate::docker::InstalledBot> for BotInstallResponse {
    fn from(bot: crate::docker::InstalledBot) -> Self {
        Self {
            bot_id: bot.bot_id,
            container_id: bot.container_id,
            name: bot.container_name,
            version: bot.version,
            image_digest: bot.image_digest,
            state: bot.state,
        }
    }
}

fn validate_core_compatibility(manifest: &BotManifest) -> Result<(), ApiError> {
    let required = semver::Version::parse(&manifest.min_core_version).map_err(|_| {
        ApiError::new(StatusCode::SERVICE_UNAVAILABLE, "Bot manifest has an invalid minimum Core version")
    })?;
    let current = semver::Version::parse(env!("CARGO_PKG_VERSION"))
        .expect("Cargo package version must be valid semantic version");
    if current < required {
        return Err(ApiError::new(
            StatusCode::CONFLICT,
            format!(
                "Bot requires Noscape Core {}, but this Core is {}",
                required, current
            ),
        ));
    }
    Ok(())
}

fn validate_release_version(version: &str) -> Result<(), ApiError> {
    static RELEASE_VERSION: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let version_pattern = RELEASE_VERSION.get_or_init(|| {
        regex::Regex::new(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
            .expect("constant release version regex")
    });
    if version_pattern.is_match(version) {
        Ok(())
    } else {
        Err(ApiError::new(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Version must use the supported semantic version format",
        ))
    }
}

fn manifest_for_release(
    manifest: &BotManifest,
    version: &str,
    releases: &[ReleaseInfo],
) -> Result<BotManifest, ApiError> {
    validate_release_version(version)?;
    if !releases.iter().any(|release| release.version == version && !release.prerelease) {
        return Err(ApiError::new(
            StatusCode::NOT_FOUND,
            format!("Published stable release not found: {version}"),
        ));
    }

    let mut target = manifest.clone();
    target.version = version.to_owned();
    target.image = format!("ghcr.io/vzsca/{}:{version}", manifest.bot_id);
    target.validate().map_err(|_| {
        ApiError::new(StatusCode::UNPROCESSABLE_ENTITY, "Published release version is invalid")
    })?;
    Ok(target)
}

async fn install_bot(
    State(state): State<AppState>,
    Path(bot_id): Path<String>,
    Json(request): Json<InstallRequest>,
) -> Result<(StatusCode, Json<BotInstallResponse>), ApiError> {
    // Match Python Core's validation precedence: an unavailable release is
    // reported before checking whether another operation currently holds the lock.
    let manifest = load_manifests(&state.manifest_dir)?
        .into_iter()
        .find(|manifest| manifest.bot_id == bot_id)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not found: {bot_id}")))?;
    if !manifest.installable {
        return Err(ApiError::new(
            StatusCode::CONFLICT,
            manifest.availability_note.as_deref().unwrap_or("Bot release is not available"),
        ));
    }
    let _operation = try_lock_bot(&bot_id).map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    let _persistent_operation = try_lock_bot_file(&state.lock_dir, &bot_id)
        .map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    validate_core_compatibility(&manifest)?;
    let environment = validate_environment(&manifest, &request.environment)
        .map_err(ApiError::from_deployment)?;

    if state.store.get_current(&bot_id).await.map_err(ApiError::from_store)?.is_some() {
        return Err(ApiError::new(StatusCode::CONFLICT, "Bot already has a recorded deployment"));
    }

    let installed = state.docker.install_bot(&manifest, &environment)
        .await.map_err(ApiError::from_docker)?;
    let write = DeploymentWrite {
        bot_id: &installed.bot_id,
        container_id: &installed.container_id,
        container_name: &installed.container_name,
        version: &installed.version,
        image: &installed.image,
        image_digest: &installed.image_digest,
        volume_names: &installed.volume_names,
        status: &installed.state,
        action: "install",
    };
    if let Err(error) = state.store.record_deployment(write).await {
        tracing::error!(error = %error, bot_id = %bot_id, "Installed container could not be recorded");
        match state.docker.remove_bot_container(&installed.container_id, &bot_id).await {
            Ok(()) | Err(DockerRuntimeError::NotFound(_)) => {
                if let Err(cleanup_error) = state.docker.cleanup_failed_install_volumes(
                    &installed.volume_names,
                    &installed.bot_id,
                    &installed.install_operation_id,
                ).await {
                    tracing::error!(error = %cleanup_error, bot_id = %bot_id, "Failed to clean up install volumes after state write failure");
                    return Err(ApiError::from_docker(DockerRuntimeError::RecoveryFailed));
                }
                return Err(ApiError::new(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Deployment state could not be saved; the unrecorded container and unused install volumes were removed",
                ));
            }
            Err(cleanup_error) => {
                tracing::error!(error = %cleanup_error, bot_id = %bot_id, "Failed to clean up unrecorded bot container");
                return Err(ApiError::from_docker(DockerRuntimeError::RecoveryFailed));
            }
        }
    }
    Ok((StatusCode::CREATED, Json(installed.into())))
}


async fn update_deployment_locked(
    state: &AppState,
    bot_id: &str,
    target_manifest: BotManifest,
    current: DeploymentRecord,
    supplied_environment: HashMap<String, String>,
) -> Result<Json<BotInstallResponse>, ApiError> {
    validate_core_compatibility(&target_manifest)?;
    if current.version == target_manifest.version && supplied_environment.is_empty() {
        return Err(ApiError::new(
            StatusCode::CONFLICT,
            "The requested bot version is already installed; provide configuration changes to recreate it",
        ));
    }

    let existing_environment = state.docker.deployment_environment(
        &current.container_id, bot_id, &current.version, &current.image_digest,
    ).await.map_err(ApiError::from_docker)?;
    let environment = merge_update_environment(
        &target_manifest,
        &existing_environment,
        &supplied_environment,
    ).map_err(ApiError::from_deployment)?;

    let updated = state.docker.update_bot(
        &target_manifest,
        &current.container_id,
        &current.version,
        &current.image_digest,
        &environment,
    ).await.map_err(ApiError::from_docker)?;
    let write = DeploymentWrite {
        bot_id: &updated.bot_id,
        container_id: &updated.container_id,
        container_name: &updated.container_name,
        version: &updated.version,
        image: &updated.image,
        image_digest: &updated.image_digest,
        volume_names: &updated.volume_names,
        status: &updated.state,
        action: "update",
    };
    if let Err(error) = state.store.record_deployment(write).await {
        tracing::error!(error = %error, bot_id = %bot_id, "Updated deployment could not be recorded");
        if let Err(recovery_error) = state.docker.recover_failed_update(
            &updated.container_id,
            &current.container_id,
            bot_id,
            current.status == "running",
        ).await {
            tracing::error!(error = %recovery_error, bot_id = %bot_id, "Update recovery failed");
            return Err(ApiError::from_docker(DockerRuntimeError::RecoveryFailed));
        }
        return Err(ApiError::new(
            StatusCode::SERVICE_UNAVAILABLE,
            "Deployment state could not be saved; the previous deployment was restored",
        ));
    }
    Ok(Json(updated.into()))
}

async fn update_bot(
    State(state): State<AppState>,
    Path(bot_id): Path<String>,
    Json(request): Json<UpdateRequest>,
) -> Result<Json<BotInstallResponse>, ApiError> {
    let _operation = try_lock_bot(&bot_id).map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    let _persistent_operation = try_lock_bot_file(&state.lock_dir, &bot_id)
        .map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    validate_release_version(&request.version)?;
    let manifest = load_manifests(&state.manifest_dir)?
        .into_iter()
        .find(|manifest| manifest.bot_id == bot_id)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not found: {bot_id}")))?;
    let current = state.store.get_current(&bot_id).await
        .map_err(ApiError::from_store)?
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not installed: {bot_id}")))?;

    let repository = manifest.release_repository.as_deref().ok_or_else(|| {
        ApiError::new(StatusCode::CONFLICT, "No release_repository configured for this bot")
    })?;
    let releases = state.releases.list_releases(
        repository,
        &bot_id,
        &current.version,
        false,
    ).await.map_err(ApiError::from_release)?;
    let target_manifest = manifest_for_release(&manifest, &request.version, &releases)?;

    update_deployment_locked(
        &state,
        &bot_id,
        target_manifest,
        current,
        request.environment,
    ).await
}

async fn update_bot_configuration(
    State(state): State<AppState>,
    Path(bot_id): Path<String>,
    Json(request): Json<InstallRequest>,
) -> Result<Json<BotInstallResponse>, ApiError> {
    if request.environment.is_empty() {
        return Err(ApiError::new(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Provide at least one configuration value to change",
        ));
    }
    let _operation = try_lock_bot(&bot_id).map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    let _persistent_operation = try_lock_bot_file(&state.lock_dir, &bot_id)
        .map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    let mut manifest = load_manifests(&state.manifest_dir)?
        .into_iter()
        .find(|manifest| manifest.bot_id == bot_id)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not found: {bot_id}")))?;
    let current = state.store.get_current(&bot_id).await
        .map_err(ApiError::from_store)?
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, "Bot has no deployment"))?;

    // Configuration changes recreate the active release; never fall back to
    // the older version and image declared in the static manifest.
    manifest.version = current.version.clone();
    manifest.image = current.image.clone();

    update_deployment_locked(
        &state,
        &bot_id,
        manifest,
        current,
        request.environment,
    ).await
}

async fn rollback_bot(
    State(state): State<AppState>,
    Path(bot_id): Path<String>,
) -> Result<Json<BotInstallResponse>, ApiError> {
    let _operation = try_lock_bot(&bot_id).map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    let _persistent_operation = try_lock_bot_file(&state.lock_dir, &bot_id)
        .map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    load_manifests(&state.manifest_dir)?
        .into_iter()
        .find(|manifest| manifest.bot_id == bot_id)
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not found: {bot_id}")))?;
    let current = state.store.get_current(&bot_id).await
        .map_err(ApiError::from_store)?
        .ok_or_else(|| ApiError::new(StatusCode::NOT_FOUND, format!("Bot not installed: {bot_id}")))?;
    let previous = state.store.get_previous(&bot_id, &current.container_id).await
        .map_err(ApiError::from_store)?
        .ok_or_else(|| ApiError::new(StatusCode::CONFLICT, format!("No rollback available: {bot_id}")))?;

    state.docker.rollback_bot(
        &bot_id,
        DeploymentIdentity { container_id: &current.container_id, version: &current.version, image_digest: &current.image_digest },
        DeploymentIdentity { container_id: &previous.container_id, version: &previous.version, image_digest: &previous.image_digest },
    ).await.map_err(ApiError::from_docker)?;

    let result = crate::docker::InstalledBot {
        bot_id: bot_id.clone(),
        container_id: previous.container_id.clone(),
        container_name: previous.container_name.clone(),
        version: previous.version.clone(),
        image: previous.image.clone(),
        image_digest: previous.image_digest.clone(),
        volume_names: previous.volume_names.clone(),
        state: "running".to_owned(),
        install_operation_id: String::new(),
    };
    let write = DeploymentWrite {
        bot_id: &result.bot_id,
        container_id: &result.container_id,
        container_name: &result.container_name,
        version: &result.version,
        image: &result.image,
        image_digest: &result.image_digest,
        volume_names: &result.volume_names,
        status: &result.state,
        action: "rollback",
    };
    if let Err(error) = state.store.record_deployment(write).await {
        tracing::error!(error = %error, bot_id = %bot_id, "Rollback state could not be recorded");
        if let Err(recovery_error) = state.docker.rollback_bot(
            &bot_id,
            DeploymentIdentity { container_id: &previous.container_id, version: &previous.version, image_digest: &previous.image_digest },
            DeploymentIdentity { container_id: &current.container_id, version: &current.version, image_digest: &current.image_digest },
        ).await {
            tracing::error!(error = %recovery_error, bot_id = %bot_id, "Rollback recovery failed");
            return Err(ApiError::from_docker(DockerRuntimeError::RecoveryFailed));
        }
        return Err(ApiError::new(
            StatusCode::SERVICE_UNAVAILABLE,
            "Rollback state could not be saved; the previous deployment was restored",
        ));
    }
    Ok(Json(result.into()))
}

async fn list_containers(
    State(state): State<AppState>,
) -> Result<Json<Vec<ContainerSummary>>, ApiError> {
    state
        .docker
        .list_managed()
        .await
        .map(Json)
        .map_err(ApiError::from_docker)
}

async fn start_container(
    State(state): State<AppState>,
    Path(container_id): Path<String>,
) -> Result<Json<ContainerAction>, ApiError> {
    let bot_id = state.docker.managed_bot_id(&container_id).await
        .map_err(ApiError::from_docker)?;
    let _operation = try_lock_bot(&bot_id).map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    let _persistent_operation = try_lock_bot_file(&state.lock_dir, &bot_id)
        .map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    state.docker.act(&container_id, "start").await.map(Json).map_err(ApiError::from_docker)
}

async fn stop_container(
    State(state): State<AppState>,
    Path(container_id): Path<String>,
) -> Result<Json<ContainerAction>, ApiError> {
    let bot_id = state.docker.managed_bot_id(&container_id).await
        .map_err(ApiError::from_docker)?;
    let _operation = try_lock_bot(&bot_id).map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    let _persistent_operation = try_lock_bot_file(&state.lock_dir, &bot_id)
        .map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    state.docker.act(&container_id, "stop").await.map(Json).map_err(ApiError::from_docker)
}

async fn restart_container(
    State(state): State<AppState>,
    Path(container_id): Path<String>,
) -> Result<Json<ContainerAction>, ApiError> {
    let bot_id = state.docker.managed_bot_id(&container_id).await
        .map_err(ApiError::from_docker)?;
    let _operation = try_lock_bot(&bot_id).map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    let _persistent_operation = try_lock_bot_file(&state.lock_dir, &bot_id)
        .map_err(|error| ApiError::from_deployment_for_bot(error, &bot_id))?;
    state.docker.act(&container_id, "restart").await.map(Json).map_err(ApiError::from_docker)
}

#[derive(Deserialize)]
struct LogsQuery {
    tail: Option<u64>,
}

async fn container_logs(
    State(state): State<AppState>,
    Path(container_id): Path<String>,
    query: Result<Query<LogsQuery>, axum::extract::rejection::QueryRejection>,
) -> Result<Json<ContainerLogs>, ApiError> {
    let Query(query) = query.map_err(|_| {
        ApiError::new(StatusCode::UNPROCESSABLE_ENTITY, "Invalid query parameters")
    })?;
    let tail = query.tail.unwrap_or(200);
    if !(1..=1000).contains(&tail) {
        return Err(ApiError::new(
            StatusCode::UNPROCESSABLE_ENTITY,
            "tail must be between 1 and 1000",
        ));
    }
    state.docker.logs(&container_id, tail).await.map(Json).map_err(ApiError::from_docker)
}

#[derive(Debug)]
struct ApiError {
    status: StatusCode,
    detail: String,
}

impl ApiError {
    fn new(status: StatusCode, detail: impl Into<String>) -> Self {
        Self { status, detail: detail.into() }
    }

    fn from_deployment_for_bot(error: DeploymentError, bot_id: &str) -> Self {
        match error {
            DeploymentError::OperationInProgress => Self::new(
                StatusCode::CONFLICT,
                format!("Bot operation already in progress: {bot_id}"),
            ),
            other => Self::from_deployment(other),
        }
    }

    fn from_deployment(error: DeploymentError) -> Self {
        match error {
            DeploymentError::NotInstallable => Self::new(StatusCode::CONFLICT, "Bot is not installable"),
            DeploymentError::UndeclaredEnvironment(_) | DeploymentError::InvalidEnvironment(_) =>
                Self::new(StatusCode::UNPROCESSABLE_ENTITY, "Bot configuration contains an invalid setting"),
            DeploymentError::MissingRequiredEnvironment(_) =>
                Self::new(StatusCode::UNPROCESSABLE_ENTITY, "A required bot setting is missing"),
            DeploymentError::OperationInProgress =>
                Self::new(StatusCode::CONFLICT, "Another operation is already running for this bot"),
            DeploymentError::LockUnavailable =>
                Self::new(StatusCode::SERVICE_UNAVAILABLE, "Bot operation locking is unavailable"),
            DeploymentError::VolumeContractChanged =>
                Self::new(StatusCode::CONFLICT, "Persistent volume definitions changed; automatic update is blocked"),
        }
    }

    fn from_release(error: ReleaseError) -> Self {
        match error {
            ReleaseError::InvalidRepository => Self::new(
                StatusCode::BAD_GATEWAY,
                "Release repository must be in the vzsca namespace",
            ),
            ReleaseError::RepositoryNotFound(repository) => Self::new(
                StatusCode::BAD_GATEWAY,
                format!("GitHub release repository is unavailable: {repository}"),
            ),
            ReleaseError::Request(error) => {
                let detail = error.status().map_or_else(
                    || "Unable to retrieve GitHub Releases".to_owned(),
                    |status| format!("GitHub Releases request failed with HTTP {}", status.as_u16()),
                );
                Self::new(StatusCode::BAD_GATEWAY, detail)
            }
            ReleaseError::InvalidResponse | ReleaseError::InvalidApiBase =>
                Self::new(StatusCode::BAD_GATEWAY, "Unable to retrieve GitHub Releases"),
        }
    }

    fn from_store(error: StoreError) -> Self {
        tracing::error!(error = %error, "SQLite deployment read failed");
        Self::new(StatusCode::SERVICE_UNAVAILABLE, "Deployment state is unavailable")
    }

    fn from_docker(error: DockerRuntimeError) -> Self {
        match error {
            DockerRuntimeError::NotFound(container_id) => Self::new(
                StatusCode::NOT_FOUND,
                format!("Container not found: {container_id}"),
            ),
            DockerRuntimeError::NotManaged => Self::new(
                StatusCode::FORBIDDEN,
                "Container is not managed by Noscape",
            ),
            DockerRuntimeError::AlreadyInstalled => Self::new(StatusCode::CONFLICT, "Bot is already installed"),
            DockerRuntimeError::UnsupportedAction => Self::new(
                StatusCode::BAD_REQUEST,
                "Unsupported container action",
            ),
            DockerRuntimeError::Unavailable(_) => Self::new(
                StatusCode::SERVICE_UNAVAILABLE,
                "Docker Engine is unavailable",
            ),
            DockerRuntimeError::Operation(_) => Self::new(
                StatusCode::BAD_GATEWAY,
                "Docker operation failed",
            ),
            DockerRuntimeError::InvalidImageMetadata
            | DockerRuntimeError::UnverifiableImageDigest
            | DockerRuntimeError::InvalidContainerMetadata
            | DockerRuntimeError::MissingHealthcheck
            | DockerRuntimeError::Unhealthy
            | DockerRuntimeError::HealthcheckTimeout
            | DockerRuntimeError::ContainerNotRunning
            | DockerRuntimeError::InvalidHealthStatus
            | DockerRuntimeError::VolumeOwnership =>
                Self::new(StatusCode::BAD_GATEWAY, "Bot image failed deployment validation"),
            DockerRuntimeError::PreviousDeploymentRunning =>
                Self::new(StatusCode::CONFLICT, "Previous deployment is unexpectedly running"),
            DockerRuntimeError::RecoveryFailed =>
                Self::new(StatusCode::SERVICE_UNAVAILABLE, "Automatic recovery failed; manual intervention is required"),
        }
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.status, Json(json!({ "detail": self.detail }))).into_response()
    }
}


#[cfg(test)]
mod tests {
    use super::load_manifests;
    use axum::http::StatusCode;
    use crate::{manifest::BotManifest, releases::{ReleaseError, ReleaseInfo}};
    use std::fs;
    use tempfile::tempdir;

    const VALID_MANIFEST: &str = r#"{
        "bot_id": "sample-bot",
        "name": "Sample Bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3"
    }"#;

    #[test]
    fn missing_manifest_directory_is_an_empty_catalogue() {
        let directory = tempdir().expect("temporary directory");
        let missing = directory.path().join("not-created");

        let manifests = load_manifests(&missing).expect("missing catalogue is empty");

        assert!(manifests.is_empty());
    }

    #[test]
    fn loads_and_validates_catalogue_manifests() {
        let directory = tempdir().expect("temporary directory");
        fs::write(directory.path().join("sample-bot.json"), VALID_MANIFEST)
            .expect("write manifest");

        let manifests = load_manifests(directory.path())
            .expect("valid manifest catalogue");

        assert_eq!(manifests.len(), 1);
        assert_eq!(manifests[0].bot_id, "sample-bot");
    }

    #[test]
    fn rejects_duplicate_bot_ids() {
        let directory = tempdir().expect("temporary directory");
        fs::write(directory.path().join("one.json"), VALID_MANIFEST)
            .expect("write first manifest");
        fs::write(directory.path().join("two.json"), VALID_MANIFEST)
            .expect("write second manifest");

        let result = load_manifests(directory.path());

        assert!(result.is_err());
    }

    #[test]
    fn rejects_invalid_image_references() {
        let directory = tempdir().expect("temporary directory");
        let invalid = VALID_MANIFEST.replace(
            "ghcr.io/vzsca/sample-bot:1.2.3",
            "docker.io/other/sample-bot:latest"
        );
        fs::write(directory.path().join("sample-bot.json"), invalid)
            .expect("write invalid manifest");

        assert!(load_manifests(directory.path()).is_err());
    }

    #[test]
    fn install_request_rejects_unknown_fields_like_python_api() {
        assert!(serde_json::from_str::<super::InstallRequest>(
            r#"{"environment":{},"unexpected":true}"#
        ).is_err());
    }

    #[test]
    fn update_request_requires_a_version_and_rejects_unknown_fields() {
        let request: super::UpdateRequest = serde_json::from_str(
            r#"{"version":"2.0.0","environment":{"TOKEN":"value"}}"#
        ).expect("valid update request");
        assert_eq!(request.version, "2.0.0");
        assert_eq!(request.environment.get("TOKEN").map(String::as_str), Some("value"));

        assert!(serde_json::from_str::<super::UpdateRequest>(
            r#"{"version":"2.0.0","unexpected":true}"#
        ).is_err());
    }

    #[test]
    fn requested_release_selects_the_matching_manifest_image() {
        let manifest: BotManifest = serde_json::from_str(VALID_MANIFEST)
            .expect("valid manifest");
        let releases = vec![ReleaseInfo {
            tag: "v2.0.0".to_owned(),
            version: "2.0.0".to_owned(),
            name: "2.0.0".to_owned(),
            body: String::new(),
            prerelease: false,
            published_at: None,
            html_url: None,
            image: "ghcr.io/vzsca/sample-bot:2.0.0".to_owned(),
            current: false,
        }];

        let target = super::manifest_for_release(&manifest, "2.0.0", &releases)
            .expect("published release is accepted");
        assert_eq!(target.version, "2.0.0");
        assert_eq!(target.image, "ghcr.io/vzsca/sample-bot:2.0.0");
    }

    #[test]
    fn requested_prerelease_or_unknown_version_is_rejected() {
        let manifest: BotManifest = serde_json::from_str(VALID_MANIFEST)
            .expect("valid manifest");
        let releases = vec![ReleaseInfo {
            tag: "v2.0.0-beta.1".to_owned(),
            version: "2.0.0-beta.1".to_owned(),
            name: "2.0.0-beta.1".to_owned(),
            body: String::new(),
            prerelease: true,
            published_at: None,
            html_url: None,
            image: "ghcr.io/vzsca/sample-bot:2.0.0-beta.1".to_owned(),
            current: false,
        }];

        assert!(super::manifest_for_release(&manifest, "2.0.0-beta.1", &releases).is_err());
        assert!(super::manifest_for_release(&manifest, "9.9.9", &releases).is_err());

        let invalid_format = super::manifest_for_release(&manifest, "v2", &releases)
            .expect_err("malformed versions must be rejected");
        assert_eq!(invalid_format.status, StatusCode::UNPROCESSABLE_ENTITY);
    }

    #[test]
    fn minimum_core_version_accepts_current_or_older_requirements() {
        let mut manifest: BotManifest = serde_json::from_str(VALID_MANIFEST).unwrap();
        manifest.min_core_version = env!("CARGO_PKG_VERSION").to_owned();
        assert!(super::validate_core_compatibility(&manifest).is_ok());
        manifest.min_core_version = "0.1.0".to_owned();
        assert!(super::validate_core_compatibility(&manifest).is_ok());
    }

    #[test]
    fn minimum_core_version_rejects_newer_core_requirement() {
        let mut manifest: BotManifest = serde_json::from_str(VALID_MANIFEST).unwrap();
        manifest.min_core_version = "99.0.0".to_owned();
        let error = super::validate_core_compatibility(&manifest).unwrap_err();
        assert_eq!(error.status, StatusCode::CONFLICT);
        assert!(error.detail.contains("requires Noscape Core 99.0.0"));
    }

    #[test]
    fn operation_lock_conflict_matches_python_error_payload() {
        let error = super::ApiError::from_deployment_for_bot(
            crate::deployment::DeploymentError::OperationInProgress,
            "sample-bot",
        );
        assert_eq!(error.status, StatusCode::CONFLICT);
        assert_eq!(error.detail, "Bot operation already in progress: sample-bot");
    }

    #[test]
    fn non_conflict_deployment_errors_keep_their_existing_mapping() {
        let error = super::ApiError::from_deployment_for_bot(
            crate::deployment::DeploymentError::LockUnavailable,
            "sample-bot",
        );
        assert_eq!(error.status, StatusCode::SERVICE_UNAVAILABLE);
        assert_eq!(error.detail, "Bot operation locking is unavailable");
    }

    #[test]
    fn docker_errors_preserve_availability_vs_operation_status_contract() {
        let missing = super::ApiError::from_docker(
            crate::docker::DockerRuntimeError::NotFound("does-not-exist".to_owned()),
        );
        assert_eq!(missing.status, StatusCode::NOT_FOUND);
        assert_eq!(missing.detail, "Container not found: does-not-exist");

        let unavailable = super::ApiError::from_docker(
            crate::docker::DockerRuntimeError::Unavailable(
                bollard::errors::Error::RequestTimeoutError,
            ),
        );
        assert_eq!(unavailable.status, StatusCode::SERVICE_UNAVAILABLE);

        let operation_failed = super::ApiError::from_docker(
            crate::docker::DockerRuntimeError::Operation(
                bollard::errors::Error::DockerResponseServerError {
                    status_code: 500,
                    message: "injected daemon failure".to_owned(),
                },
            ),
        );
        assert_eq!(operation_failed.status, StatusCode::BAD_GATEWAY);

        let recovery_failed = super::ApiError::from_docker(
            crate::docker::DockerRuntimeError::RecoveryFailed,
        );
        assert_eq!(recovery_failed.status, StatusCode::SERVICE_UNAVAILABLE);
        assert!(recovery_failed.detail.contains("manual intervention"));
    }

    #[test]
    fn release_errors_match_python_provider_contract() {
        let invalid_repository = super::ApiError::from_release(ReleaseError::InvalidRepository);
        assert_eq!(invalid_repository.status, StatusCode::BAD_GATEWAY);
        assert_eq!(
            invalid_repository.detail,
            "Release repository must be in the vzsca namespace"
        );

        let missing_repository = super::ApiError::from_release(
            ReleaseError::RepositoryNotFound("vzsca/missing".to_owned()),
        );
        assert_eq!(missing_repository.status, StatusCode::BAD_GATEWAY);
        assert_eq!(
            missing_repository.detail,
            "GitHub release repository is unavailable: vzsca/missing"
        );

        let invalid_response = super::ApiError::from_release(ReleaseError::InvalidResponse);
        assert_eq!(invalid_response.status, StatusCode::BAD_GATEWAY);
        assert_eq!(invalid_response.detail, "Unable to retrieve GitHub Releases");
    }

    #[test]
    fn install_response_matches_the_python_api_contract() {
        let response = super::BotInstallResponse::from(crate::docker::InstalledBot {
            bot_id: "sample-bot".to_owned(),
            container_id: "container-id".to_owned(),
            container_name: "noscape-sample-bot".to_owned(),
            version: "1.2.3".to_owned(),
            image: "ghcr.io/vzsca/sample-bot:1.2.3".to_owned(),
            image_digest: "sha256:digest".to_owned(),
            volume_names: vec!["noscape-sample-bot-data".to_owned()],
            state: "running".to_owned(),
            install_operation_id: String::new(),
        });
        let value = serde_json::to_value(response).expect("serialize response");
        let object = value.as_object().expect("response object");
        assert_eq!(object.len(), 6);
        assert_eq!(object.get("name").and_then(serde_json::Value::as_str), Some("noscape-sample-bot"));
        assert!(object.get("container_name").is_none());
        assert!(object.get("image").is_none());
        assert!(object.get("volume_names").is_none());
    }
}
