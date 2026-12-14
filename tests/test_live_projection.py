"""Tests of the live projector through the webhook endpoint (needs the compose Postgres)."""

import json
import logging
from collections.abc import Generator
from typing import Any

import psycopg
import pytest
from fakes import InMemoryDeliveryStore
from fastapi.testclient import TestClient
from payloads import pr_payload
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres
from pydantic import SecretStr

from indexer.app import create_app
from indexer.config import Settings
from indexer.domain.pull_request_snapshot import PullRequestSnapshot
from indexer.services.delivery_projector import DeliveryProjector
from indexer.webhooks import sign

SECRET = "It's a Secret to Everybody"
rebuild = load_script("rebuild-tables.py")


@pytest.fixture
def database_url() -> Generator[str]:
    with fresh_database() as url:
        apply_migrations(url)
        yield url


@pytest.fixture
def client(database_url: str) -> Generator[TestClient]:
    settings = Settings(
        github_webhook_secret=SecretStr(SECRET), database_url=SecretStr(database_url)
    )
    with TestClient(create_app(settings=settings)) as test_client:
        yield test_client


def post(
    client: TestClient, payload: object, event: str = "pull_request", delivery_id: str = "d-1"
) -> Any:
    body = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery_id,
        "X-GitHub-Hook-Installation-Target-ID": "10",
        "X-Hub-Signature-256": sign(SECRET.encode(), body),
    }
    return client.post("/webhooks/github", content=body, headers=headers)


def pull_requests(url: str) -> list[tuple]:
    with psycopg.connect(url) as conn:
        return conn.execute(
            "SELECT id, number, title, state FROM pull_requests ORDER BY id"
        ).fetchall()


@needs_postgres
def test_a_pull_request_event_updates_the_table_at_once(
    client: TestClient, database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        response = post(client, pr_payload(pr_id=5, number=3, title="Hello"))

    assert response.status_code == 202
    assert pull_requests(database_url) == [(5, 3, "Hello", "open")]
    assert "Delivery d-1: projection applied" in caplog.text


@needs_postgres
def test_a_newer_event_updates_the_row_and_an_older_event_does_not(
    client: TestClient, database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    post(client, pr_payload(title="v1", updated_at="2026-12-14T10:00:00Z"), delivery_id="d-1")
    post(
        client, pr_payload(title="v3", state="closed", updated_at="2026-12-14T12:00:00Z"),
        delivery_id="d-3",
    )  # fmt: skip

    with caplog.at_level(logging.INFO):
        response = post(
            client, pr_payload(title="v2", updated_at="2026-12-14T11:00:00Z"), delivery_id="d-2"
        )

    assert response.status_code == 202
    assert pull_requests(database_url) == [(1, 1, "v3", "closed")]
    assert "Delivery d-2: projection stale" in caplog.text


@needs_postgres
def test_events_that_no_projection_uses_leave_the_tables_alone(
    client: TestClient, database_url: str
) -> None:
    assert post(client, {"ref": "refs/heads/main", "commits": []}, event="push").status_code == 202
    assert post(client, {"zen": "x"}, event="ping", delivery_id="d-2").status_code == 202

    assert pull_requests(database_url) == []


@needs_postgres
def test_a_pull_request_event_that_cannot_be_read_is_saved_but_not_projected(
    client: TestClient, database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        response = post(client, {"action": "opened"})

    assert response.status_code == 202
    assert pull_requests(database_url) == []
    assert "Delivery d-1: projection invalid" in caplog.text
    with psycopg.connect(database_url) as conn:
        assert conn.execute("SELECT count(*) FROM webhook_events").fetchone() == (1,)


@needs_postgres
def test_the_live_table_is_the_same_as_the_rebuilt_table(
    client: TestClient, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    payloads = [
        pr_payload(pr_id=1, number=1, title="a1", updated_at="2026-12-14T10:00:00Z"),
        pr_payload(pr_id=2, number=2, title="b1", updated_at="2026-12-14T10:30:00Z"),
        pr_payload(
            pr_id=1, number=1, title="a2", state="closed", updated_at="2026-12-14T11:00:00Z"
        ),
        pr_payload(
            pr_id=2, number=2, title="b2", updated_at="2026-12-14T11:30:00Z", repo_name="new"
        ),
    ]
    # They arrive in a bad order: the newest first.
    for index in (3, 2, 1, 0):
        assert post(client, payloads[index], delivery_id=f"d-{index}").status_code == 202
    with psycopg.connect(database_url) as conn:
        live = conn.execute(
            "SELECT p.id, p.number, p.title, p.state, p.updated_at, r.name FROM pull_requests p"
            " JOIN repositories r ON r.id = p.repository_id ORDER BY p.id"
        ).fetchall()

    monkeypatch.setenv("INDEXER_DATABASE_URL", database_url)
    assert rebuild.main(["--table", "pull_requests"]) == 0

    with psycopg.connect(database_url) as conn:
        rebuilt = conn.execute(
            "SELECT p.id, p.number, p.title, p.state, p.updated_at, r.name FROM pull_requests p"
            " JOIN repositories r ON r.id = p.repository_id ORDER BY p.id"
        ).fetchall()
    assert live == rebuilt
    assert [row[2] for row in live] == ["a2", "b2"]


def test_the_live_labels_are_the_same_as_the_rebuilt_labels(
    client: TestClient, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    payloads = [
        pr_payload(pr_id=1, number=1, labels=["bug", "docs"], updated_at="2026-12-14T10:00:00Z"),
        pr_payload(pr_id=2, number=2, labels=["bug"], updated_at="2026-12-14T10:30:00Z"),
        pr_payload(pr_id=1, number=1, labels=["docs"], updated_at="2026-12-14T11:00:00Z"),
    ]
    for index in (2, 1, 0):  # the newest first
        assert post(client, payloads[index], delivery_id=f"d-{index}").status_code == 202
    query = (
        "SELECT pl.pull_request_id, l.id, l.name, l.updated_at FROM pull_request_labels pl"
        " JOIN labels l ON l.id = pl.label_id ORDER BY 1, 2"
    )
    with psycopg.connect(database_url) as conn:
        live = conn.execute(query).fetchall()
        live_labels = conn.execute("SELECT id, name, updated_at FROM labels ORDER BY id").fetchall()

    monkeypatch.setenv("INDEXER_DATABASE_URL", database_url)
    assert rebuild.main(["--table", "pull_requests"]) == 0

    with psycopg.connect(database_url) as conn:
        assert conn.execute(query).fetchall() == live
        assert conn.execute("SELECT id, name, updated_at FROM labels ORDER BY id").fetchall() == [
            *live_labels
        ]
    assert [row[2] for row in live] == ["docs", "bug"]


def test_a_failing_projection_does_not_fail_the_webhook(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        async def apply(self, snapshot: PullRequestSnapshot) -> bool:
            raise ConnectionError("Postgres is down")

    store = InMemoryDeliveryStore()
    settings = Settings(github_webhook_secret=SecretStr(SECRET))
    app = create_app(settings=settings, delivery_store=store, projector=DeliveryProjector(Broken()))

    with TestClient(app) as client, caplog.at_level(logging.ERROR):
        response = post(client, pr_payload())

    assert response.status_code == 202
    assert len(store.deliveries) == 1  # the event is saved
    assert "Delivery d-1: the projection failed" in caplog.text
    assert "scripts/rebuild-tables.py" in caplog.text


def test_there_is_no_projection_without_a_projector_or_a_database() -> None:
    store = InMemoryDeliveryStore()
    settings = Settings(github_webhook_secret=SecretStr(SECRET))

    with TestClient(create_app(settings=settings, delivery_store=store)) as client:
        assert post(client, pr_payload()).status_code == 202
