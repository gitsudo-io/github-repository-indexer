"""Application settings, read from the environment."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ModelBackend = Literal["auto", "mlx", "torch"]
LogLevel = Literal["critical", "error", "warning", "info", "debug", "trace"]


class Settings(BaseSettings):
    """Settings for the indexer.

    Each field can be set with an environment variable that has the `INDEXER_` prefix,
    for example `INDEXER_PORT=8080`. In development, `.envrc` sets them (see `direnv`).
    """

    model_config = SettingsConfigDict(
        env_prefix="INDEXER_",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8080
    log_level: LogLevel = "info"
    github_webhook_secret: SecretStr | None = None
    github_token: SecretStr | None = None
    """A GitHub token for the REST API. Only the backfill script uses it. It is optional."""
    tmp_dir: Path = Path("tmp")
    database_url: SecretStr | None = None
    save_delivery_files: bool = False
    model_backend: ModelBackend = "auto"
    """The library that runs the models: see `adapters/outbound/models.py`."""
    job_workers: int = 2
    job_max_keys: int = 16
    job_debounce_ms: int = 100
    job_related: bool = True
    """Queue a job that computes the related list of each new or changed item."""


@lru_cache
def get_settings() -> Settings:
    """Return the settings, read once per process."""
    return Settings()
