#![allow(deprecated)]

use bollard::{
    container::{InspectContainerOptions, ListContainersOptions, LogsOptions, RestartContainerOptions, StartContainerOptions, StopContainerOptions},
    errors::Error,
    models::ContainerSummary as DockerContainerSummary,
    Docker,
};
use futures_util::TryStreamExt;
use serde::Serialize;
use std::collections::HashMap;
use thiserror::Error as ThisError;

pub const MANAGED_LABEL: &str = "io.noscape.managed";

#[derive(Debug, ThisError)]
pub enum DockerRuntimeError {
    #[error("Unable to connect to Docker Engine: {0}")]
    Connection(#[from] Error),
    #[error("Container was not found")]
    NotFound,
    #[error("Container is not managed by Noscape")]
    NotManaged,
    #[error("Unsupported container action")]
    UnsupportedAction,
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
        Ok(Self {
            client: Docker::connect_with_local_defaults()?,
        })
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
            .list_containers(Some(ListContainersOptions {
                all: true,
                filters,
                ..Default::default()
            }))
            .await?;

        Ok(containers.into_iter().map(serialize_container).collect())
    }

    #[allow(deprecated)]
    async fn inspect_managed(
        &self,
        container_id: &str,
    ) -> Result<bollard::models::ContainerInspectResponse, DockerRuntimeError> {
        let inspected = match self.client.inspect_container(container_id, None::<InspectContainerOptions>).await {
            Ok(value) => value,
            Err(Error::DockerResponseServerError { status_code: 404, .. }) => {
                return Err(DockerRuntimeError::NotFound);
            }
            Err(error) => return Err(DockerRuntimeError::Connection(error)),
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

        let inspected = self.inspect_managed(container_id).await?;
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
