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
