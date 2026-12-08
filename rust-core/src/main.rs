mod config;
mod docker;
mod manifest;
mod store;

use axum::{routing::get, Json, Router};
use config::Settings;
use serde::Serialize;
use std::{net::SocketAddr, sync::Arc};
use tokio::net::TcpListener;
use tower_http::trace::TraceLayer;
use tracing_subscriber::EnvFilter;

#[derive(Clone)]
struct AppState {
    docker: Arc<docker::DockerRuntime>,
}

#[derive(Serialize)]
struct HealthResponse {
    status: &'static str,
    version: &'static str,
    docker: &'static str,
}

async fn health(axum::extract::State(state): axum::extract::State<AppState>) -> Json<HealthResponse> {
    let available = state.docker.ping().await;
    Json(HealthResponse {
        status: if available { "ok" } else { "degraded" },
        version: env!("CARGO_PKG_VERSION"),
        docker: if available { "available" } else { "unavailable" },
    })
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    tracing_subscriber::fmt()
        .with_env_filter(EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")))
        .init();
    let settings = Settings::from_env()?;
    let docker = Arc::new(docker::DockerRuntime::connect()?);
    let state = AppState { docker };
    let app = Router::new()
        .route("/api/v1/health", get(health))
        .with_state(state)
        .layer(TraceLayer::new_for_http());
    let address = SocketAddr::new(settings.host, settings.port);
    let listener = TcpListener::bind(address).await?;
    tracing::info!(%address, "Noscape Rust Core listening");
    axum::serve(listener, app).with_graceful_shutdown(shutdown_signal()).await?;
    Ok(())
}

async fn shutdown_signal() {
    let _ = tokio::signal::ctrl_c().await;
    tracing::info!("Shutdown signal received");
}
