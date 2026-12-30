from pathlib import Path

import pytest
from pydantic import ValidationError

from docwatcher.config import Settings
from docwatcher.database import database_url


@pytest.fixture
def config_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for name in (
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "DB_USER",
        "DB_PASSWORD",
        "API_PORT",
        "APP_ENV",
        "LOG_LEVEL",
    ):
        monkeypatch.delenv(name, raising=False)
    Path(".env").write_text(
        "DB_HOST=localhost\nDB_PORT=5433\nDB_NAME=test\nDB_USER=user\n"
        "DB_PASSWORD='example@%:/value'\nAPP_ENV=testing\nAPI_PORT=8100\n"
    )


@pytest.mark.usefixtures("config_env")
def test_settings_precedence_and_secret_masking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DB_HOST", "postgres")
    monkeypatch.setenv("DB_PORT", "5432")
    settings = Settings()
    url = database_url(settings.db)
    assert (url.host, url.port, url.database) == ("postgres", 5432, "test")
    assert url.password == "example@%:/value"
    assert url.password not in repr(settings)
    assert url.password not in settings.model_dump_json()
    assert settings.api_port == 8100
    assert settings.app_env == "testing"


@pytest.mark.usefixtures("config_env")
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DB_PORT", "65536"),
        ("DB_PASSWORD", ""),
        ("DB_NAME", " "),
        ("API_PORT", "0"),
        ("APP_ENV", "invalid"),
        ("LOG_LEVEL", "verbose"),
        ("CACHE_LIMIT", "0"),
        ("QDRANT_TIMEOUT", "-1"),
        ("EMBEDDING_TIMEOUT", "0"),
        ("INDEXER_POLL_SECONDS", "0"),
        ("INDEXER_RECONCILE_SECONDS", "-1"),
    ],
)
def test_invalid_settings(name: str, value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as error:
        Settings()
    assert "example@%:/value" not in str(error.value)


@pytest.mark.parametrize(
    "name", ["S3_CONNECT_TIMEOUT", "S3_READ_TIMEOUT", "S3_MAX_POOL_CONNECTIONS"]
)
@pytest.mark.parametrize("value", ["0", "-1"])
def test_s3_limits_must_be_positive(name: str, value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file="env.example")
    assert error.value.errors()[0]["loc"] == ("s3", name.removeprefix("S3_").lower())
