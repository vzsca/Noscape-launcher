"""SQLite persistence for deployment metadata; runtime secrets are never stored."""
from __future__ import annotations

import json
import os
import shutil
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
        self.backup_dir = (
            None if self.database_path == ":memory:"
            else Path(f"{self.database_path}.backups")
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
            self._archive_verified_backup()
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

    def _archive_verified_backup(self, retention: int = 10) -> None:
        if self.backup_path is None or self.backup_dir is None:
            return
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        archive = self.backup_dir / f"{stamp}.sqlite3"
        shutil.copy2(self.backup_path, archive)
        with sqlite3.connect(archive) as connection:
            result = connection.execute("PRAGMA integrity_check").fetchone()
            if not result or result[0] != "ok":
                archive.unlink(missing_ok=True)
                raise DatabaseIntegrityError("Archived SQLite backup failed integrity_check")
        archives = sorted(
            self.backup_dir.glob("*.sqlite3"),
            key=lambda item: item.name,
            reverse=True,
        )
        for expired in archives[retention:]:
            expired.unlink(missing_ok=True)

    @classmethod
    def list_backups(cls, database_path: str | Path) -> list[dict[str, Any]]:
        raw_path = str(database_path)
        if raw_path == ":memory:":
            return []
        database = Path(raw_path).expanduser()
        candidates = []
        latest = Path(f"{database}.backup")
        if latest.is_file():
            candidates.append(latest)
        archive_dir = Path(f"{database}.backups")
        if archive_dir.is_dir():
            candidates.extend(sorted(
                archive_dir.glob("*.sqlite3"),
                key=lambda item: item.name,
                reverse=True,
            ))
        results = []
        for candidate in candidates:
            try:
                with sqlite3.connect(f"file:{candidate}?mode=ro", uri=True) as connection:
                    integrity = connection.execute("PRAGMA integrity_check").fetchone()
                    schema_version = connection.execute("PRAGMA user_version").fetchone()[0]
                    tables = {
                        row[0] for row in connection.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        )
                    }
                    if (
                        not integrity
                        or integrity[0] != "ok"
                        or schema_version > 1
                        or not {"deployments", "deployment_history"}.issubset(tables)
                    ):
                        continue
                stat = candidate.stat()
                results.append({
                    "name": candidate.name,
                    "path": str(candidate),
                    "size_bytes": stat.st_size,
                    "modified_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
                    "schema_version": schema_version,
                    "valid": True,
                })
            except (OSError, sqlite3.DatabaseError):
                continue
        return results

    @classmethod
    def restore_backup(
        cls, database_path: str | Path, backup_name: str
    ) -> dict[str, str]:
        raw_path = str(database_path)
        if raw_path == ":memory:":
            raise ValueError("In-memory databases cannot be restored")
        if not backup_name or Path(backup_name).name != backup_name:
            raise ValueError("Backup name must be a plain filename")
        database = Path(raw_path).expanduser()
        latest = Path(f"{database}.backup")
        archive_dir = Path(f"{database}.backups")
        if backup_name == latest.name:
            source = latest
        else:
            source = archive_dir / backup_name
        if not source.is_file() or source.resolve().parent not in {
            latest.parent.resolve(), archive_dir.resolve()
        }:
            raise FileNotFoundError("Requested backup does not exist")
        if source.suffix != ".sqlite3" and source != latest:
            raise ValueError("Unsupported backup file type")

        def verify(path: Path) -> int:
            try:
                with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as connection:
                    integrity = connection.execute("PRAGMA integrity_check").fetchone()
                    version = connection.execute("PRAGMA user_version").fetchone()[0]
                    if not integrity or integrity[0] != "ok":
                        raise DatabaseIntegrityError("Selected backup failed integrity_check")
                    if version > 1:
                        raise UnsupportedDatabaseVersion(
                            f"Backup schema version {version} is newer than supported version 1"
                        )
                    tables = {
                        row[0] for row in connection.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        )
                    }
                    if not {"deployments", "deployment_history"}.issubset(tables):
                        raise DatabaseIntegrityError("Selected backup has an incomplete schema")
                    return version
            except sqlite3.DatabaseError as exc:
                raise DatabaseIntegrityError(
                    f"Selected backup is not a readable SQLite database: {path.name}"
                ) from exc

        version = verify(source)
        database.parent.mkdir(parents=True, exist_ok=True)
        staged = Path(f"{database}.restore.tmp")
        safety_copy = Path(f"{database}.pre-restore")
        shutil.copy2(source, staged)
        verify(staged)
        if database.exists():
            # The Core must be stopped. Never continue if a WAL checkpoint cannot
            # complete: deleting sidecars in that state could discard committed data.
            try:
                # Validate read-only first. Opening a corrupt file in writable
                # SQLite mode can rewrite its header before integrity_check fails.
                with sqlite3.connect(
                    f"file:{database}?mode=ro", uri=True, timeout=5.0
                ) as inspection:
                    active_result = inspection.execute("PRAGMA integrity_check").fetchone()
                    if not active_result or active_result[0] != "ok":
                        raise DatabaseIntegrityError(
                            "Active database failed integrity_check; refusing to replace it"
                        )
                with sqlite3.connect(database, timeout=5.0) as active:
                    checkpoint = active.execute("PRAGMA wal_checkpoint(FULL)").fetchone()
                    if checkpoint and checkpoint[0] != 0:
                        raise DatabaseIntegrityError(
                            "Active database WAL checkpoint is busy; stop all Core "
                            "processes and retry restoration"
                        )
                    # SQLite's backup API captures a consistent snapshot, including
                    # committed WAL content, instead of copying a possibly stale main file.
                    with sqlite3.connect(safety_copy, timeout=5.0) as safety:
                        active.backup(safety)
                        safety_result = safety.execute("PRAGMA integrity_check").fetchone()
                        if not safety_result or safety_result[0] != "ok":
                            raise DatabaseIntegrityError(
                                "Pre-restore safety snapshot failed integrity_check"
                            )
            except sqlite3.DatabaseError as exc:
                raise DatabaseIntegrityError(
                    "Could not safely checkpoint and preserve the active database; "
                    "restoration was not applied"
                ) from exc
        # The replacement is atomic on the same filesystem. Only remove old WAL
        # sidecars after a successful checkpoint and verified safety snapshot.
        for suffix in ("-wal", "-shm"):
            Path(f"{database}{suffix}").unlink(missing_ok=True)
        os.replace(staged, database)
        return {
            "database": str(database),
            "restored_from": source.name,
            "safety_copy": str(safety_copy) if safety_copy.exists() else "",
            "schema_version": str(version),
        }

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
