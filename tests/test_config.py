from noscape_core.config import Settings


def test_defaults_bind_to_loopback(monkeypatch):
    monkeypatch.delenv("NOSCAPE_HOST", raising=False)
    monkeypatch.delenv("NOSCAPE_PORT", raising=False)
    monkeypatch.delenv("NOSCAPE_LOG_LEVEL", raising=False)

    settings = Settings.from_env()

    assert settings.host == "127.0.0.1"
    assert settings.port == 8765
    assert settings.log_level == "info"


def test_custom_port(monkeypatch):
    monkeypatch.setenv("NOSCAPE_PORT", "9000")

    assert Settings.from_env().port == 9000


def test_database_path_expands_home_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NOSCAPE_STATE_DB", "~/noscape/db.sqlite")

    assert Settings.from_env().state_db == str(tmp_path / "noscape/db.sqlite")


def test_memory_database_path_is_preserved(monkeypatch):
    monkeypatch.setenv("NOSCAPE_STATE_DB", ":memory:")

    assert Settings.from_env().state_db == ":memory:"
