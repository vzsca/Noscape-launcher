"""SQLite persistence for deployment metadata; runtime secrets are never stored."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from collections.abc import Iterator
from typing import Any


class DatabaseIntegrityError(RuntimeError):
    """Raised when the persisted SQLite database fails its integrity check."""


class UnsupportedDatabaseVersion(RuntimeError):
    """Raised when the database schema was created by a newer Core version."""


class DeploymentStore:
    """Persist current deployments and an append-only deployment history."""

    def __init__(self, database_path: str | Path) -> None:
        raw_database_path = str(database_path)
        self.database_path = (
            raw_database_path
            if raw_database_path == ":memory:"
            else str(Path(raw_database_path).expanduser())
        )
        self.backup_path = (
            None if self.database_path == ":memory:"
            else f"{self.database_path}.backup"
        )
        self._memory_lock = threading.RLock()
        self._memory_connection: sqlite3.Connection | None = None
        if self.database_path == ":memory:":
            self._memory_connection = sqlite3.connect(
                ":memory:", timeout=5.0, check_same_thread=False
            )
            self._memory_connection.row_factory = sqlite3.Row
        else:
            Path(self.database_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            self._verify_and_backup_existing_database()
        self._initialize()

    def _verify_and_backup_existing_database(self) -> None:
        database = Path(self.database_path)
        if not database.is_file() or database.stat().st_size == 0:
            return
        temporary_backup = Path(f"{self.backup_path}.tmp")
        try:
            with sqlite3.connect(self.database_path, timeout=5.0) as source:
                result = source.execute("PRAGMA integrity_check").fetchone()
                if not result or result[0] != "ok":
                    detail = result[0] if result else "no result"
                    raise DatabaseIntegrityError(
                        f"SQLite integrity check failed for {self.database_path}: "
                        f"{detail}; preserved backup, if present, at {self.backup_path}"
                    )
                source.execute("PRAGMA wal_checkpoint(FULL)")
                with sqlite3.connect(temporary_backup, timeout=5.0) as destination:
                    source.backup(destination)
                    backup_result = destination.execute(
                        "PRAGMA integrity_check"
                    ).fetchone()
                    if not backup_result or backup_result[0] != "ok":
                        raise DatabaseIntegrityError(
                            "New SQLite backup failed its integrity check"
                        )
            os.replace(temporary_backup, self.backup_path)
        except DatabaseIntegrityError:
            raise
        except sqlite3.DatabaseError as exc:
            raise DatabaseIntegrityError(
                f"SQLite database is unavailable or corrupt; no automatic restore "
                f"was attempted. Backup path: {self.backup_path}"
            ) from exc
        finally:
            try:
                temporary_backup.unlink(missing_ok=True)
            except OSError:
                pass

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self._memory_connection is not None:
            with self._memory_lock:
                try:
                    yield self._memory_connection
                    self._memory_connection.commit()
                except Exception:
                    self._memory_connection.rollback()
                    raise
            return

        connection = sqlite3.connect(self.database_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            schema_version = connection.execute("PRAGMA user_version").fetchone()[0]
            if schema_version > 1:
                raise UnsupportedDatabaseVersion(
                    f"Database schema version {schema_version} is newer than supported version 1"
                )
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS deployments (
                    bot_id TEXT PRIMARY KEY,
                    container_id TEXT NOT NULL,
                    container_name TEXT NOT NULL,
                    version TEXT NOT NULL,
                    image TEXT NOT NULL,
                    image_digest TEXT NOT NULL,
                    volume_names_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    deployed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS deployment_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bot_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    container_id TEXT NOT NULL,
                    container_name TEXT NOT NULL,
                    version TEXT NOT NULL,
                    image TEXT NOT NULL,
                    image_digest TEXT NOT NULL,
                    volume_names_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_deployment_history_bot
                    ON deployment_history(bot_id, id DESC);
                PRAGMA user_version = 1;
                """
            )

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(UTC).isoformat()

    @staticmethod
    def _serialize(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        result["volume_names"] = json.loads(result.pop("volume_names_json"))
        return result

    def record_deployment(
        self,
        *,
        bot_id: str,
        container_id: str,
        container_name: str,
        version: str,
        image: str,
        image_digest: str,
        volume_names: list[str],
        status: str = "running",
        action: str = "install",
    ) -> None:
        """Atomically update current state and append a non-secret history entry."""
        timestamp = self._timestamp()
        volumes_json = json.dumps(sorted(volume_names))
        values = (
            container_id, container_name, version, image, image_digest,
            volumes_json, status, timestamp,
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO deployments (
                    bot_id, container_id, container_name, version, image,
                    image_digest, volume_names_json, status, deployed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bot_id) DO UPDATE SET
                    container_id=excluded.container_id,
                    container_name=excluded.container_name,
                    version=excluded.version,
                    image=excluded.image,
                    image_digest=excluded.image_digest,
                    volume_names_json=excluded.volume_names_json,
                    status=excluded.status,
                    deployed_at=excluded.deployed_at
                """,
                (bot_id, *values),
            )
            connection.execute(
                """
                INSERT INTO deployment_history (
                    bot_id, action, container_id, container_name, version, image,
                    image_digest, volume_names_json, status, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (bot_id, action, *values),
            )

    def list_current(self) -> list[dict[str, Any]]:
        """Return all authoritative deployments for startup reconciliation."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM deployments ORDER BY bot_id"
            ).fetchall()
        return [self._serialize(row) for row in rows]  # type: ignore[misc]

    def get_current(self, bot_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM deployments WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        return self._serialize(row)

    def get_previous(self, bot_id: str, current_container_id: str) -> dict[str, Any] | None:
        """Return the newest retained deployment that is not currently active."""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM deployment_history
                WHERE bot_id = ? AND container_id != ?
                ORDER BY id DESC LIMIT 1
                """,
                (bot_id, current_container_id),
            ).fetchone()
        return self._serialize(row)

    def list_history(self, bot_id: str, limit: int = 20) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(limit, 100))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM deployment_history WHERE bot_id = ? ORDER BY id DESC LIMIT ?",
                (bot_id, bounded_limit),
            ).fetchall()
        return [self._serialize(row) for row in rows]  # type: ignore[misc]
