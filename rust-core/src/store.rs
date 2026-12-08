use serde::Serialize;
use sqlx::{
    sqlite::{SqliteConnectOptions, SqliteJournalMode, SqlitePoolOptions},
    FromRow, SqlitePool,
};
use std::str::FromStr;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum StoreError {
    #[error("SQLite operation failed: {0}")]
    Sqlx(#[from] sqlx::Error),
    #[error("Stored volume metadata is invalid")]
    InvalidVolumeNames(#[from] serde_json::Error),
}

#[derive(Debug, Clone, Serialize)]
pub struct DeploymentRecord {
    pub bot_id: String,
    pub container_id: String,
    pub container_name: String,
    pub version: String,
    pub image: String,
    pub image_digest: String,
    pub volume_names: Vec<String>,
    pub status: String,
    pub deployed_at: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct DeploymentHistoryEntry {
    pub id: i64,
    pub bot_id: String,
    pub action: String,
    pub container_id: String,
    pub container_name: String,
    pub version: String,
    pub image: String,
    pub image_digest: String,
    pub volume_names: Vec<String>,
    pub status: String,
    pub recorded_at: String,
}

#[derive(FromRow)]
struct CurrentRow {
    bot_id: String,
    container_id: String,
    container_name: String,
    version: String,
    image: String,
    image_digest: String,
    volume_names_json: String,
    status: String,
    deployed_at: String,
}

#[derive(FromRow)]
struct HistoryRow {
    id: i64,
    bot_id: String,
    action: String,
    container_id: String,
    container_name: String,
    version: String,
    image: String,
    image_digest: String,
    volume_names_json: String,
    status: String,
    recorded_at: String,
}

impl TryFrom<CurrentRow> for DeploymentRecord {
    type Error = StoreError;

    fn try_from(row: CurrentRow) -> Result<Self, Self::Error> {
        Ok(Self {
            bot_id: row.bot_id,
            container_id: row.container_id,
            container_name: row.container_name,
            version: row.version,
            image: row.image,
            image_digest: row.image_digest,
            volume_names: serde_json::from_str(&row.volume_names_json)?,
            status: row.status,
            deployed_at: row.deployed_at,
        })
    }
}

impl TryFrom<HistoryRow> for DeploymentHistoryEntry {
    type Error = StoreError;

    fn try_from(row: HistoryRow) -> Result<Self, Self::Error> {
        Ok(Self {
            id: row.id,
            bot_id: row.bot_id,
            action: row.action,
            container_id: row.container_id,
            container_name: row.container_name,
            version: row.version,
            image: row.image,
            image_digest: row.image_digest,
            volume_names: serde_json::from_str(&row.volume_names_json)?,
            status: row.status,
            recorded_at: row.recorded_at,
        })
    }
}

#[derive(Clone)]
pub struct DeploymentStore {
    pool: SqlitePool,
}

impl DeploymentStore {
    pub async fn connect(database_path: &str) -> Result<Self, StoreError> {
        let options = if database_path == ":memory:" {
            SqliteConnectOptions::from_str("sqlite::memory:")?
        } else {
            SqliteConnectOptions::new()
                .filename(database_path)
                .create_if_missing(true)
                .journal_mode(SqliteJournalMode::Wal)
        };
        let pool = SqlitePoolOptions::new()
            .max_connections(1)
            .connect_with(options)
            .await?;

        sqlx::query(
            "CREATE TABLE IF NOT EXISTS deployments (
                bot_id TEXT PRIMARY KEY, container_id TEXT NOT NULL, container_name TEXT NOT NULL,
                version TEXT NOT NULL, image TEXT NOT NULL, image_digest TEXT NOT NULL,
                volume_names_json TEXT NOT NULL, status TEXT NOT NULL, deployed_at TEXT NOT NULL
            )",
        )
        .execute(&pool)
        .await?;
        sqlx::query(
            "CREATE TABLE IF NOT EXISTS deployment_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id TEXT NOT NULL, action TEXT NOT NULL,
                container_id TEXT NOT NULL, container_name TEXT NOT NULL, version TEXT NOT NULL,
                image TEXT NOT NULL, image_digest TEXT NOT NULL, volume_names_json TEXT NOT NULL,
                status TEXT NOT NULL, recorded_at TEXT NOT NULL
            )",
        )
        .execute(&pool)
        .await?;
        sqlx::query(
            "CREATE INDEX IF NOT EXISTS idx_deployment_history_bot
             ON deployment_history(bot_id, id DESC)",
        )
        .execute(&pool)
        .await?;

        Ok(Self { pool })
    }

    pub async fn record_deployment(
        &self,
        bot_id: &str,
        container_id: &str,
        container_name: &str,
        version: &str,
        image: &str,
        image_digest: &str,
        volume_names: &[String],
        status: &str,
        action: &str,
    ) -> Result<(), StoreError> {
        let timestamp = chrono::Utc::now().to_rfc3339();
        let volumes_json = serde_json::to_string(&volume_names)?;
        let mut transaction = self.pool.begin().await?;
        sqlx::query(
            "INSERT INTO deployments (
                bot_id, container_id, container_name, version, image, image_digest,
                volume_names_json, status, deployed_at
             ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
             ON CONFLICT(bot_id) DO UPDATE SET
                container_id=excluded.container_id,
                container_name=excluded.container_name,
                version=excluded.version,
                image=excluded.image,
                image_digest=excluded.image_digest,
                volume_names_json=excluded.volume_names_json,
                status=excluded.status,
                deployed_at=excluded.deployed_at",
        )
        .bind(bot_id)
        .bind(container_id)
        .bind(container_name)
        .bind(version)
        .bind(image)
        .bind(image_digest)
        .bind(&volumes_json)
        .bind(status)
        .bind(&timestamp)
        .execute(&mut *transaction)
        .await?;

        sqlx::query(
            "INSERT INTO deployment_history (
                bot_id, action, container_id, container_name, version, image,
                image_digest, volume_names_json, status, recorded_at
             ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(bot_id)
        .bind(action)
        .bind(container_id)
        .bind(container_name)
        .bind(version)
        .bind(image)
        .bind(image_digest)
        .bind(&volumes_json)
        .bind(status)
        .bind(&timestamp)
        .execute(&mut *transaction)
        .await?;

        transaction.commit().await?;
        Ok(())
    }

    pub async fn get_current(
        &self,
        bot_id: &str,
    ) -> Result<Option<DeploymentRecord>, StoreError> {
        let row = sqlx::query_as::<_, CurrentRow>(
            "SELECT bot_id, container_id, container_name, version, image, image_digest,
                    volume_names_json, status, deployed_at
             FROM deployments WHERE bot_id = ?",
        )
        .bind(bot_id)
        .fetch_optional(&self.pool)
        .await?;
        row.map(DeploymentRecord::try_from).transpose()
    }

    pub async fn get_previous(
        &self,
        bot_id: &str,
        current_container_id: &str,
    ) -> Result<Option<DeploymentHistoryEntry>, StoreError> {
        let row = sqlx::query_as::<_, HistoryRow>(
            "SELECT id, bot_id, action, container_id, container_name, version, image,
                    image_digest, volume_names_json, status, recorded_at
             FROM deployment_history
             WHERE bot_id = ? AND container_id != ?
             ORDER BY id DESC LIMIT 1",
        )
        .bind(bot_id)
        .bind(current_container_id)
        .fetch_optional(&self.pool)
        .await?;
        row.map(DeploymentHistoryEntry::try_from).transpose()
    }

    pub async fn list_history(
        &self,
        bot_id: &str,
        limit: u32,
    ) -> Result<Vec<DeploymentHistoryEntry>, StoreError> {
        let bounded_limit = limit.clamp(1, 100);
        let rows = sqlx::query_as::<_, HistoryRow>(
            "SELECT id, bot_id, action, container_id, container_name, version, image,
                    image_digest, volume_names_json, status, recorded_at
             FROM deployment_history WHERE bot_id = ?
             ORDER BY id DESC LIMIT ?",
        )
        .bind(bot_id)
        .bind(bounded_limit)
        .fetch_all(&self.pool)
        .await?;
        rows.into_iter()
            .map(DeploymentHistoryEntry::try_from)
            .collect()
    }
}
