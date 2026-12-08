use sqlx::{sqlite::SqlitePoolOptions, SqlitePool};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum StoreError {
    #[error("SQLite operation failed: {0}")]
    Sqlx(#[from] sqlx::Error),
}

#[derive(Clone)]
pub struct DeploymentStore {
    pool: SqlitePool,
}

impl DeploymentStore {
    pub async fn connect(database_url: &str) -> Result<Self, StoreError> {
        let pool = SqlitePoolOptions::new().max_connections(1).connect(database_url).await?;
        sqlx::query("PRAGMA journal_mode=WAL").execute(&pool).await?;
        sqlx::query("CREATE TABLE IF NOT EXISTS deployments (
            bot_id TEXT PRIMARY KEY, container_id TEXT NOT NULL, container_name TEXT NOT NULL,
            version TEXT NOT NULL, image TEXT NOT NULL, image_digest TEXT NOT NULL,
            volume_names_json TEXT NOT NULL, status TEXT NOT NULL, deployed_at TEXT NOT NULL
        )").execute(&pool).await?;
        sqlx::query("CREATE TABLE IF NOT EXISTS deployment_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id TEXT NOT NULL, action TEXT NOT NULL,
            container_id TEXT NOT NULL, container_name TEXT NOT NULL, version TEXT NOT NULL,
            image TEXT NOT NULL, image_digest TEXT NOT NULL, volume_names_json TEXT NOT NULL,
            status TEXT NOT NULL, recorded_at TEXT NOT NULL
        )").execute(&pool).await?;
        sqlx::query("CREATE INDEX IF NOT EXISTS idx_deployment_history_bot ON deployment_history(bot_id, id DESC)")
            .execute(&pool).await?;
        Ok(Self { pool })
    }

    pub fn pool(&self) -> &SqlitePool { &self.pool }
}
