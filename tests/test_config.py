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
