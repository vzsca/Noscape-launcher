#![allow(dead_code)]

mod api;
mod config;
mod docker;
mod deployment;
mod manifest;
mod releases;
mod store;

use api::AppState;
use docker::ManagedBotContainer;
use deployment::{try_lock_bot, try_lock_bot_file};
use config::Settings;
use std::{collections::HashSet, net::SocketAddr, path::{Path, PathBuf}, sync::Arc};
use tokio::net::TcpListener;
use tower_http::trace::TraceLayer;
use tracing_subscriber::EnvFilter;

fn reconciliation_plan(
    deployment: &store::DeploymentRecord,
    containers: &[ManagedBotContainer],
) -> Result<(Vec<String>, bool), String> {
    let current = containers.iter()
        .find(|container| container.id == deployment.container_id)
        .ok_or_else(|| format!(
            "Persisted deployment for {} is missing from Docker",
            deployment.bot_id
        ))?;
    if current.version != deployment.version || current.image_digest != deployment.image_digest {
        return Err(format!(
            "Persisted deployment metadata for {} does not match Docker",
            deployment.bot_id
        ));
    }
    let stop_ids = containers.iter()
        .filter(|container| container.id != deployment.container_id)
        .map(|container| container.id.clone())
        .collect();
    Ok((stop_ids, current.state != "running"))
}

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
    if !docker.ping().await {
        if deployments.is_empty() {
            tracing::warn!("Docker is unavailable; startup reconciliation deferred because SQLite has no committed deployments");
            return Ok(());
        }
        return Err("Docker is unavailable while persisted deployments require reconciliation".into());
    }
    let committed_bot_ids: HashSet<String> = deployments.iter()
        .map(|deployment| deployment.bot_id.clone()).collect();
    for deployment in deployments {
        let _process_lock = try_lock_bot(&deployment.bot_id)?;
        let _shared_lock = try_lock_bot_file(lock_dir, &deployment.bot_id)?;
        let containers = docker.list_bot_containers(&deployment.bot_id).await?;
        let (stop_ids, start_current) = reconciliation_plan(&deployment, &containers)
            .map_err(|message| format!("{message}; manual recovery is required"))?;
        for container_id in stop_ids {
            if containers.iter().any(|container| container.id == container_id && container.state == "running") {
                tracing::warn!(
                    bot_id = %deployment.bot_id,
                    container_id = %container_id,
                    "Stopping an uncommitted running container during startup reconciliation"
                );
            }
            docker.ensure_container_running(&container_id, false).await?;
        }
        if start_current {
            tracing::warn!(
                bot_id = %deployment.bot_id,
                container_id = %deployment.container_id,
                "Restarting the last committed deployment during startup reconciliation"
            );
        }
        docker.ensure_container_running(&deployment.container_id, true).await?;
        tracing::info!(
            bot_id = %deployment.bot_id,
            container_id = %deployment.container_id,
            "Deployment state reconciled from SQLite"
        );
    }

    // An install interrupted before its SQLite commit has no authoritative
    // deployment row. Stop such managed containers without deleting them or
    // touching their volumes; they require an explicit reinstall/recovery.
    for container in docker.list_all_managed_containers().await? {
        if !committed_bot_ids.contains(&container.bot_id) {
            tracing::warn!(
                bot_id = %container.bot_id,
                container_id = %container.id,
                "Stopping an unrecorded managed container; preserving container and volumes for manual recovery"
            );
            docker.ensure_container_running(&container.id, false).await?;
        }
    }

    Ok(())
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let arguments = std::env::args().skip(1).collect::<Vec<_>>();
    if arguments.first().is_some_and(|argument| argument == "storage") {
        let settings = Settings::from_env()?;
        match arguments.get(1).map(String::as_str) {
            Some("list") if arguments.len() == 2 => {
                let backups = store::DeploymentStore::list_backups(&settings.state_db).await?;
                println!("{}", serde_json::to_string_pretty(&backups)?);
                return Ok(());
            }
            Some("restore") if arguments.len() == 3 => {
                store::DeploymentStore::restore_backup(&settings.state_db, &arguments[2]).await?;
                println!("Restored {} from {}", settings.state_db, arguments[2]);
                println!("Start Noscape Core and verify /api/v1/health and deployment history.");
                return Ok(());
            }
            _ => {
                eprintln!("Usage: noscape-core storage list | storage restore <backup-filename>");
                return Err("invalid storage command".into());
            }
        }
    }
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


#[cfg(test)]
mod reconciliation_tests {
    use super::*;
    use crate::docker::ManagedBotContainer;

    fn deployment() -> store::DeploymentRecord {
        store::DeploymentRecord {
            bot_id: "sample-bot".into(),
            container_id: "committed".into(),
            container_name: "noscape-sample-bot".into(),
            version: "1.0.0".into(),
            image: "ghcr.io/vzsca/sample-bot:1.0.0".into(),
            image_digest: "sha256:committed".into(),
            volume_names: vec![],
            status: "running".into(),
            deployed_at: "2026-01-01T00:00:00Z".into(),
        }
    }

    fn container(id: &str, version: &str, digest: &str, state: &str) -> ManagedBotContainer {
        ManagedBotContainer {
            bot_id: "sample-bot".into(),
            id: id.into(),
            version: version.into(),
            image_digest: digest.into(),
            state: state.into(),
        }
    }

    #[test]
    fn reconciliation_stops_uncommitted_candidate_and_preserves_committed_container() {
        let record = deployment();
        let containers = vec![
            container("committed", "1.0.0", "sha256:committed", "exited"),
            container("candidate", "2.0.0", "sha256:candidate", "running"),
            container("rollback", "0.9.0", "sha256:rollback", "exited"),
        ];
        let (stop_ids, start_current) = reconciliation_plan(&record, &containers).unwrap();
        assert_eq!(stop_ids, vec!["candidate", "rollback"]);
        assert!(start_current);
    }

    #[test]
    fn reconciliation_keeps_a_running_committed_container() {
        let record = deployment();
        let containers = vec![
            container("committed", "1.0.0", "sha256:committed", "running"),
            container("candidate", "2.0.0", "sha256:candidate", "running"),
        ];
        let (stop_ids, start_current) = reconciliation_plan(&record, &containers).unwrap();
        assert_eq!(stop_ids, vec!["candidate"]);
        assert!(!start_current);
    }

    #[test]
    fn reconciliation_refuses_missing_or_mismatched_committed_container() {
        let record = deployment();
        assert!(reconciliation_plan(&record, &[]).is_err());
        let mismatched = vec![container("committed", "9.9.9", "sha256:wrong", "running")];
        assert!(reconciliation_plan(&record, &mismatched).is_err());
    }
}
