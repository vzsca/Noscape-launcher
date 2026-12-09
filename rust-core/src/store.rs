use serde::Serialize;
use sqlx::{
    sqlite::{SqliteConnectOptions, SqlitePoolOptions},
    FromRow, SqlitePool,
};
use std::{fs, path::{Path, PathBuf}, str::FromStr};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum StoreError {
    #[error("SQLite operation failed: {0}")]
    Sqlx(#[from] sqlx::Error),
    #[error("Stored volume metadata is invalid")]
    InvalidVolumeNames(#[from] serde_json::Error),
    #[error("SQLite integrity check failed: {0}")]
    IntegrityCheckFailed(String),
    #[error("Database schema version {0} is newer than supported version 1")]
    UnsupportedSchemaVersion(i64),
    #[error("SQLite backup failed: {0}")]
    BackupFailed(String),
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
    database_path: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct StorageBackup {
    pub name: String,
    pub size_bytes: u64,
    pub modified_at: String,
    pub schema_version: i64,
    pub valid: bool,
}

pub struct DeploymentWrite<'a> {
    pub bot_id: &'a str,
    pub container_id: &'a str,
    pub container_name: &'a str,
    pub version: &'a str,
    pub image: &'a str,
    pub image_digest: &'a str,
    pub volume_names: &'a [String],
    pub status: &'a str,
    pub action: &'a str,
}

impl DeploymentStore {
    async fn verify_backup_file(path: &Path) -> Result<i64, StoreError> {
        let options = SqliteConnectOptions::new().filename(path).read_only(true);
        let pool = SqlitePoolOptions::new().max_connections(1)
            .connect_with(options).await
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        let integrity = sqlx::query_scalar::<_, String>("PRAGMA integrity_check")
            .fetch_one(&pool).await
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        if integrity != "ok" {
            pool.close().await;
            return Err(StoreError::IntegrityCheckFailed(integrity));
        }
        let version = sqlx::query_scalar::<_, i64>("PRAGMA user_version")
            .fetch_one(&pool).await
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        if version > 1 {
            pool.close().await;
            return Err(StoreError::UnsupportedSchemaVersion(version));
        }
        let tables = sqlx::query_scalar::<_, i64>(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('deployments', 'deployment_history')"
        ).fetch_one(&pool).await
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        pool.close().await;
        if tables != 2 {
            return Err(StoreError::IntegrityCheckFailed(
                "backup schema is incomplete".to_owned(),
            ));
        }
        Ok(version)
    }

    fn backup_paths(database_path: &str) -> (PathBuf, PathBuf) {
        (
            PathBuf::from(format!("{database_path}.backup")),
            PathBuf::from(format!("{database_path}.backups")),
        )
    }

    async fn archive_verified_backup(database_path: &str) -> Result<(), StoreError> {
        let (latest, archive_dir) = Self::backup_paths(database_path);
        fs::create_dir_all(&archive_dir)
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        let stamp = chrono::Utc::now().format("%Y%m%dT%H%M%S%.6fZ");
        let archive = archive_dir.join(format!("{stamp}.sqlite3"));
        fs::copy(&latest, &archive)
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        if let Err(error) = Self::verify_backup_file(&archive).await {
            let _ = fs::remove_file(&archive);
            return Err(error);
        }
        let mut archives = fs::read_dir(&archive_dir)
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?
            .filter_map(Result::ok)
            .map(|entry| entry.path())
            .filter(|path| path.extension().is_some_and(|ext| ext == "sqlite3"))
            .collect::<Vec<_>>();
        archives.sort_by(|left, right| right.file_name().cmp(&left.file_name()));
        for expired in archives.into_iter().skip(10) {
            fs::remove_file(expired)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        }
        Ok(())
    }

    pub async fn list_backups(database_path: &str) -> Result<Vec<StorageBackup>, StoreError> {
        if database_path == ":memory:" {
            return Ok(Vec::new());
        }
        let (latest, archive_dir) = Self::backup_paths(database_path);
        let mut paths = Vec::new();
        if latest.is_file() {
            paths.push(latest);
        }
        if archive_dir.is_dir() {
            for entry in fs::read_dir(&archive_dir)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?
            {
                let path = entry.map_err(|error| StoreError::BackupFailed(error.to_string()))?.path();
                if path.extension().is_some_and(|ext| ext == "sqlite3") {
                    paths.push(path);
                }
            }
        }
        paths.sort_by(|left, right| right.file_name().cmp(&left.file_name()));
        let mut backups = Vec::new();
        for path in paths {
            let Ok(schema_version) = Self::verify_backup_file(&path).await else {
                continue;
            };
            let metadata = fs::metadata(&path)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            let modified_at = metadata.modified()
                .map(|value| chrono::DateTime::<chrono::Utc>::from(value).to_rfc3339())
                .unwrap_or_default();
            backups.push(StorageBackup {
                name: path.file_name().unwrap_or_default().to_string_lossy().into_owned(),
                size_bytes: metadata.len(),
                modified_at,
                schema_version,
                valid: true,
            });
        }
        Ok(backups)
    }

    pub async fn restore_backup(
        database_path: &str,
        backup_name: &str,
    ) -> Result<(), StoreError> {
        if database_path == ":memory:" {
            return Err(StoreError::BackupFailed("in-memory database cannot be restored".to_owned()));
        }
        let requested = Path::new(backup_name);
        if requested.file_name().is_none_or(|name| name != backup_name) {
            return Err(StoreError::BackupFailed("backup name must be a plain filename".to_owned()));
        }
        let (latest, archive_dir) = Self::backup_paths(database_path);
        let is_latest = backup_name == latest.file_name().unwrap_or_default().to_string_lossy();
        let source = if is_latest {
            latest
        } else {
            archive_dir.join(backup_name)
        };
        if !source.is_file() || (!is_latest && source.extension().is_none_or(|ext| ext != "sqlite3"))
        {
            return Err(StoreError::BackupFailed("requested backup does not exist".to_owned()));
        }
        Self::verify_backup_file(&source).await?;

        let database = PathBuf::from(database_path);
        if let Some(parent) = database.parent() {
            fs::create_dir_all(parent)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        }
        let staged = PathBuf::from(format!("{database_path}.restore.tmp"));
        let safety_copy = PathBuf::from(format!("{database_path}.pre-restore"));
        let displaced = PathBuf::from(format!("{database_path}.restore.old"));
        fs::copy(&source, &staged)
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        Self::verify_backup_file(&staged).await?;
        if database.exists() {
            // The caller must stop Core first. A busy/failed checkpoint is fatal:
            // never discard WAL files unless every committed page is in the DB.
            // Inspect read-only first. A writable SQLite open may alter a corrupt
            // file before integrity_check rejects it, which would violate fail-closed
            // restoration semantics.
            let inspection_pool = SqlitePoolOptions::new().max_connections(1)
                .connect_with(
                    SqliteConnectOptions::new().filename(&database).read_only(true)
                )
                .await
                .map_err(|error| StoreError::IntegrityCheckFailed(error.to_string()))?;
            let inspection_integrity = sqlx::query_scalar::<_, String>(
                "PRAGMA integrity_check"
            ).fetch_one(&inspection_pool).await
                .map_err(|error| StoreError::IntegrityCheckFailed(error.to_string()))?;
            inspection_pool.close().await;
            if inspection_integrity != "ok" {
                return Err(StoreError::IntegrityCheckFailed(
                    "active database is corrupt; refusing to replace it".to_owned()
                ));
            }

            let active_pool = SqlitePoolOptions::new().max_connections(1)
                .connect_with(SqliteConnectOptions::new().filename(&database))
                .await
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            let checkpoint = sqlx::query_as::<_, (i64, i64, i64)>(
                "PRAGMA wal_checkpoint(FULL)"
            ).fetch_one(&active_pool).await
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            if checkpoint.0 != 0 {
                active_pool.close().await;
                return Err(StoreError::BackupFailed(
                    "active database WAL checkpoint is busy; stop all Core processes and retry".to_owned()
                ));
            }
            let active_integrity = sqlx::query_scalar::<_, String>("PRAGMA integrity_check")
                .fetch_one(&active_pool).await
                .map_err(|error| StoreError::IntegrityCheckFailed(error.to_string()))?;
            if active_integrity != "ok" {
                active_pool.close().await;
                return Err(StoreError::IntegrityCheckFailed(
                    "active database is corrupt; refusing to replace it".to_owned()
                ));
            }

            // VACUUM INTO captures a consistent SQLite snapshot. Copying the main
            // file alone can omit committed pages that were still in the WAL.
            let safety_tmp = PathBuf::from(format!("{database_path}.pre-restore.tmp"));
            if safety_tmp.exists() {
                fs::remove_file(&safety_tmp)
                    .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            }
            let escaped = safety_tmp.to_string_lossy().replace('\'', "''");
            sqlx::query(&format!("VACUUM INTO '{escaped}'"))
                .execute(&active_pool).await
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            active_pool.close().await;
            Self::verify_backup_file(&safety_tmp).await?;
            let previous_safety = PathBuf::from(format!("{database_path}.pre-restore.previous"));
            if previous_safety.exists() {
                fs::remove_file(&previous_safety)
                    .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            }
            if safety_copy.exists() {
                fs::rename(&safety_copy, &previous_safety)
                    .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            }
            if let Err(error) = fs::rename(&safety_tmp, &safety_copy) {
                if previous_safety.exists() {
                    let _ = fs::rename(&previous_safety, &safety_copy);
                }
                return Err(StoreError::BackupFailed(error.to_string()));
            }
            if previous_safety.exists() {
                fs::remove_file(&previous_safety)
                    .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            }
        }
        // Never allow the previous database's WAL to be replayed against the
        // restored database file.
        for suffix in ["-wal", "-shm"] {
            let sidecar = PathBuf::from(format!("{database_path}{suffix}"));
            if sidecar.exists() {
                fs::remove_file(sidecar)
                    .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            }
        }
        if database.exists() {
            if displaced.exists() {
                fs::remove_file(&displaced)
                    .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
            }
            fs::rename(&database, &displaced)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        }
        if let Err(error) = fs::rename(&staged, &database) {
            if displaced.exists() {
                let _ = fs::rename(&displaced, &database);
                for suffix in ["-wal", "-shm"] {
                    let saved = PathBuf::from(format!("{}{suffix}", safety_copy.to_string_lossy()));
                    if saved.exists() {
                        let _ = fs::copy(saved, PathBuf::from(format!("{database_path}{suffix}")));
                    }
                }
            }
            return Err(StoreError::BackupFailed(error.to_string()));
        }
        if displaced.exists() {
            fs::remove_file(&displaced)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        }
        Ok(())
    }

    async fn verify_and_backup(pool: &SqlitePool, database_path: &str) -> Result<(), StoreError> {
        if database_path == ":memory:" {
            return Ok(());
        }
        let database = Path::new(database_path);
        if !database.is_file() || database.metadata()
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?.len() == 0
        {
            return Ok(());
        }

        let integrity = sqlx::query_scalar::<_, String>("PRAGMA integrity_check")
            .fetch_one(pool)
            .await
            .map_err(|error| StoreError::IntegrityCheckFailed(error.to_string()))?;
        if integrity != "ok" {
            return Err(StoreError::IntegrityCheckFailed(integrity));
        }

        let temporary_backup = format!("{database_path}.backup.tmp");
        let backup_path = format!("{database_path}.backup");
        if Path::new(&temporary_backup).exists() {
            fs::remove_file(&temporary_backup)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        }
        let escaped_path = temporary_backup.replace('\'', "''");
        sqlx::query(&format!("VACUUM INTO '{escaped_path}'"))
            .execute(pool)
            .await
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;

        let backup_options = SqliteConnectOptions::new()
            .filename(&temporary_backup)
            .read_only(true);
        let backup_pool = SqlitePoolOptions::new()
            .max_connections(1)
            .connect_with(backup_options)
            .await
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        let backup_integrity = sqlx::query_scalar::<_, String>("PRAGMA integrity_check")
            .fetch_one(&backup_pool)
            .await
            .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        backup_pool.close().await;
        if backup_integrity != "ok" {
            let _ = fs::remove_file(&temporary_backup);
            return Err(StoreError::IntegrityCheckFailed(
                "new backup did not pass integrity_check".to_owned(),
            ));
        }
        let previous_backup = format!("{backup_path}.previous");
        if !Path::new(&backup_path).exists() && Path::new(&previous_backup).exists() {
            fs::rename(&previous_backup, &backup_path)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        }
        if Path::new(&previous_backup).exists() {
            fs::remove_file(&previous_backup)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        }
        if Path::new(&backup_path).exists() {
            fs::rename(&backup_path, &previous_backup)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        }
        if let Err(error) = fs::rename(&temporary_backup, &backup_path) {
            if Path::new(&previous_backup).exists() {
                let _ = fs::rename(&previous_backup, &backup_path);
            }
            return Err(StoreError::BackupFailed(error.to_string()));
        }
        if Path::new(&previous_backup).exists() {
            fs::remove_file(&previous_backup)
                .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
        }
        Self::archive_verified_backup(database_path).await?;
        Ok(())
    }

    fn recover_interrupted_restore(database_path: &str) -> Result<(), StoreError> {
        if database_path == ":memory:" {
            return Ok(());
        }
        let database = PathBuf::from(database_path);
        let displaced = PathBuf::from(format!("{database_path}.restore.old"));
        if !database.exists() && displaced.exists() {
            // A crash after moving the old DB aside but before promoting the
            // staged backup must restore the old DB before SQLite can create
            // an empty file at the active path.
            fs::rename(&displaced, &database)
                .map_err(|error| StoreError::BackupFailed(format!(
                    "could not recover interrupted restore: {error}"
                )))?;
            let safety_copy = PathBuf::from(format!("{database_path}.pre-restore"));
            for suffix in ["-wal", "-shm"] {
                let saved = PathBuf::from(format!("{}{suffix}", safety_copy.to_string_lossy()));
                if saved.exists() {
                    fs::copy(saved, PathBuf::from(format!("{database_path}{suffix}")))
                        .map_err(|error| StoreError::BackupFailed(error.to_string()))?;
                }
            }
        }
        Ok(())
    }

    pub async fn connect(database_path: &str) -> Result<Self, StoreError> {
        Self::recover_interrupted_restore(database_path)?;
        let options = if database_path == ":memory:" {
            SqliteConnectOptions::from_str("sqlite::memory:")?
        } else {
            SqliteConnectOptions::new()
                .filename(database_path)
                .create_if_missing(true)
        };
        let pool = SqlitePoolOptions::new()
            .max_connections(1)
            .connect_with(options)
            .await?;

        Self::verify_and_backup(&pool, database_path).await?;
        let _journal_mode = sqlx::query_scalar::<_, String>("PRAGMA journal_mode = WAL")
            .fetch_one(&pool)
            .await?;
        let schema_version = sqlx::query_scalar::<_, i64>("PRAGMA user_version")
            .fetch_one(&pool)
            .await?;
        if schema_version > 1 {
            return Err(StoreError::UnsupportedSchemaVersion(schema_version));
        }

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

        sqlx::query("PRAGMA user_version = 1")
            .execute(&pool)
            .await?;

        Ok(Self { pool, database_path: database_path.to_owned() })
    }

    pub async fn record_deployment(
        &self,
        deployment: DeploymentWrite<'_>,
    ) -> Result<(), StoreError> {
        let timestamp = chrono::Utc::now().to_rfc3339();
        let mut sorted_volumes = deployment.volume_names.to_vec();
        sorted_volumes.sort();
        let volumes_json = serde_json::to_string(&sorted_volumes)?;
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
        .bind(deployment.bot_id)
        .bind(deployment.container_id)
        .bind(deployment.container_name)
        .bind(deployment.version)
        .bind(deployment.image)
        .bind(deployment.image_digest)
        .bind(&volumes_json)
        .bind(deployment.status)
        .bind(&timestamp)
        .execute(&mut *transaction)
        .await?;

        sqlx::query(
            "INSERT INTO deployment_history (
                bot_id, action, container_id, container_name, version, image,
                image_digest, volume_names_json, status, recorded_at
             ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(deployment.bot_id)
        .bind(deployment.action)
        .bind(deployment.container_id)
        .bind(deployment.container_name)
        .bind(deployment.version)
        .bind(deployment.image)
        .bind(deployment.image_digest)
        .bind(&volumes_json)
        .bind(deployment.status)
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

    /// Return every authoritative current deployment for startup reconciliation.
    pub async fn list_current(&self) -> Result<Vec<DeploymentRecord>, StoreError> {
        let rows = sqlx::query_as::<_, CurrentRow>(
            "SELECT bot_id, container_id, container_name, version, image, image_digest,
                    volume_names_json, status, deployed_at
             FROM deployments ORDER BY bot_id",
        )
        .fetch_all(&self.pool)
        .await?;
        rows.into_iter().map(DeploymentRecord::try_from).collect()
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


#[cfg(test)]
mod tests {
    use super::{DeploymentStore, DeploymentWrite};
    use std::path::{Path, PathBuf};
    use tempfile::tempdir;

    #[tokio::test]
    async fn deployment_writes_are_atomic_and_history_is_preserved() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("noscape.db");
        let store = DeploymentStore::connect(database.to_str().expect("database path"))
            .await
            .expect("initialize store");

        store.record_deployment(DeploymentWrite {
            bot_id: "sample-bot", container_id: "container-old", container_name: "sample-old",
            version: "1.0.0", image: "ghcr.io/vzsca/sample-bot:1.0.0", image_digest: "sha256:old",
            volume_names: &["noscape-sample-bot-data".to_owned()], status: "running", action: "install",
        }).await.expect("record initial deployment");

        store.record_deployment(DeploymentWrite {
            bot_id: "sample-bot", container_id: "container-new", container_name: "sample-new",
            version: "1.1.0", image: "ghcr.io/vzsca/sample-bot:1.1.0", image_digest: "sha256:new",
            volume_names: &["noscape-sample-bot-data".to_owned()], status: "running", action: "update",
        }).await.expect("record update");

        let current = store.get_current("sample-bot").await
            .expect("read current deployment").expect("current deployment exists");
        assert_eq!(current.container_id, "container-new");
        assert_eq!(current.version, "1.1.0");
        assert_eq!(current.volume_names, vec!["noscape-sample-bot-data"]);

        let all_current = store.list_current().await
            .expect("list current deployments");
        assert_eq!(all_current.len(), 1);
        assert_eq!(all_current[0].bot_id, "sample-bot");
        assert_eq!(all_current[0].container_id, "container-new");

        let history = store.list_history("sample-bot", 20).await
            .expect("read history");
        assert_eq!(history.len(), 2);
        assert_eq!(history[0].action, "update");
        assert_eq!(history[1].action, "install");

        let previous = store.get_previous("sample-bot", "container-new").await
            .expect("read previous deployment").expect("previous deployment exists");
        assert_eq!(previous.container_id, "container-old");
        assert_eq!(previous.version, "1.0.0");
    }

    #[tokio::test]
    async fn failed_history_insert_rolls_back_current_deployment() {
        let store = DeploymentStore::connect(":memory:")
            .await
            .expect("initialize in-memory store");
        sqlx::query(
            "CREATE TRIGGER reject_history_insert
             BEFORE INSERT ON deployment_history
             BEGIN
                SELECT RAISE(ABORT, 'injected history failure');
             END;",
        )
        .execute(&store.pool)
        .await
        .expect("install failure-injection trigger");

        let result = store.record_deployment(DeploymentWrite {
            bot_id: "sample-bot",
            container_id: "container-1",
            container_name: "noscape-sample-bot",
            version: "1.2.3",
            image: "ghcr.io/vzsca/sample-bot:1.2.3",
            image_digest: "sha256:abc123",
            volume_names: &[],
            status: "running",
            action: "install",
        }).await;

        assert!(result.is_err());
        assert!(store.get_current("sample-bot").await
            .expect("query current state").is_none());
        assert!(store.list_history("sample-bot", 20).await
            .expect("query history").is_empty());
    }

    #[tokio::test]
    async fn reopening_database_creates_verified_backup() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("noscape.db");
        let database_path = database.to_str().expect("database path");
        let store = DeploymentStore::connect(database_path)
            .await
            .expect("initialize store");
        store.record_deployment(DeploymentWrite {
            bot_id: "sample-bot",
            container_id: "container-1",
            container_name: "noscape-sample-bot",
            version: "1.2.3",
            image: "ghcr.io/vzsca/sample-bot:1.2.3",
            image_digest: "sha256:abc123",
            volume_names: &[],
            status: "running",
            action: "install",
        }).await.expect("record deployment");
        drop(store);

        let reopened = DeploymentStore::connect(database_path)
            .await
            .expect("reopen store and create backup");
        assert_eq!(
            reopened.get_current("sample-bot").await
                .expect("read deployment").expect("deployment exists").version,
            "1.2.3"
        );
        let backup_path = format!("{database_path}.backup");
        assert!(Path::new(&backup_path).is_file());
        drop(reopened);
        let refreshed = DeploymentStore::connect(database_path)
            .await
            .expect("replace existing backup safely");
        assert_eq!(
            refreshed.get_current("sample-bot").await
                .expect("read refreshed deployment").expect("deployment exists").version,
            "1.2.3"
        );
        assert!(!Path::new(&format!("{backup_path}.previous")).exists());
        drop(refreshed);
        let backup = DeploymentStore::connect(&backup_path)
            .await
            .expect("open verified backup");
        assert_eq!(
            backup.get_current("sample-bot").await
                .expect("read backup").expect("backup has deployment").version,
            "1.2.3"
        );
    }

    #[tokio::test]
    async fn backup_history_lists_verified_snapshots_and_restores_selected_version() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("noscape.db");
        let path = database.to_str().expect("database path");

        let first = DeploymentStore::connect(path).await.expect("initialize");
        first.record_deployment(DeploymentWrite {
            bot_id: "sample-bot", container_id: "container-1",
            container_name: "noscape-sample-bot", version: "1.0.0",
            image: "ghcr.io/vzsca/sample-bot:1.0.0", image_digest: "sha256:one",
            volume_names: &[], status: "running", action: "install",
        }).await.expect("record v1");
        drop(first);

        let snapshot_one = DeploymentStore::connect(path).await.expect("archive v1");
        drop(snapshot_one);
        let second = DeploymentStore::connect(path).await.expect("reopen v1");
        second.record_deployment(DeploymentWrite {
            bot_id: "sample-bot", container_id: "container-2",
            container_name: "noscape-sample-bot", version: "2.0.0",
            image: "ghcr.io/vzsca/sample-bot:2.0.0", image_digest: "sha256:two",
            volume_names: &[], status: "running", action: "update",
        }).await.expect("record v2");
        drop(second);
        let snapshot_two = DeploymentStore::connect(path).await.expect("archive v2");
        drop(snapshot_two);

        let backups = DeploymentStore::list_backups(path).await.expect("list backups");
        let oldest = backups.iter()
            .filter(|backup| backup.name.ends_with(".sqlite3"))
            .min_by(|left, right| left.name.cmp(&right.name))
            .expect("at least one archived backup");
        assert!(oldest.valid);
        let selected_name = oldest.name.clone();

        DeploymentStore::restore_backup(path, &selected_name)
            .await.expect("restore selected backup");
        assert!(Path::new(&format!("{path}.pre-restore")).is_file());

        let restored = DeploymentStore::connect(path).await.expect("open restored database");
        assert_eq!(
            restored.get_current("sample-bot").await.expect("read restored")
                .expect("deployment exists").version,
            "1.0.0"
        );
        let safety_path = format!("{path}.pre-restore");
        let safety = DeploymentStore::connect(&safety_path).await
            .expect("open pre-restore safety copy");
        assert_eq!(
            safety.get_current("sample-bot").await.expect("read safety copy")
                .expect("deployment exists").version,
            "2.0.0"
        );
    }

    #[tokio::test]
    async fn restore_rejects_path_traversal_and_unknown_backup_names() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("noscape.db");
        let path = database.to_str().expect("database path");
        DeploymentStore::connect(path).await.expect("initialize store");

        assert!(DeploymentStore::restore_backup(path, "../outside.sqlite3")
            .await.is_err());
        assert!(DeploymentStore::restore_backup(path, "missing.sqlite3")
            .await.is_err());
    }

    #[tokio::test]
    async fn corrupt_database_fails_closed() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("corrupt.db");
        std::fs::write(&database, b"not a sqlite database")
            .expect("write corrupt database");
        let error = match DeploymentStore::connect(database.to_str().expect("database path")).await {
            Err(error) => error,
            Ok(_) => panic!("corrupt database must be rejected"),
        };
        assert!(matches!(error, super::StoreError::IntegrityCheckFailed(_)), "unexpected restore error: {error:?}");
    }

    #[tokio::test]
    async fn newer_database_schema_is_rejected_without_migration() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("future.db");
        let path = database.to_str().expect("database path");
        let store = DeploymentStore::connect(path).await.expect("initialize store");
        sqlx::query("PRAGMA user_version = 99")
            .execute(&store.pool)
            .await
            .expect("set future schema version");
        drop(store);

        let error = match DeploymentStore::connect(path).await {
            Err(error) => error,
            Ok(_) => panic!("newer schema must not be modified"),
        };
        assert!(matches!(
            error,
            super::StoreError::UnsupportedSchemaVersion(99)
        ));
    }

    #[tokio::test]
    async fn restore_refuses_corrupt_active_database_without_modifying_it() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("noscape.db");
        let path = database.to_str().expect("database path");
        let store = DeploymentStore::connect(path).await.expect("initialize store");
        store.record_deployment(DeploymentWrite {
            bot_id: "sample-bot", container_id: "container-1",
            container_name: "noscape-sample-bot", version: "1.0.0",
            image: "ghcr.io/vzsca/sample-bot:1.0.0", image_digest: "sha256:one",
            volume_names: &[], status: "running", action: "install",
        }).await.expect("record deployment");
        store.pool.close().await;

        // Backups are produced when an existing database is reopened.
        let reopened = DeploymentStore::connect(path).await.expect("create verified backup");
        reopened.pool.close().await;

        // Ensure every SQLite handle is closed before replacing the active file
        // with deliberately corrupt bytes; otherwise a lingering connection may
        // flush its cached pages back to the path after the write.
        let corrupt = b"corrupt-active-database";
        std::fs::write(&database, corrupt).expect("corrupt active database");
        let error = DeploymentStore::restore_backup(path, "noscape.db.backup")
            .await.expect_err("corrupt active database must be rejected");
        assert!(
            matches!(error, super::StoreError::IntegrityCheckFailed(_)),
            "unexpected restore error: {error:?}"
        );
        assert_eq!(std::fs::read(&database).expect("read active database"), corrupt);
    }

    #[tokio::test]
    async fn restore_rejects_corrupt_backup_without_changing_active_database() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("noscape.db");
        let path = database.to_str().expect("database path");
        let store = DeploymentStore::connect(path).await.expect("initialize store");
        store.record_deployment(DeploymentWrite {
            bot_id: "sample-bot", container_id: "container-2",
            container_name: "noscape-sample-bot", version: "2.0.0",
            image: "ghcr.io/vzsca/sample-bot:2.0.0", image_digest: "sha256:two",
            volume_names: &[], status: "running", action: "update",
        }).await.expect("record active deployment");
        drop(store);

        let archive_dir = PathBuf::from(format!("{path}.backups"));
        std::fs::create_dir_all(&archive_dir).expect("create backup directory");
        let corrupt = archive_dir.join("corrupt.sqlite3");
        std::fs::write(&corrupt, b"not a sqlite database").expect("write corrupt backup");

        assert!(DeploymentStore::restore_backup(path, "corrupt.sqlite3").await.is_err());
        let active = DeploymentStore::connect(path).await.expect("reopen active database");
        assert_eq!(
            active.get_current("sample-bot").await.expect("read active")
                .expect("deployment exists").version,
            "2.0.0"
        );
    }

    #[tokio::test]
    async fn restore_rejects_future_schema_without_changing_active_database() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("noscape.db");
        let path = database.to_str().expect("database path");
        let store = DeploymentStore::connect(path).await.expect("initialize store");
        store.record_deployment(DeploymentWrite {
            bot_id: "sample-bot", container_id: "container-2",
            container_name: "noscape-sample-bot", version: "2.0.0",
            image: "ghcr.io/vzsca/sample-bot:2.0.0", image_digest: "sha256:two",
            volume_names: &[], status: "running", action: "update",
        }).await.expect("record active deployment");
        drop(store);

        let archive_dir = PathBuf::from(format!("{path}.backups"));
        std::fs::create_dir_all(&archive_dir).expect("create backup directory");
        let future = archive_dir.join("future.sqlite3");
        std::fs::copy(&database, &future).expect("copy active database");
        let options = super::SqliteConnectOptions::new()
            .filename(&future)
            .create_if_missing(false);
        let future_pool = super::SqlitePoolOptions::new()
            .max_connections(1)
            .connect_with(options)
            .await
            .expect("open future-schema backup");
        sqlx::query("PRAGMA user_version = 99")
            .execute(&future_pool)
            .await
            .expect("set future schema version");
        future_pool.close().await;

        let error = DeploymentStore::restore_backup(path, "future.sqlite3")
            .await.expect_err("future schema must be rejected");
        assert!(matches!(error, super::StoreError::UnsupportedSchemaVersion(99)));

        let active = DeploymentStore::connect(path).await.expect("reopen active database");
        assert_eq!(
            active.get_current("sample-bot").await.expect("read active")
                .expect("deployment exists").version,
            "2.0.0"
        );
    }

    #[tokio::test]
    async fn connect_recovers_database_displaced_by_interrupted_restore() {
        let directory = tempdir().expect("temporary directory");
        let database = directory.path().join("noscape.db");
        let path = database.to_str().expect("database path");
        let store = DeploymentStore::connect(path).await.expect("initialize");
        store.record_deployment(DeploymentWrite {
            bot_id: "sample-bot", container_id: "container-1",
            container_name: "noscape-sample-bot", version: "1.0.0",
            image: "ghcr.io/vzsca/sample-bot:1.0.0", image_digest: "sha256:one",
            volume_names: &[], status: "running", action: "install",
        }).await.expect("record deployment");
        drop(store);

        let displaced = PathBuf::from(format!("{path}.restore.old"));
        std::fs::rename(&database, &displaced).expect("simulate interrupted promotion");
        assert!(!database.exists());

        let recovered = DeploymentStore::connect(path).await.expect("recover before opening");
        assert_eq!(
            recovered.get_current("sample-bot").await.expect("read recovered")
                .expect("deployment exists").version,
            "1.0.0"
        );
        assert!(database.is_file());
        assert!(!displaced.exists());
    }

    #[tokio::test]
    async fn missing_deployment_returns_none_and_history_is_empty() {
        let store = DeploymentStore::connect(":memory:")
            .await
            .expect("initialize in-memory store");
        assert!(store.get_current("missing-bot").await.expect("query succeeds").is_none());
        assert!(store.list_history("missing-bot", 20).await.expect("query succeeds").is_empty());
    }
}
