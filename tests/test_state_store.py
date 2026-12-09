from noscape_core.state_store import DeploymentStore


def deployment(**overrides):
    data = {
        "bot_id": "sample-bot",
        "container_id": "container-1",
        "container_name": "noscape-sample-bot",
        "version": "1.2.3",
        "image": "ghcr.io/vzsca/sample-bot:1.2.3",
        "image_digest": "sha256:abc123",
        "volume_names": ["noscape-sample-bot-data"],
        "status": "running",
    }
    data.update(overrides)
    return data


def test_record_deployment_persists_current_state_and_history(tmp_path):
    store = DeploymentStore(tmp_path / "noscape.db")
    store.record_deployment(**deployment())

    current = store.get_current("sample-bot")
    history = store.list_history("sample-bot")

    assert current["version"] == "1.2.3"
    assert current["volume_names"] == ["noscape-sample-bot-data"]
    assert store.list_current() == [current]
    assert history[0]["action"] == "install"
    assert history[0]["image_digest"] == "sha256:abc123"


def test_record_deployment_keeps_history_when_current_version_changes(tmp_path):
    store = DeploymentStore(tmp_path / "noscape.db")
    store.record_deployment(**deployment())
    store.record_deployment(
        **deployment(
            container_id="container-2",
            version="1.3.0",
            image="ghcr.io/vzsca/sample-bot:1.3.0",
            image_digest="sha256:def456",
            action="update",
        )
    )

    assert store.get_current("sample-bot")["version"] == "1.3.0"
    assert [item["version"] for item in store.list_history("sample-bot")] == [
        "1.3.0", "1.2.3"
    ]


def test_store_does_not_persist_runtime_environment_or_secrets(tmp_path):
    database = tmp_path / "noscape.db"
    store = DeploymentStore(database)
    store.record_deployment(**deployment())

    raw = database.read_bytes()
    assert b"DISCORD_TOKEN" not in raw
    assert b"secret-value" not in raw


def test_unknown_bot_has_no_deployment_record(tmp_path):
    store = DeploymentStore(tmp_path / "noscape.db")
    assert store.get_current("missing") is None
    assert store.list_history("missing") == []


def test_in_memory_store_keeps_schema_and_records_across_operations():
    store = DeploymentStore(":memory:")
    store.record_deployment(**deployment())

    assert store.get_current("sample-bot")["container_id"] == "container-1"
    assert store.list_history("sample-bot")[0]["version"] == "1.2.3"



def test_tilde_database_path_is_expanded_before_opening(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    store = DeploymentStore("~/noscape/data.db")
    store.record_deployment(**deployment())

    expected = home / "noscape" / "data.db"
    assert store.database_path == str(expected)
    assert expected.is_file()
    assert store.get_current("sample-bot")["version"] == "1.2.3"



def test_failed_history_insert_rolls_back_current_deployment(tmp_path):
    store = DeploymentStore(tmp_path / "noscape.db")
    with store._connect() as connection:
        connection.execute(
            """
            CREATE TRIGGER reject_history_insert
            BEFORE INSERT ON deployment_history
            BEGIN
                SELECT RAISE(ABORT, 'injected history failure');
            END;
            """
        )

    import pytest
    with pytest.raises(Exception, match="injected history failure"):
        store.record_deployment(**deployment())

    assert store.get_current("sample-bot") is None
    assert store.list_history("sample-bot") == []



def test_reopening_store_creates_verified_consistent_backup(tmp_path):
    import sqlite3

    database = tmp_path / "noscape.db"
    first = DeploymentStore(database)
    first.record_deployment(**deployment())

    reopened = DeploymentStore(database)

    backup = tmp_path / "noscape.db.backup"
    assert reopened.get_current("sample-bot")["version"] == "1.2.3"
    assert backup.is_file()
    with sqlite3.connect(backup) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute(
            "SELECT version FROM deployments WHERE bot_id = 'sample-bot'"
        ).fetchone()[0] == "1.2.3"


def test_corrupt_database_fails_closed_without_overwriting_existing_backup(tmp_path):
    import pytest
    from noscape_core.state_store import DatabaseIntegrityError

    database = tmp_path / "noscape.db"
    backup = tmp_path / "noscape.db.backup"
    backup.write_bytes(b"known-good-backup")
    database.write_bytes(b"not a sqlite database")

    with pytest.raises(DatabaseIntegrityError, match="no automatic restore"):
        DeploymentStore(database)

    assert backup.read_bytes() == b"known-good-backup"


def test_database_schema_version_is_recorded_and_newer_versions_are_rejected(tmp_path):
    import sqlite3
    import pytest
    from noscape_core.state_store import UnsupportedDatabaseVersion

    database = tmp_path / "noscape.db"
    DeploymentStore(database)
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        connection.execute("PRAGMA user_version = 99")

    with pytest.raises(UnsupportedDatabaseVersion, match="newer than supported"):
        DeploymentStore(database)



def test_backup_history_lists_verified_snapshots_and_restores_offline(tmp_path):
    import sqlite3

    database = tmp_path / "noscape.db"
    first = DeploymentStore(database)
    first.record_deployment(**deployment(version="1.0.0"))
    DeploymentStore(database)  # creates the first verified archive

    second = DeploymentStore(database)
    second.record_deployment(**deployment(
        version="2.0.0",
        container_id="container-2",
        image="ghcr.io/vzsca/sample-bot:2.0.0",
        image_digest="sha256:def456",
        action="update",
    ))
    DeploymentStore(database)  # archives the second state

    backups = DeploymentStore.list_backups(database)
    archived = [item for item in backups if item["name"].endswith(".sqlite3")]
    assert len(archived) >= 2
    assert all(item["valid"] for item in backups)
    oldest = sorted(archived, key=lambda item: item["name"])[0]

    result = DeploymentStore.restore_backup(database, oldest["name"])

    assert result["restored_from"] == oldest["name"]
    assert (tmp_path / "noscape.db.pre-restore").is_file()
    restored = DeploymentStore(database)
    assert restored.get_current("sample-bot")["version"] == "1.0.0"
    with sqlite3.connect(tmp_path / "noscape.db.pre-restore") as connection:
        assert connection.execute(
            "SELECT version FROM deployments WHERE bot_id = 'sample-bot'"
        ).fetchone()[0] == "2.0.0"


def test_restore_rejects_path_traversal_and_unknown_backups(tmp_path):
    import pytest

    database = tmp_path / "noscape.db"
    DeploymentStore(database)
    with pytest.raises(ValueError, match="plain filename"):
        DeploymentStore.restore_backup(database, "../outside.sqlite3")
    with pytest.raises(FileNotFoundError):
        DeploymentStore.restore_backup(database, "missing.sqlite3")



def test_backup_listing_excludes_integral_but_incomplete_sqlite_files(tmp_path):
    import sqlite3

    database = tmp_path / "noscape.db"
    DeploymentStore(database)
    archive_dir = tmp_path / "noscape.db.backups"
    archive_dir.mkdir()
    incomplete = archive_dir / "incomplete.sqlite3"
    with sqlite3.connect(incomplete) as connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")

    assert all(
        item["name"] != "incomplete.sqlite3"
        for item in DeploymentStore.list_backups(database)
    )


def test_restore_rejects_corrupt_backup_without_changing_active_database(tmp_path):
    import pytest
    from noscape_core.state_store import DatabaseIntegrityError

    database = tmp_path / "noscape.db"
    store = DeploymentStore(database)
    store.record_deployment(**deployment(version="2.0.0"))
    archive_dir = tmp_path / "noscape.db.backups"
    archive_dir.mkdir()
    corrupt = archive_dir / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a sqlite database")

    with pytest.raises(DatabaseIntegrityError):
        DeploymentStore.restore_backup(database, corrupt.name)

    assert DeploymentStore(database).get_current("sample-bot")["version"] == "2.0.0"


def test_restore_rejects_future_schema_without_changing_active_database(tmp_path):
    import shutil
    import sqlite3
    import pytest
    from noscape_core.state_store import UnsupportedDatabaseVersion

    database = tmp_path / "noscape.db"
    store = DeploymentStore(database)
    store.record_deployment(**deployment(version="2.0.0"))
    archive_dir = tmp_path / "noscape.db.backups"
    archive_dir.mkdir()
    future = archive_dir / "future.sqlite3"
    shutil.copy2(database, future)
    with sqlite3.connect(future) as connection:
        connection.execute("PRAGMA user_version = 99")

    with pytest.raises(UnsupportedDatabaseVersion):
        DeploymentStore.restore_backup(database, future.name)

    assert DeploymentStore(database).get_current("sample-bot")["version"] == "2.0.0"

def test_restore_refuses_corrupt_active_database_and_preserves_it(tmp_path):
    import pytest
    from noscape_core.state_store import DatabaseIntegrityError

    database = tmp_path / "noscape.db"
    store = DeploymentStore(database)
    store.record_deployment(**deployment(version="1.0.0"))
    DeploymentStore(database)  # create a valid restore source
    backup = tmp_path / "noscape.db.backup"
    original_backup = backup.read_bytes()
    database.write_bytes(b"corrupt-active-database")

    with pytest.raises(DatabaseIntegrityError, match="Active database"):
        DeploymentStore.restore_backup(database, backup.name)

    assert database.read_bytes() == b"corrupt-active-database"
    assert backup.read_bytes() == original_backup
