"""Tests of the Postgres pool and the readiness check.

Tests with the `postgres` marker need the compose Postgres (`podman compose up -d`).
They are skipped when it is not reachable.
"""

import asyncio
import os

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import AsyncConnectionPool
from pydantic import SecretStr

from indexer.adapters.outbound.postgres_readiness_check import PostgresReadinessCheck
from indexer.app import create_app
from indexer.config import Settings

DOWN_URL = "postgresql://indexer:indexer@127.0.0.1:1/indexer?connect_timeout=1"
LOCAL_URL = os.environ.get(
    "INDEXER_TEST_DATABASE_URL", "postgresql://indexer:indexer@127.0.0.1:5432/indexer"
)


def postgres_is_up() -> bool:
    try:
        psycopg.connect(LOCAL_URL, connect_timeout=2).close()
    except psycopg.Error:
        return False
    return True


needs_postgres = pytest.mark.skipif(not postgres_is_up(), reason="Postgres is not running")


def check_with(url: str) -> bool:
    async def run() -> bool:
        async with AsyncConnectionPool(url, open=False) as pool:
            return await PostgresReadinessCheck(pool, timeout=1.0)()

    return asyncio.run(run())


def client_with(url: str | None) -> TestClient:
    settings = Settings(
        github_webhook_secret=SecretStr("test-secret"),
        database_url=SecretStr(url) if url else None,
    )
    return TestClient(create_app(settings=settings))


def test_check_is_false_when_postgres_is_down() -> None:
    assert check_with(DOWN_URL) is False


@needs_postgres
def test_check_is_true_when_postgres_is_up() -> None:
    assert check_with(LOCAL_URL) is True


def test_there_is_no_postgres_check_without_a_database_url() -> None:
    assert client_with(None).get("/readyz").json() == {"status": "ready", "checks": {}}


def test_readyz_is_red_when_postgres_is_down() -> None:
    with client_with(DOWN_URL) as client:  # a context manager runs `lifespan`
        response = client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"] == {"postgres": False}


@needs_postgres
def test_readyz_is_green_when_postgres_is_up() -> None:
    with client_with(LOCAL_URL) as client:
        response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json()["checks"] == {"postgres": True}
