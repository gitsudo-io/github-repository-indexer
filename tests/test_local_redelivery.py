"""Tests of scripts/local-redelivery.py.

The tests write the files with the real `DeliveryStoreFileSystemAdapter`, so they also check
that the script reads what the file store saves. Most tests need the compose Postgres.
"""

import asyncio
import json
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres

from indexer.adapters.outbound.delivery_store_filesystem_adapter import (
    DeliveryStoreFileSystemAdapter,
)
from indexer.domain.delivery import Delivery

redeliver = load_script("local-redelivery.py")
rebuild = load_script("rebuild-tables.py")
PAYLOAD = json.loads((Path(__file__).parent / "fixtures" / "pull_request_opened.json").read_text())
MS = 1_797_250_000_000


def save(
    root: Path,
    ms: int,
    *,
    delivery_id: str = "d-1",
    event: str = "ping",
    body: bytes = b'{"zen": "Keep it logically awesome."}',
    target_id: str = "42",
    extra: dict[str, str] | None = None,
) -> None:
    """Save a delivery with the file store, at the time `ms`."""
    headers = {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery_id,
        "X-GitHub-Hook-Installation-Target-ID": target_id,
        **(extra or {}),
    }
    store = DeliveryStoreFileSystemAdapter(root, clock=lambda: ms)
    asyncio.run(store.save(Delivery(headers=headers, body=body)))


@pytest.fixture
def conn(monkeypatch: pytest.MonkeyPatch) -> Generator[psycopg.Connection]:
    with fresh_database() as url:
        apply_migrations(url)
        monkeypatch.setenv("INDEXER_DATABASE_URL", url)
        with psycopg.connect(url, autocommit=True) as connection:
            yield connection


def run(tmp_path: Path, *args: str) -> int:
    return redeliver.main(["--tmp-dir", str(tmp_path), *args])


def events(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT delivery_id, target_id, event, action, received_at, status FROM webhook_events"
        " ORDER BY received_at, delivery_id"
    ).fetchall()


@needs_postgres
def test_it_inserts_a_json_delivery_with_the_time_of_its_file_name(
    conn: psycopg.Connection, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = json.dumps({"action": "opened", "number": 7}).encode()
    save(tmp_path, MS, event="pull_request", body=body, extra={"X-Note": "a: b"})

    assert run(tmp_path) == 0

    row = conn.execute(
        "SELECT delivery_id, target_id, event, action, headers, payload, received_at, status"
        " FROM webhook_events"
    ).fetchone()
    assert row is not None
    assert row[:4] == ("d-1", "42", "pull_request", "opened")
    assert row[4]["x-github-delivery"] == "d-1"
    assert row[4]["x-note"] == "a: b"  # only the first ": " ends the name
    assert row[5] == {"action": "opened", "number": 7}
    assert row[6] == datetime.fromtimestamp(MS / 1000, tz=UTC)
    assert row[7] == "received"
    assert "inserted 1, already there 0, skipped 0" in capsys.readouterr().out


@needs_postgres
def test_the_body_of_a_json_delivery_is_the_json_text_that_was_saved(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    save(tmp_path, MS, body=b'{"a":1,"b":[2,3]}')

    run(tmp_path)

    row = conn.execute("SELECT body, payload FROM webhook_events").fetchone()
    assert row is not None
    assert json.loads(bytes(row[0])) == {"a": 1, "b": [2, 3]}
    assert row[1] == {"a": 1, "b": [2, 3]}


@needs_postgres
def test_a_body_that_is_not_json_is_kept_as_bytes_with_no_payload(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    save(tmp_path, MS, body=b"payload=%7B%7D")

    run(tmp_path)

    row = conn.execute("SELECT body, payload FROM webhook_events").fetchone()
    assert row is not None
    assert bytes(row[0]) == b"payload=%7B%7D"
    assert row[1] is None


@needs_postgres
def test_it_reads_the_files_of_every_folder_and_every_repository(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    save(tmp_path, MS + 1, delivery_id="pr", event="pull_request", body=b'{"action": "opened"}')
    save(tmp_path, MS + 2, delivery_id="push", event="push", body=b"{}")
    save(tmp_path, MS + 3, delivery_id="ping", event="ping", body=b"{}")
    save(tmp_path, MS + 4, delivery_id="other-repo", target_id="43", body=b"{}")

    run(tmp_path)

    assert [row[0] for row in events(conn)] == ["pr", "push", "ping", "other-repo"]


@needs_postgres
def test_the_oldest_file_of_a_delivery_wins_whatever_the_folder(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    # The older file is in `push/`, the newer one in `other/`: the folders sort the other way.
    save(tmp_path, MS, delivery_id="same", event="push", body=b'{"n": 1}')
    save(tmp_path, MS + 5000, delivery_id="same", event="ping", body=b'{"n": 2}')

    run(tmp_path)

    [row] = events(conn)
    assert (row[2], row[4]) == ("push", datetime.fromtimestamp(MS / 1000, tz=UTC))


@needs_postgres
def test_a_second_run_inserts_nothing(
    conn: psycopg.Connection, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    save(tmp_path, MS, delivery_id="a")
    save(tmp_path, MS + 1, delivery_id="b")
    run(tmp_path)
    capsys.readouterr()

    assert run(tmp_path) == 0

    assert len(events(conn)) == 2
    assert "inserted 0, already there 2, skipped 0" in capsys.readouterr().out


@needs_postgres
def test_a_redelivery_gives_one_row(
    conn: psycopg.Connection, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    save(tmp_path, MS, delivery_id="same")
    save(tmp_path, MS + 60_000, delivery_id="same")

    run(tmp_path)

    assert len(events(conn)) == 1
    assert "read 2 files: inserted 1, already there 1" in capsys.readouterr().out


@needs_postgres
def test_repo_id_limits_the_run_to_one_repository(conn: psycopg.Connection, tmp_path: Path) -> None:
    save(tmp_path, MS, delivery_id="a", target_id="42")
    save(tmp_path, MS + 1, delivery_id="b", target_id="43")

    run(tmp_path, "--repo-id", "43")

    assert [row[0] for row in events(conn)] == ["b"]


@needs_postgres
def test_a_file_that_cannot_be_read_is_skipped_with_a_warning(
    conn: psycopg.Connection, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    save(tmp_path, MS, delivery_id="good")
    bad = tmp_path / "42" / "deliveries" / "other" / str(MS + 1)
    bad.write_text("x-github-event: ping\n")  # no delivery ID
    broken = tmp_path / "42" / "deliveries" / "other" / str(MS + 2)
    broken.write_text("this is not a header\n")

    assert run(tmp_path) == 0

    out = capsys.readouterr().out
    assert str(bad) in out
    assert str(broken) in out
    assert "inserted 1, already there 0, skipped 2" in out
    assert [row[0] for row in events(conn)] == ["good"]


@needs_postgres
def test_the_events_that_it_inserts_can_rebuild_the_pull_requests(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    save(tmp_path, MS, event="pull_request", body=json.dumps(PAYLOAD).encode())
    run(tmp_path)

    for table in ("owners", "repositories", "labels", "pull_requests"):
        assert rebuild.main(["--table", table]) == 0

    assert conn.execute("SELECT number, state FROM pull_requests").fetchall() == [(9, "open")]


def test_dry_run_reads_the_files_and_inserts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("INDEXER_DATABASE_URL", raising=False)  # a dry run needs no database
    save(tmp_path, MS, delivery_id="a")
    save(tmp_path, MS + 1, delivery_id="b")

    assert run(tmp_path, "--dry-run") == 0

    assert "dry run: read 2 files, 2 deliveries, skipped 0" in capsys.readouterr().out


def test_a_missing_database_url_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("INDEXER_DATABASE_URL", raising=False)

    assert run(tmp_path) == 2

    assert "INDEXER_DATABASE_URL is not set" in capsys.readouterr().err


def test_a_folder_that_does_not_exist_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("INDEXER_DATABASE_URL", "postgresql://x@127.0.0.1:1/x")

    assert run(tmp_path / "nothing") == 2

    assert "is not a folder" in capsys.readouterr().err


def test_an_empty_folder_gives_a_report_of_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("INDEXER_DATABASE_URL", raising=False)

    assert run(tmp_path, "--dry-run") == 0

    assert "read 0 files, 0 deliveries" in capsys.readouterr().out
