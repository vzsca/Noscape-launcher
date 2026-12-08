use bollard::{errors::Error, Docker};
use thiserror::Error as ThisError;

#[derive(Debug, ThisError)]
pub enum DockerRuntimeError {
    #[error("Unable to connect to Docker Engine: {0}")]
    Connection(#[from] Error),
}

#[derive(Clone)]
pub struct DockerRuntime {
    client: Docker,
}

impl DockerRuntime {
    pub fn connect() -> Result<Self, DockerRuntimeError> {
        Ok(Self { client: Docker::connect_with_local_defaults()? })
    }

    pub async fn ping(&self) -> bool {
        self.client.ping().await.is_ok()
    }

    pub fn client(&self) -> &Docker {
        &self.client
    }
}
