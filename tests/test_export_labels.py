"""The query of `scripts/export-labels.py`, on a database with the migrations applied."""

from collections.abc import Generator

import psycopg
import pytest
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres

script = load_script("export-labels.py")

pytestmark = needs_postgres


@pytest.fixture
def conn() -> Generator[psycopg.Connection]:
    with fresh_database() as url:
        apply_migrations(url)
        with psycopg.connect(url) as connection:
            yield connection


def test_every_item_has_its_url_and_its_labels(conn: psycopg.Connection) -> None:
    conn.execute(
        "INSERT INTO repository_owners (id, name, type, updated_at) VALUES (1, 'o', 'User', now())"
    )
    conn.execute(
        "INSERT INTO repositories (id, owner_id, name, visibility, updated_at)"
        " VALUES (10, 1, 'r', 'public', now())"
    )
    conn.execute(
        "INSERT INTO pull_requests (id, repository_id, number, title, state, created_at,"
        " updated_at, html_url) VALUES"
        " (100, 10, 1, 'Labelled', 'open', now(), now(), 'https://github.com/o/r/pull/1'),"
        " (101, 10, 2, 'Unlabelled', 'open', now(), now(), 'https://github.com/o/r/pull/2')"
    )
    conn.execute(
        "INSERT INTO issues (id, repository_id, number, title, state, created_at, updated_at,"
        " html_url) VALUES (200, 10, 3, 'An issue', 'open', now(), now(),"
        " 'https://github.com/o/r/issues/3')"
    )
    conn.execute(
        "INSERT INTO labels (id, repository_id, name, color, updated_at) VALUES"
        " (5, 10, 'bug', 'd73a4a', now()), (6, 10, 'area:cli', '0075ca', now())"
    )
    conn.execute("INSERT INTO pull_request_labels VALUES (100, 6), (100, 5)")

    rows = conn.execute(script.QUERY).fetchall()

    assert [(row[3], row[4], row[8]) for row in rows] == [
        (3, "https://github.com/o/r/issues/3", []),
        (1, "https://github.com/o/r/pull/1", ["area:cli", "bug"]),
        (2, "https://github.com/o/r/pull/2", []),
    ]


def test_the_split_depends_on_the_repository_id_and_not_on_the_name() -> None:
    keys = [(10, "issue", number) for number in range(1000)]

    first = [script.is_eval(*key, 20) for key in keys]

    assert first == [script.is_eval(*key, 20) for key in keys]
    assert 150 < sum(first) < 250  # about 20%
    assert first != [script.is_eval(11, "issue", number, 20) for _, _, number in keys]
    assert not any(script.is_eval(*key, 0) for key in keys)
    assert all(script.is_eval(*key, 100) for key in keys)
