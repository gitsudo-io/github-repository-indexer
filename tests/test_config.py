import pytest

from indexer.config import Settings


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir("/")  # no .env here
    settings = Settings()

    assert settings.host == "127.0.0.1"
    assert settings.port == 8080
    assert settings.log_level == "info"


def test_reads_prefixed_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INDEXER_PORT", "9001")
    monkeypatch.setenv("INDEXER_LOG_LEVEL", "debug")

    settings = Settings()

    assert settings.port == 9001
    assert settings.log_level == "debug"
