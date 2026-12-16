"""Tests of `DeliveryStorePostgresAdapter`, the default store, and the optional files.

They need the compose Postgres (`podman compose up -d`) and are skipped without it.
"""

import json
from collections.abc import Generator
from pathlib import Path

import psycopg
import pytest
from fakes import InMemoryDeliveryStore, RecordingRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient
from postgres_support import apply_migrations, fresh_database, needs_postgres
from pydantic import SecretStr

from indexer.adapters.outbound.delivery_store_postgres_adapter import DeliveryStorePostgresAdapter
from indexer.adapters.outbound.delivery_store_with_copies_adapter import (
    DeliveryStoreWithCopiesAdapter,
)
from indexer.app import MissingDatabaseUrlError, create_app
from indexer.config import Settings
from indexer.webhooks import sign

SECRET = "It's a Secret to Everybody"
ISSUE = {"action": "opened", "issue": {"number": 7}, "repository": {"full_name": "o/r"}}


@pytest.fixture
def database_url() -> Generator[str]:
    with fresh_database() as url:
        apply_migrations(url)
        yield url


def make_app(url: str | None, tmp_path: Path, files: bool = False) -> FastAPI:
    settings = Settings(
        github_webhook_secret=SecretStr(SECRET),
        database_url=SecretStr(url) if url else None,
        save_delivery_files=files,
        tmp_dir=tmp_path,
    )
    return create_app(settings=settings)


def make_client(url: str | None, tmp_path: Path, files: bool = False) -> TestClient:
    return TestClient(make_app(url, tmp_path, files))


def post(client: TestClient, body: bytes, delivery: str = "abc-123", event: str = "issues"):
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-GitHub-Hook-Installation-Target-ID": "9876",
        "X-Hub-Signature-256": sign(SECRET.encode(), body),
    }
    return client.post("/webhooks/github", content=body, headers=headers)


def rows(url: str) -> list[tuple]:
    with psycopg.connect(url) as conn:
        return conn.execute(
            "SELECT delivery_id, target_id, event, action, payload, body, status"
            " FROM webhook_events ORDER BY received_at, delivery_id"
        ).fetchall()


def test_the_service_does_not_start_without_a_database_url(tmp_path: Path) -> None:
    with (
        pytest.raises(MissingDatabaseUrlError, match="INDEXER_DATABASE_URL"),
        make_client(None, tmp_path),
    ):
        pass


def test_an_injected_store_needs_no_database_url(tmp_path: Path) -> None:
    store = InMemoryDeliveryStore()
    settings = Settings(github_webhook_secret=SecretStr(SECRET))

    with TestClient(
        create_app(settings=settings, delivery_store=store, job_runner=RecordingRunner())
    ) as client:
        assert post(client, json.dumps(ISSUE).encode()).status_code == 202

    assert len(store.deliveries) == 1


@needs_postgres
def test_postgres_is_the_default_store(database_url: str, tmp_path: Path) -> None:
    app = make_app(database_url, tmp_path)

    with TestClient(app):
        assert isinstance(app.state.delivery_store, DeliveryStorePostgresAdapter)


@needs_postgres
def test_files_are_saved_next_to_postgres_when_the_setting_is_on(
    database_url: str, tmp_path: Path
) -> None:
    app = make_app(database_url, tmp_path, files=True)
    body = json.dumps(ISSUE).encode()

    with TestClient(app) as client:
        assert isinstance(app.state.delivery_store, DeliveryStoreWithCopiesAdapter)
        assert post(client, body).status_code == 202

    assert [row[0] for row in rows(database_url)] == ["abc-123"]
    folder = tmp_path / "9876" / "deliveries" / "issues" / "opened"
    assert sorted(path.suffix for path in folder.iterdir()) == ["", ".json"]


@needs_postgres
def test_a_delivery_adds_a_row(database_url: str, tmp_path: Path) -> None:
    body = json.dumps(ISSUE).encode()
    with make_client(database_url, tmp_path) as client:
        assert post(client, body).status_code == 202

    [(delivery_id, target_id, event, action, payload, stored, status)] = rows(database_url)
    assert (delivery_id, target_id, event, action) == ("abc-123", "9876", "issues", "opened")
    assert payload == ISSUE
    assert bytes(stored) == body
    assert status == "received"
    assert not list(tmp_path.iterdir())  # nothing went to the file adapter


@needs_postgres
def test_a_redelivery_does_not_add_a_row_and_keeps_the_first(
    database_url: str, tmp_path: Path
) -> None:
    first = json.dumps(ISSUE).encode()
    with make_client(database_url, tmp_path) as client:
        assert post(client, first).status_code == 202
        assert post(client, json.dumps({**ISSUE, "action": "closed"}).encode()).status_code == 202
        assert post(client, first, delivery="other").status_code == 202

    assert [(row[0], row[3]) for row in rows(database_url)] == [
        ("abc-123", "opened"),
        ("other", "opened"),
    ]


@needs_postgres
def test_headers_are_stored_with_lower_case_names(database_url: str, tmp_path: Path) -> None:
    with make_client(database_url, tmp_path) as client:
        post(client, json.dumps(ISSUE).encode())

    with psycopg.connect(database_url) as conn:
        row = conn.execute("SELECT headers FROM webhook_events").fetchone()
    assert row is not None
    assert row[0]["x-github-event"] == "issues"
    assert row[0]["x-github-hook-installation-target-id"] == "9876"


@needs_postgres
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"payload=%7B%7D", id="not-json"),
        pytest.param(b'{"action": "opened", "x": "a\\u0000b"}', id="nul-character"),
    ],
)
def test_a_body_that_jsonb_cannot_hold_is_kept_only_as_bytes(
    database_url: str, tmp_path: Path, body: bytes
) -> None:
    store = make_client(database_url, tmp_path)
    with store as client:
        # The listener refuses a body that is not a JSON object, after it saves it.
        post(client, body)

    [row] = rows(database_url)
    assert row[4] is None
    assert bytes(row[5]) == body
