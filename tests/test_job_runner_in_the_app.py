"""Tests of the job runner inside the service: its life, and the whole path (needs Postgres)."""

import json
import time
from collections.abc import Callable, Generator

import psycopg
import pytest
from fakes import HashEmbedder
from fastapi.testclient import TestClient
from payloads import pr_payload
from postgres_support import apply_migrations, fresh_database, needs_postgres
from pydantic import SecretStr

from indexer.adapters.outbound.job_runner_pykka_adapter import JobRunnerPykkaAdapter
from indexer.app import create_app
from indexer.config import Settings
from indexer.webhooks import sign

SECRET = "It's a Secret to Everybody"


class RecordingRunner:
    """A `JobRunner` that only records its calls."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def start(self) -> None:
        self.calls.append("start")

    def notify(self) -> None:
        self.calls.append("notify")

    def stop(self) -> None:
        self.calls.append("stop")


@pytest.fixture
def database_url() -> Generator[str]:
    with fresh_database() as url:
        apply_migrations(url)
        yield url


def settings_for(url: str, *, run_jobs: bool) -> Settings:
    return Settings(
        github_webhook_secret=SecretStr(SECRET),
        database_url=SecretStr(url),
        run_jobs=run_jobs,
        job_workers=1,
        job_debounce_ms=10,
    )


def wait_until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("The condition did not become true in time.")
        time.sleep(0.02)


@needs_postgres
def test_the_service_starts_and_stops_the_runner_it_is_given(database_url: str) -> None:
    runner = RecordingRunner()
    app = create_app(settings=settings_for(database_url, run_jobs=False), job_runner=runner)

    with TestClient(app):
        assert runner.calls == ["start"]

    assert runner.calls == ["start", "stop"]


@needs_postgres
def test_the_runner_is_off_by_default(database_url: str) -> None:
    app = create_app(settings=settings_for(database_url, run_jobs=False))

    with TestClient(app):
        assert app.state.job_runner is None


@needs_postgres
def test_a_webhook_is_projected_and_embedded_by_the_job_of_the_service(database_url: str) -> None:
    app = create_app(
        settings=settings_for(database_url, run_jobs=True), embedder=HashEmbedder(1024)
    )
    payload = pr_payload(pr_id=5, number=3, title="Fix the login bug")
    body = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "d-1",
        "X-GitHub-Hook-Installation-Target-ID": "10",
        "X-Hub-Signature-256": sign(SECRET.encode(), body),
    }

    with TestClient(app) as client:
        assert isinstance(app.state.job_runner, JobRunnerPykkaAdapter)
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 202
        with psycopg.connect(database_url, autocommit=True) as conn:

            def indexed() -> bool:
                return conn.execute("SELECT count(*) FROM pull_request_search").fetchone() == (1,)

            def job_done() -> bool:
                return conn.execute("SELECT status FROM jobs").fetchone() == ("done",)

            wait_until(indexed)
            wait_until(job_done)  # the worker saves the row first, and completes the job after
            jobs = conn.execute("SELECT kind, key, delivery_id FROM jobs").fetchall()

    assert jobs == [("pull_request", 5, "d-1")]  # the webhook made the job, not the test


@needs_postgres
def test_an_event_and_its_job_are_saved_in_one_transaction(database_url: str) -> None:
    import asyncio

    from psycopg_pool import AsyncConnectionPool

    from indexer.adapters.outbound.delivery_store_postgres_adapter import (
        DeliveryStorePostgresAdapter,
    )
    from indexer.domain.delivery import Delivery

    body = json.dumps(pr_payload(pr_id=5)).encode()
    headers = {
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "d-1",
        "X-GitHub-Hook-Installation-Target-ID": "10",
    }
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("DROP TABLE jobs")  # the job cannot be saved

    async def save() -> None:
        pool: AsyncConnectionPool = AsyncConnectionPool(database_url, open=False)
        async with pool:
            await pool.open()
            await DeliveryStorePostgresAdapter(pool).save_with_job(
                Delivery(headers=headers, body=body), 5
            )

    with pytest.raises(psycopg.errors.UndefinedTable):
        asyncio.run(save())

    with psycopg.connect(database_url) as conn:
        assert conn.execute("SELECT count(*) FROM webhook_events").fetchone() == (0,)
