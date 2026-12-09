#![allow(dead_code)]

mod api;
mod config;
mod docker;
mod deployment;
mod manifest;
mod releases;
mod store;

use api::AppState;
use config::Settings;
use std::{net::SocketAddr, path::{Path, PathBuf}, sync::Arc};
use tokio::net::TcpListener;
use tower_http::trace::TraceLayer;
use tracing_subscriber::EnvFilter;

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
