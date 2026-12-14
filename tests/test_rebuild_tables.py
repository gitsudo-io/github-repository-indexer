"""Tests of scripts/rebuild-tables.py, each with a fresh database (needs the compose Postgres)."""

import copy
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres
from psycopg.types.json import Jsonb

rebuild = load_script("rebuild-tables.py")
PAYLOAD = json.loads((Path(__file__).parent / "fixtures" / "pull_request_opened.json").read_text())

pytestmark = needs_postgres


@pytest.fixture
def conn(monkeypatch: pytest.MonkeyPatch) -> Generator[psycopg.Connection]:
    with fresh_database() as url:
        apply_migrations(url)
        monkeypatch.setenv("INDEXER_DATABASE_URL", url)
        with psycopg.connect(url, autocommit=True) as connection:
            yield connection


def pr_payload(
    *, pr_id: int = 1, number: int = 1, title: str = "Title", state: str = "open",
    updated_at: str = "2026-12-14T10:00:00Z", repo_id: int = 10, repo_name: str = "indexer",
) -> dict[str, Any]:  # fmt: skip
    payload = copy.deepcopy(PAYLOAD)
    payload["pull_request"].update(
        id=pr_id, number=number, title=title, state=state, updated_at=updated_at,
        created_at="2026-12-14T09:00:00Z",
    )  # fmt: skip
    payload["repository"].update(id=repo_id, name=repo_name)
    return payload


def add_event(
    conn: psycopg.Connection,
    delivery_id: str,
    payload: object,
    *,
    event: str = "pull_request",
    received_at: str = "2026-12-14T12:00:00Z",
) -> None:
    conn.execute(
        "INSERT INTO webhook_events"
        " (delivery_id, target_id, event, action, headers, body, payload, received_at)"
        " VALUES (%s, '10', %s, NULL, %s, %s, %s, %s)",
        (delivery_id, event, Jsonb({}), b"{}", Jsonb(payload), received_at),
    )


def pull_requests(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT id, repository_id, number, title, state, updated_at FROM pull_requests ORDER BY id"
    ).fetchall()


def run(*args: str) -> int:
    return rebuild.main(list(args))


def test_the_table_option_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run()

    assert exit_info.value.code == 2
    assert "--table" in capsys.readouterr().err


def test_an_unknown_table_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run("--table", "repositories")

    assert exit_info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_a_missing_database_url_is_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("INDEXER_DATABASE_URL", raising=False)

    assert run("--table", "pull_requests") == 2

    assert "INDEXER_DATABASE_URL is not set" in capsys.readouterr().err


def test_it_makes_the_pull_requests_from_the_events(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, number=1, title="First"))
    add_event(conn, "d2", pr_payload(pr_id=2, number=2, title="Second", state="closed"))

    assert run("--table", "pull_requests") == 0

    rows = pull_requests(conn)
    assert [(row[0], row[1], row[2], row[3], row[4]) for row in rows] == [
        (1, 10, 1, "First", "open"),
        (2, 10, 2, "Second", "closed"),
    ]
    assert "applied 2, older 0, invalid 0" in capsys.readouterr().out


def test_it_also_writes_the_owner_and_the_repository(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload())

    run("--table", "pull_requests")

    assert conn.execute("SELECT id, name, type FROM repository_owners").fetchall() == [
        (121780924, "gitsudo-io", "Organization")
    ]
    assert conn.execute("SELECT id, owner_id, name, visibility FROM repositories").fetchall() == [
        (10, 121780924, "indexer", "public")
    ]


def test_it_deletes_the_rows_that_the_events_do_not_explain(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1))
    run("--table", "pull_requests")
    conn.execute(
        "INSERT INTO pull_requests VALUES (99, 10, 99, 'Stale', NULL, 'open', now(), now())"
    )
    capsys.readouterr()

    assert run("--table", "pull_requests") == 0

    assert [row[0] for row in pull_requests(conn)] == [1]
    assert "deleted 2" in capsys.readouterr().out


def test_it_gives_the_same_table_when_it_runs_again(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, title="Old", updated_at="2026-12-14T10:00:00Z"))
    add_event(conn, "d2", pr_payload(pr_id=1, title="New", updated_at="2026-12-14T11:00:00Z"))
    run("--table", "pull_requests")
    first = pull_requests(conn)

    run("--table", "pull_requests")

    assert pull_requests(conn) == first
    assert first[0][3] == "New"


def test_the_newest_updated_at_wins_whatever_the_order_of_arrival(
    conn: psycopg.Connection,
) -> None:
    # The `closed` event is newer, but it arrived first.
    add_event(
        conn, "d1", pr_payload(state="closed", updated_at="2026-12-14T11:00:00Z"),
        received_at="2026-12-14T12:00:00Z",
    )  # fmt: skip
    add_event(
        conn, "d2", pr_payload(state="open", title="Older", updated_at="2026-12-14T10:00:00Z"),
        received_at="2026-12-14T12:05:00Z",
    )  # fmt: skip

    run("--table", "pull_requests")

    [row] = pull_requests(conn)
    assert (row[3], row[4]) == ("Title", "closed")


def test_with_the_same_updated_at_the_event_that_arrived_last_wins(
    conn: psycopg.Connection,
) -> None:
    same = "2026-12-14T10:00:00Z"
    add_event(
        conn, "d1", pr_payload(title="First", updated_at=same), received_at="2026-12-14T12:00:00Z"
    )
    add_event(
        conn, "d2", pr_payload(title="Second", updated_at=same), received_at="2026-12-14T12:00:01Z"
    )

    run("--table", "pull_requests")

    assert pull_requests(conn)[0][3] == "Second"


def test_events_of_other_kinds_are_ignored(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload())
    add_event(conn, "d2", {"ref": "refs/heads/main", "commits": []}, event="push")

    assert run("--table", "pull_requests") == 0

    assert len(pull_requests(conn)) == 1


def test_an_event_that_is_not_valid_is_skipped_with_a_warning(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "good", pr_payload(pr_id=1))
    add_event(conn, "bad", {"action": "opened"})
    add_event(conn, "none", None)

    assert run("--table", "pull_requests") == 0

    out = capsys.readouterr().out
    assert "skipped bad: pull_request is missing" in out
    assert "skipped none" in out
    assert "applied 1, older 0, invalid 2" in out
    assert [row[0] for row in pull_requests(conn)] == [1]


def test_a_failure_rolls_back_and_the_table_keeps_its_rows(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, number=1))
    run("--table", "pull_requests")
    # Two pull requests with the same number in one repository break the unique constraint.
    add_event(conn, "d2", pr_payload(pr_id=2, number=1), received_at="2026-12-14T12:01:00Z")
    capsys.readouterr()

    assert run("--table", "pull_requests") == 1

    assert "was not rebuilt (it keeps its rows)" in capsys.readouterr().err
    assert [row[0] for row in pull_requests(conn)] == [1]
