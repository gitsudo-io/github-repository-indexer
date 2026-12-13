"""Application settings, read from the environment and from `.env`."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["critical", "error", "warning", "info", "debug", "trace"]


class Settings(BaseSettings):
    """Settings for the indexer.

    Each field can be set with an environment variable that has the `INDEXER_` prefix,
    for example `INDEXER_PORT=8080`, or in a `.env` file in the working directory.
    """

    model_config = SettingsConfigDict(
        env_prefix="INDEXER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8080
    log_level: LogLevel = "info"


@lru_cache
def get_settings() -> Settings:
    """Return the settings, read once per process."""
    return Settings()
