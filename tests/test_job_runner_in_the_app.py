"""Tests of the job runner inside the service: its life, and the whole path (needs Postgres)."""

import json
import time
from collections.abc import Callable, Generator

import psycopg
import pytest
from fakes import FakeReranker, HashEmbedder, RecordingRunner
from fastapi.testclient import TestClient
from payloads import issue_payload, pr_payload
from postgres_support import apply_migrations, fresh_database, needs_postgres
from pydantic import SecretStr

from indexer.adapters.outbound.job_runner_pykka_adapter import JobRunnerPykkaAdapter
from indexer.app import create_app
from indexer.config import Settings
from indexer.webhooks import sign

SECRET = "It's a Secret to Everybody"


@pytest.fixture
def database_url() -> Generator[str]:
    with fresh_database() as url:
        apply_migrations(url)
        yield url


def settings_for(url: str) -> Settings:
    return Settings(
        github_webhook_secret=SecretStr(SECRET),
        database_url=SecretStr(url),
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
    app = create_app(settings=settings_for(database_url), job_runner=runner)

    with TestClient(app):
        assert runner.calls == ["start"]

    assert runner.calls == ["start", "stop"]


@needs_postgres
def test_a_webhook_is_projected_and_embedded_by_the_job_of_the_service(database_url: str) -> None:
    app = create_app(
        settings=settings_for(database_url),
        embedder=HashEmbedder(1024),
        related_reranker=FakeReranker(),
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

            def jobs_done() -> bool:
                rows = conn.execute("SELECT status FROM jobs").fetchall()
                return rows == [("done",), ("done",)]

            def related() -> bool:
                return conn.execute(
                    "SELECT related_content_hash FROM pull_request_search"
                ).fetchone() != (None,)

            wait_until(indexed)
            wait_until(jobs_done)  # the worker saves the row first, and completes the job after
            wait_until(related)
            jobs = conn.execute("SELECT kind, key, delivery_id FROM jobs ORDER BY id").fetchall()

    # The webhook made the first job, not the test. The first job added the second one.
    assert jobs == [("pull_request", 5, "d-1"), ("related", 5, None)]


@needs_postgres
def test_an_issue_webhook_is_projected_and_embedded_by_the_job_of_the_service(
    database_url: str,
) -> None:
    app = create_app(
        settings=settings_for(database_url),
        embedder=HashEmbedder(1024),
        related_reranker=FakeReranker(),
    )
    payload = issue_payload(issue_id=8, number=4, title="The parser fails on tabs", labels=["bug"])
    body = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "issues",
        "X-GitHub-Delivery": "d-1",
        "X-GitHub-Hook-Installation-Target-ID": "10",
        "X-Hub-Signature-256": sign(SECRET.encode(), body),
    }

    with TestClient(app) as client:
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 202
        with psycopg.connect(database_url, autocommit=True) as conn:

            def indexed() -> bool:
                return conn.execute("SELECT count(*) FROM issue_search").fetchone() == (1,)

            def jobs_done() -> bool:
                statuses = conn.execute("SELECT status FROM jobs").fetchall()
                return statuses == [("done",), ("done",)]

            wait_until(indexed)
            wait_until(jobs_done)
            jobs = conn.execute("SELECT kind, key, delivery_id FROM jobs ORDER BY id").fetchall()
            title = conn.execute("SELECT title FROM issues WHERE id = 8").fetchone()
            labels = conn.execute("SELECT count(*) FROM issue_labels").fetchone()
            pull_requests = conn.execute("SELECT count(*) FROM pull_request_search").fetchone()

    # The issue job adds an `issue_related` job, and no pull request row is made.
    assert jobs == [("issue", 8, "d-1"), ("issue_related", 8, None)]
    assert title == ("The parser fails on tabs",)
    assert labels == (1,)
    assert pull_requests == (0,)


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
                Delivery(headers=headers, body=body), "pull_request", 5
            )

    with pytest.raises(psycopg.errors.UndefinedTable):
        asyncio.run(save())

    with psycopg.connect(database_url) as conn:
        assert conn.execute("SELECT count(*) FROM webhook_events").fetchone() == (0,)


@needs_postgres
def test_no_related_job_is_added_when_related_jobs_are_off(database_url: str) -> None:
    settings = settings_for(database_url).model_copy(update={"job_related": False})
    app = create_app(
        settings=settings, embedder=HashEmbedder(1024), related_reranker=FakeReranker()
    )
    body = json.dumps(pr_payload(pr_id=5, number=3, title="Fix the login bug")).encode()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "d-1",
        "X-GitHub-Hook-Installation-Target-ID": "10",
        "X-Hub-Signature-256": sign(SECRET.encode(), body),
    }

    with TestClient(app) as client, psycopg.connect(database_url, autocommit=True) as conn:
        assert client.post("/webhooks/github", content=body, headers=headers).status_code == 202
        wait_until(lambda: conn.execute("SELECT status FROM jobs").fetchall() == [("done",)])
        indexed = conn.execute("SELECT count(*) FROM pull_request_search").fetchone()

    assert indexed == (1,)


@needs_postgres
def test_a_later_pull_request_shows_in_the_stored_list_of_the_issue(database_url: str) -> None:
    app = create_app(
        settings=settings_for(database_url),
        embedder=HashEmbedder(1024),
        related_reranker=FakeReranker(),
    )
    deliveries = [
        ("issues", "d-1", issue_payload(issue_id=8, number=4, title="The parser fails on tabs")),
        ("pull_request", "d-2", pr_payload(pr_id=5, number=6, title="Fix the parser for tabs")),
    ]

    with TestClient(app) as client, psycopg.connect(database_url, autocommit=True) as conn:

        def all_done() -> bool:
            rows = conn.execute("SELECT status FROM jobs").fetchall()
            return bool(rows) and all(row == ("done",) for row in rows)

        for event, delivery_id, payload in deliveries:
            body = json.dumps(payload).encode()
            headers = {
                "Content-Type": "application/json",
                "X-GitHub-Event": event,
                "X-GitHub-Delivery": delivery_id,
                "X-GitHub-Hook-Installation-Target-ID": "10",
                "X-Hub-Signature-256": sign(SECRET.encode(), body),
            }
            response = client.post("/webhooks/github", content=body, headers=headers)
            assert response.status_code == 202
            wait_until(all_done)

        # The refresh job is added before the job that adds it is done.
        wait_until(all_done)
        response = client.get("/find-related/gitsudo-io/indexer/4")

    assert response.json()["cached"] is True
    assert [(hit["kind"], hit["number"]) for hit in response.json()["results"]] == [
        ("pull_request", 6)
    ]


@needs_postgres
def test_a_closing_keyword_puts_the_pull_request_first_for_the_issue(database_url: str) -> None:
    app = create_app(
        settings=settings_for(database_url),
        embedder=HashEmbedder(1024),
        related_reranker=FakeReranker(),
    )
    pull_request = pr_payload(pr_id=5, number=6, title="Unrelated words")
    pull_request["pull_request"]["body"] = "Closes #4"
    pull_request["repository"]["default_branch"] = pull_request["pull_request"]["base"]["ref"]
    deliveries = [
        ("issues", "d-1", issue_payload(issue_id=8, number=4, title="The parser fails on tabs")),
        ("pull_request", "d-2", pull_request),
    ]

    with TestClient(app) as client, psycopg.connect(database_url, autocommit=True) as conn:

        def all_done() -> bool:
            rows = conn.execute("SELECT status FROM jobs").fetchall()
            return bool(rows) and all(row == ("done",) for row in rows)

        for event, delivery_id, payload in deliveries:
            body = json.dumps(payload).encode()
            headers = {
                "Content-Type": "application/json",
                "X-GitHub-Event": event,
                "X-GitHub-Delivery": delivery_id,
                "X-GitHub-Hook-Installation-Target-ID": "10",
                "X-Hub-Signature-256": sign(SECRET.encode(), body),
            }
            response = client.post("/webhooks/github", content=body, headers=headers)
            assert response.status_code == 202
            wait_until(all_done)
        response = client.get("/find-related/gitsudo-io/indexer/4")

    [first, *_] = response.json()["results"]
    assert (first["number"], first["link"]) == (6, "closed_by")
