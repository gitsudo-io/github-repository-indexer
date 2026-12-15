"""Tests of the start-up check for the `vector` extension (pgvector)."""

import asyncio
import logging
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from postgres_support import apply_migrations, fresh_database, needs_postgres
from pydantic import SecretStr

import indexer.app as app_module
from indexer.app import MissingVectorExtensionError, create_app, require_vector_extension
from indexer.config import Settings


class FakeCursor:
    def __init__(self, row: tuple[bool] | None) -> None:
        self._row = row

    async def fetchone(self) -> tuple[bool] | None:
        return self._row


class FakeConnection:
    """Answers the three queries of the check: available, installed, and usable."""

    def __init__(self, *, available: bool, installed: bool, usable: bool) -> None:
        self._answers = {"pg_available_extensions": available, "pg_extension": installed}
        self._usable = usable

    async def __aenter__(self) -> FakeConnection:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, query: str) -> FakeCursor:
        if "::vector" in query:
            if not self._usable:
                raise psycopg.errors.UndefinedFunction("operator does not exist: vector <=> vector")
            return FakeCursor((True,))
        [answer] = [value for name, value in self._answers.items() if name in query]
        return FakeCursor((answer,))


def postgres_with(
    monkeypatch: pytest.MonkeyPatch,
    *,
    available: bool = True,
    installed: bool = True,
    usable: bool = True,
) -> None:
    async def connect(*args: Any, **kwargs: Any) -> FakeConnection:
        return FakeConnection(available=available, installed=installed, usable=usable)

    monkeypatch.setattr(app_module.psycopg.AsyncConnection, "connect", connect)


def test_the_check_passes_when_the_extension_is_available_installed_and_usable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres_with(monkeypatch)

    asyncio.run(require_vector_extension("postgresql://x"))


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        ({"available": False, "installed": False}, "not available"),
        ({"installed": False}, "not installed.*migrate-db"),
        ({"usable": False}, "does not work"),
    ],
)
def test_the_check_says_which_of_the_three_failed(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, bool], message: str
) -> None:
    postgres_with(monkeypatch, **answers)

    with pytest.raises(MissingVectorExtensionError, match=message):
        asyncio.run(require_vector_extension("postgresql://x"))


@needs_postgres
def test_the_check_fails_on_a_database_that_is_not_migrated() -> None:
    with fresh_database() as url, pytest.raises(MissingVectorExtensionError, match="not installed"):
        asyncio.run(require_vector_extension(url))


@needs_postgres
def test_the_check_passes_on_a_migrated_database() -> None:
    with fresh_database() as url:
        apply_migrations(url)
        asyncio.run(require_vector_extension(url))


def test_the_check_only_warns_when_postgres_is_not_reachable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    url = "postgresql://nobody:nothing@127.0.0.1:1/none"  # port 1: nothing listens there

    with caplog.at_level(logging.WARNING, logger="indexer.app"):
        asyncio.run(require_vector_extension(url))

    assert "not reachable" in caplog.text


def test_the_service_does_not_start_without_the_extension(monkeypatch: pytest.MonkeyPatch) -> None:
    postgres_with(monkeypatch, installed=False)
    settings = Settings(
        github_webhook_secret=SecretStr("s"), database_url=SecretStr("postgresql://x/y")
    )

    with pytest.raises(MissingVectorExtensionError), TestClient(create_app(settings)):
        pass
