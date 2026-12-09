#![allow(dead_code)]

mod api;
mod config;
mod docker;
mod deployment;
mod manifest;
mod releases;
mod store;

use api::AppState;
use deployment::{try_lock_bot, try_lock_bot_file};
use config::Settings;
use std::{net::SocketAddr, path::{Path, PathBuf}, sync::Arc};
use tokio::net::TcpListener;
use tower_http::trace::TraceLayer;
use tracing_subscriber::EnvFilter;

/// Reconcile Docker with SQLite's last committed deployment before serving requests.
///
/// SQLite is the commit point: after an interrupted update, the persisted container
/// remains authoritative. Other running containers for that bot are stopped (never
/// deleted), then the persisted container is started and verified. Missing or
/// mismatched persisted containers fail startup rather than guessing a replacement.
async fn reconcile_startup(
    docker: &docker::DockerRuntime,
    store: &store::DeploymentStore,
    lock_dir: &Path,
) -> Result<(), Box<dyn std::error::Error>> {
    let deployments = store.list_current().await?;
    for deployment in deployments {
        let _process_lock = try_lock_bot(&deployment.bot_id)?;
        let _shared_lock = try_lock_bot_file(lock_dir, &deployment.bot_id)?;
        let containers = docker.list_bot_containers(&deployment.bot_id).await?;
        let current = containers.iter()
            .find(|container| container.id == deployment.container_id)
            .ok_or_else(|| format!(
                "Persisted deployment for {} is missing from Docker; manual recovery is required",
                deployment.bot_id
            ))?;
        if current.version != deployment.version || current.image_digest != deployment.image_digest {
            return Err(format!(
                "Persisted deployment metadata for {} does not match Docker; manual recovery is required",
                deployment.bot_id
            ).into());
        }

        for container in &containers {
            if container.id == deployment.container_id {
                continue;
            }
            if container.state == "running" {
                tracing::warn!(
                    bot_id = %deployment.bot_id,
                    container_id = %container.id,
                    "Stopping an uncommitted running container during startup reconciliation"
                );
            }
            docker.ensure_container_running(&container.id, false).await?;
        }
        docker.ensure_container_running(&deployment.container_id, true).await?;
        tracing::info!(
            bot_id = %deployment.bot_id,
            container_id = %deployment.container_id,
            "Deployment state reconciled from SQLite"
        );
    }
    Ok(())
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let settings = Settings::from_env()?;
    let configured_level = match settings.log_level.as_str() {
        "critical" | "error" => "error",
        "warning" | "warn" => "warn",
        "debug" => "debug",
        "trace" => "trace",
        _ => "info",
    };
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| EnvFilter::new(configured_level)),
        )
        .init();

    if settings.state_db != ":memory:" {
        if let Some(parent) = Path::new(&settings.state_db).parent() {
            if !parent.as_os_str().is_empty() {
                std::fs::create_dir_all(parent)?;
            }
        }
    }

    // Keep the existing SQLite schema available for the later deployment API port.
    let database = Arc::new(store::DeploymentStore::connect(&settings.state_db).await?);
    let lock_dir = PathBuf::from(format!("{}.locks", settings.state_db));
    let docker = Arc::new(docker::DockerRuntime::connect()?);
    reconcile_startup(&docker, &database, &lock_dir).await?;
    let releases = Arc::new(releases::GitHubReleaseClient::new()?);
    let state = AppState {
        docker,
        manifest_dir: settings.manifest_dir,
        lock_dir,
        store: database,
        releases,
    };

    let app = api::router(state).layer(TraceLayer::new_for_http());
    let address = SocketAddr::new(settings.host, settings.port);
    let listener = TcpListener::bind(address).await?;
    tracing::info!(%address, "Noscape Rust Core listening");
    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await?;
    Ok(())
}

async fn shutdown_signal() {
    let _ = tokio::signal::ctrl_c().await;
    tracing::info!("Shutdown signal received");
}
