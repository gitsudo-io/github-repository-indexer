"""Tests of the GitHub data model that the migrations make (needs the compose Postgres)."""

from collections.abc import Generator

import psycopg
import pytest
from postgres_support import apply_migrations, fresh_database, needs_postgres

pytestmark = needs_postgres


@pytest.fixture
def conn() -> Generator[psycopg.Connection]:
    with fresh_database() as url:
        apply_migrations(url)
        with psycopg.connect(url, autocommit=True) as connection:
            yield connection


def columns(conn: psycopg.Connection, table: str) -> dict[str, tuple[str, str]]:
    rows = conn.execute(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
        " WHERE table_schema = current_schema() AND table_name = %s",
        (table,),
    ).fetchall()
    return {name: (data_type, nullable) for name, data_type, nullable in rows}


def add_repository(conn: psycopg.Connection) -> None:
    conn.execute("INSERT INTO repository_owners VALUES (1, 'gitsudo-io', 'Organization', now())")
    conn.execute("INSERT INTO repositories VALUES (10, 1, 'indexer', NULL, 'public', now())")


def test_repository_owners_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "repository_owners") == {
        "id": ("bigint", "NO"),
        "name": ("text", "NO"),
        "type": ("text", "NO"),
        "updated_at": ("timestamp with time zone", "NO"),
    }


def test_repositories_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "repositories") == {
        "id": ("bigint", "NO"),
        "owner_id": ("bigint", "NO"),
        "name": ("text", "NO"),
        "description": ("text", "YES"),
        "visibility": ("text", "NO"),
        "updated_at": ("timestamp with time zone", "NO"),
    }


def test_labels_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "labels") == {
        "id": ("bigint", "NO"),
        "repository_id": ("bigint", "NO"),
        "name": ("text", "NO"),
        "color": ("text", "NO"),
        "description": ("text", "YES"),
        "updated_at": ("timestamp with time zone", "NO"),
    }


def test_a_label_needs_a_repository(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO labels VALUES (1, 99, 'bug', 'd73a4a', NULL, now())")


def test_a_label_may_have_no_description(conn: psycopg.Connection) -> None:
    add_repository(conn)
    conn.execute("INSERT INTO labels VALUES (1, 10, 'bug', 'd73a4a', NULL, now())")
    assert conn.execute("SELECT count(*) FROM labels").fetchone() == (1,)


def test_two_labels_of_a_repository_can_have_the_same_name(conn: psycopg.Connection) -> None:
    # A label that is deleted and made again with the same name has a new ID. The old row stays.
    add_repository(conn)
    conn.execute("INSERT INTO labels VALUES (1, 10, 'bug', 'd73a4a', NULL, now())")
    conn.execute("INSERT INTO labels VALUES (2, 10, 'bug', 'd73a4a', NULL, now())")
    assert conn.execute("SELECT count(*) FROM labels").fetchone() == (2,)


def test_pull_requests_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "pull_requests") == {
        "id": ("bigint", "NO"),
        "repository_id": ("bigint", "NO"),
        "number": ("integer", "NO"),
        "title": ("text", "NO"),
        "body": ("text", "YES"),
        "state": ("text", "NO"),
        "created_at": ("timestamp with time zone", "NO"),
        "updated_at": ("timestamp with time zone", "NO"),
        "draft": ("boolean", "NO"),
        "author_login": ("text", "YES"),
        "merged_at": ("timestamp with time zone", "YES"),
        "closed_at": ("timestamp with time zone", "YES"),
        "base_ref": ("text", "YES"),
        "head_ref": ("text", "YES"),
        "html_url": ("text", "YES"),
        "tsv": ("tsvector", "YES"),
    }


def add_pull_request_and_label(conn: psycopg.Connection) -> None:
    add_repository(conn)
    conn.execute(
        "INSERT INTO pull_requests VALUES (100, 10, 1, 'Title', NULL, 'open', now(), now())"
    )
    conn.execute("INSERT INTO labels VALUES (5, 10, 'bug', 'd73a4a', NULL, now())")


def test_pull_request_labels_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "pull_request_labels") == {
        "pull_request_id": ("bigint", "NO"),
        "label_id": ("bigint", "NO"),
    }


def test_a_pull_request_has_many_labels_and_a_label_many_pull_requests(
    conn: psycopg.Connection,
) -> None:
    add_pull_request_and_label(conn)
    conn.execute(
        "INSERT INTO pull_requests VALUES (101, 10, 2, 'Other', NULL, 'open', now(), now())"
    )
    conn.execute("INSERT INTO labels VALUES (6, 10, 'docs', '0075ca', NULL, now())")
    for pull_request_id, label_id in ((100, 5), (100, 6), (101, 5)):
        conn.execute("INSERT INTO pull_request_labels VALUES (%s, %s)", (pull_request_id, label_id))

    rows = conn.execute("SELECT pull_request_id, label_id FROM pull_request_labels ORDER BY 1, 2")
    assert rows.fetchall() == [(100, 5), (100, 6), (101, 5)]


def test_a_label_is_on_a_pull_request_only_once(conn: psycopg.Connection) -> None:
    add_pull_request_and_label(conn)
    conn.execute("INSERT INTO pull_request_labels VALUES (100, 5)")
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("INSERT INTO pull_request_labels VALUES (100, 5)")


def test_a_pull_request_label_needs_a_pull_request_and_a_label(conn: psycopg.Connection) -> None:
    add_pull_request_and_label(conn)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO pull_request_labels VALUES (999, 5)")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO pull_request_labels VALUES (100, 999)")


def test_a_label_on_a_pull_request_cannot_be_deleted(conn: psycopg.Connection) -> None:
    add_pull_request_and_label(conn)
    conn.execute("INSERT INTO pull_request_labels VALUES (100, 5)")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("DELETE FROM labels WHERE id = 5")


def test_a_repository_needs_an_owner(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO repositories VALUES (10, 99, 'indexer', NULL, 'public', now())")


@pytest.mark.parametrize("visibility", ["public", "private", "internal"])
def test_a_repository_accepts_each_visibility(conn: psycopg.Connection, visibility: str) -> None:
    conn.execute("INSERT INTO repository_owners VALUES (1, 'gitsudo-io', 'Organization', now())")

    conn.execute(
        "INSERT INTO repositories VALUES (10, 1, 'indexer', 'A', %s, now())", (visibility,)
    )


def test_a_repository_rejects_another_visibility(conn: psycopg.Connection) -> None:
    conn.execute("INSERT INTO repository_owners VALUES (1, 'gitsudo-io', 'Organization', now())")

    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO repositories VALUES (10, 1, 'indexer', NULL, 'secret', now())")


def test_a_pull_request_needs_a_repository(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute(
            "INSERT INTO pull_requests VALUES (100, 99, 1, 'Title', NULL, 'open', now(), now())"
        )


def test_a_pull_request_may_have_no_body(conn: psycopg.Connection) -> None:
    add_repository(conn)

    conn.execute(
        "INSERT INTO pull_requests VALUES (100, 10, 1, 'Title', NULL, 'open', now(), now())"
    )


@pytest.mark.parametrize("state", ["open", "closed"])
def test_a_pull_request_accepts_each_state(conn: psycopg.Connection, state: str) -> None:
    add_repository(conn)

    conn.execute(
        "INSERT INTO pull_requests VALUES (100, 10, 1, 'Title', 'Text', %s, now(), now())",
        (state,),
    )


def test_a_pull_request_rejects_another_state(conn: psycopg.Connection) -> None:
    add_repository(conn)

    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO pull_requests VALUES (100, 10, 1, 'Title', NULL, 'merged', now(), now())"
        )


def test_the_number_of_a_pull_request_is_unique_in_its_repository(
    conn: psycopg.Connection,
) -> None:
    add_repository(conn)
    conn.execute("INSERT INTO repositories VALUES (11, 1, 'other', NULL, 'private', now())")
    conn.execute(
        "INSERT INTO pull_requests VALUES (100, 10, 1, 'Title', NULL, 'open', now(), now())"
    )

    conn.execute(
        "INSERT INTO pull_requests VALUES (101, 11, 1, 'Same number', NULL, 'open', now(), now())"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(
            "INSERT INTO pull_requests VALUES (102, 10, 1, 'Again', NULL, 'open', now(), now())"
        )


def test_an_owner_with_repositories_cannot_be_deleted(conn: psycopg.Connection) -> None:
    add_repository(conn)

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("DELETE FROM repository_owners WHERE id = 1")


@pytest.mark.parametrize("column", ["created_at", "updated_at"])
def test_a_pull_request_needs_both_times(conn: psycopg.Connection, column: str) -> None:
    add_repository(conn)
    values = {"created_at": "now()", "updated_at": "now()", column: "NULL"}

    with pytest.raises(psycopg.errors.NotNullViolation):
        query = (
            "INSERT INTO pull_requests VALUES"
            f" (100, 10, 1, 'Title', NULL, 'open', {values['created_at']}, {values['updated_at']})"
        )
        conn.execute(query)  # pyright: ignore[reportArgumentType, reportCallIssue]


def test_the_events_have_an_index_for_the_replay_of_a_repository(
    conn: psycopg.Connection,
) -> None:
    row = conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'webhook_events'"
        " AND indexname = 'webhook_events_target_event_action_idx'"
    ).fetchone()

    assert row is not None
    assert "(target_id, event, action)" in row[0]


def test_the_label_of_a_pull_request_can_be_deleted_and_made_again_in_one_transaction(
    conn: psycopg.Connection,
) -> None:
    add_pull_request_and_label(conn)
    conn.execute("INSERT INTO pull_request_labels VALUES (100, 5)")
    with conn.transaction():
        conn.execute("SET CONSTRAINTS pull_request_labels_label_id_fkey DEFERRED")
        conn.execute("DELETE FROM labels WHERE id = 5")
        conn.execute("INSERT INTO labels VALUES (5, 10, 'bug', 'd73a4a', NULL, now())")
    assert conn.execute("SELECT count(*) FROM pull_request_labels").fetchone() == (1,)


def test_a_deferred_check_fails_at_the_commit_if_the_label_is_not_made_again(
    conn: psycopg.Connection,
) -> None:
    add_pull_request_and_label(conn)
    conn.execute("INSERT INTO pull_request_labels VALUES (100, 5)")
    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        conn.execute("SET CONSTRAINTS pull_request_labels_label_id_fkey DEFERRED")
        conn.execute("DELETE FROM labels WHERE id = 5")
    assert conn.execute("SELECT count(*) FROM labels").fetchone() == (1,)


def test_jobs_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "jobs") == {
        "id": ("bigint", "NO"),
        "kind": ("text", "NO"),
        "key": ("bigint", "NO"),
        "delivery_id": ("text", "YES"),
        "payload": ("jsonb", "YES"),
        "status": ("text", "NO"),
        "attempts": ("integer", "NO"),
        "run_after": ("timestamp with time zone", "NO"),
        "lease_until": ("timestamp with time zone", "YES"),
        "created_at": ("timestamp with time zone", "NO"),
    }


def test_a_new_job_is_pending_with_no_attempts(conn: psycopg.Connection) -> None:
    row = conn.execute(
        "INSERT INTO jobs (kind, key) VALUES ('pull_request', 1) RETURNING status, attempts"
    ).fetchone()

    assert row == ("pending", 0)


def test_a_job_rejects_another_status(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO jobs (kind, key, status) VALUES ('pull_request', 1, 'lost')")


def test_pull_request_search_has_the_related_columns(conn: psycopg.Connection) -> None:
    found = columns(conn, "pull_request_search")

    assert found["related_content_hash"] == ("text", "YES")
    assert found["related_computed_at"] == ("timestamp with time zone", "YES")


def test_pull_request_related_items_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "pull_request_related_items") == {
        "pull_request_id": ("bigint", "NO"),
        "rank": ("integer", "NO"),
        "related_pull_request_id": ("bigint", "NO"),
        "score": ("double precision", "NO"),
        "rerank_score": ("double precision", "YES"),
    }


def test_related_items_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "related_items") == {
        "source_kind": ("text", "NO"),
        "source_id": ("bigint", "NO"),
        "rank": ("integer", "NO"),
        "related_kind": ("text", "NO"),
        "related_id": ("bigint", "NO"),
        "score": ("double precision", "NO"),
        "rerank_score": ("double precision", "YES"),
    }


# ---- issues (migration 0008) ----


def test_issues_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "issues") == {
        "id": ("bigint", "NO"),
        "repository_id": ("bigint", "NO"),
        "number": ("integer", "NO"),
        "title": ("text", "NO"),
        "body": ("text", "YES"),
        "state": ("text", "NO"),
        "state_reason": ("text", "YES"),
        "created_at": ("timestamp with time zone", "NO"),
        "updated_at": ("timestamp with time zone", "NO"),
        "author_login": ("text", "YES"),
        "closed_at": ("timestamp with time zone", "YES"),
        "html_url": ("text", "YES"),
        "tsv": ("tsvector", "YES"),
    }


def add_issue(conn: psycopg.Connection, issue_id: int = 200, number: int = 1) -> None:
    conn.execute(
        "INSERT INTO issues (id, repository_id, number, title, state, created_at, updated_at)"
        " VALUES (%s, 10, %s, 'Title', 'open', now(), now())",
        (issue_id, number),
    )


def test_an_issue_needs_a_repository(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute(
            "INSERT INTO issues (id, repository_id, number, title, state, created_at, updated_at)"
            " VALUES (200, 99, 1, 'Title', 'open', now(), now())"
        )


@pytest.mark.parametrize("state", ["open", "closed"])
def test_an_issue_accepts_each_state(conn: psycopg.Connection, state: str) -> None:
    add_repository(conn)

    conn.execute(
        "INSERT INTO issues (id, repository_id, number, title, state, created_at, updated_at)"
        " VALUES (200, 10, 1, 'Title', %s, now(), now())",
        (state,),
    )


def test_an_issue_rejects_another_state(conn: psycopg.Connection) -> None:
    add_repository(conn)

    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO issues (id, repository_id, number, title, state, created_at, updated_at)"
            " VALUES (200, 10, 1, 'Title', 'merged', now(), now())"
        )


def test_an_issue_accepts_any_state_reason(conn: psycopg.Connection) -> None:
    """GitHub can add reasons, so there is no check."""
    add_repository(conn)
    add_issue(conn)

    conn.execute("UPDATE issues SET state_reason = 'a reason that does not exist yet'")


def test_the_number_of_an_issue_is_unique_in_its_repository(conn: psycopg.Connection) -> None:
    add_repository(conn)
    add_issue(conn, issue_id=200, number=1)

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_issue(conn, issue_id=201, number=1)


def test_an_issue_and_a_pull_request_are_separate_tables(conn: psycopg.Connection) -> None:
    """GitHub never gives one number to both. We do not check it across the two tables."""
    add_repository(conn)
    add_issue(conn, issue_id=200, number=1)

    conn.execute(
        "INSERT INTO pull_requests VALUES (100, 10, 1, 'Title', NULL, 'open', now(), now())"
    )


def test_issue_labels_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "issue_labels") == {
        "issue_id": ("bigint", "NO"),
        "label_id": ("bigint", "NO"),
    }


def test_an_issue_has_many_labels_and_a_label_many_issues_and_pull_requests(
    conn: psycopg.Connection,
) -> None:
    add_repository(conn)
    add_issue(conn, issue_id=200, number=1)
    add_issue(conn, issue_id=201, number=2)
    conn.execute(
        "INSERT INTO pull_requests VALUES (100, 10, 3, 'Title', NULL, 'open', now(), now())"
    )
    conn.execute("INSERT INTO labels VALUES (5, 10, 'bug', 'd73a4a', NULL, now())")
    conn.execute("INSERT INTO labels VALUES (6, 10, 'docs', '0075ca', NULL, now())")
    for issue_id, label_id in ((200, 5), (200, 6), (201, 5)):
        conn.execute("INSERT INTO issue_labels VALUES (%s, %s)", (issue_id, label_id))
    conn.execute("INSERT INTO pull_request_labels VALUES (100, 5)")  # the same label

    rows = conn.execute("SELECT issue_id, label_id FROM issue_labels ORDER BY 1, 2")
    assert rows.fetchall() == [(200, 5), (200, 6), (201, 5)]


def test_a_label_is_on_an_issue_only_once(conn: psycopg.Connection) -> None:
    add_repository(conn)
    add_issue(conn)
    conn.execute("INSERT INTO labels VALUES (5, 10, 'bug', 'd73a4a', NULL, now())")
    conn.execute("INSERT INTO issue_labels VALUES (200, 5)")

    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("INSERT INTO issue_labels VALUES (200, 5)")


def test_an_issue_label_needs_an_issue_and_a_label(conn: psycopg.Connection) -> None:
    add_repository(conn)
    add_issue(conn)
    conn.execute("INSERT INTO labels VALUES (5, 10, 'bug', 'd73a4a', NULL, now())")

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO issue_labels VALUES (999, 5)")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO issue_labels VALUES (200, 999)")


def test_a_label_on_an_issue_cannot_be_deleted(conn: psycopg.Connection) -> None:
    add_repository(conn)
    add_issue(conn)
    conn.execute("INSERT INTO labels VALUES (5, 10, 'bug', 'd73a4a', NULL, now())")
    conn.execute("INSERT INTO issue_labels VALUES (200, 5)")

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("DELETE FROM labels WHERE id = 5")


# ---- issue search (migration 0009) ----


def test_issue_search_has_the_expected_columns(conn: psycopg.Connection) -> None:
    assert columns(conn, "issue_search") == {
        "issue_id": ("bigint", "NO"),
        "content_hash": ("text", "NO"),
        "embedding": ("USER-DEFINED", "YES"),
        "indexed_at": ("timestamp with time zone", "NO"),
        "related_content_hash": ("text", "YES"),
        "related_computed_at": ("timestamp with time zone", "YES"),
    }


def test_a_search_row_needs_an_issue(conn: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("INSERT INTO issue_search (issue_id, content_hash) VALUES (999, 'x')")


def test_an_issue_that_has_a_search_row_cannot_be_deleted_alone(conn: psycopg.Connection) -> None:
    add_repository(conn)
    add_issue(conn)
    conn.execute("INSERT INTO issue_search (issue_id, content_hash) VALUES (200, 'x')")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("DELETE FROM issues WHERE id = 200")


# ---- the views of the items (migration 0010) ----


def test_items_index_shows_pull_requests_and_issues_with_their_labels(
    conn: psycopg.Connection,
) -> None:
    add_pull_request_and_label(conn)
    add_issue(conn, issue_id=100, number=2)  # the same ID as the pull request: another kind
    conn.execute("INSERT INTO pull_request_labels VALUES (100, 5)")
    conn.execute("INSERT INTO issue_labels VALUES (100, 5)")

    items = conn.execute(
        "SELECT kind, id, number, repository, embedding FROM items_index ORDER BY number"
    ).fetchall()
    labels = conn.execute("SELECT kind, id, label_id FROM item_labels ORDER BY kind").fetchall()

    assert items == [
        ("pull_request", 100, 1, "gitsudo-io/indexer", None),  # not indexed, and in the view
        ("issue", 100, 2, "gitsudo-io/indexer", None),
    ]
    assert labels == [("issue", 100, 5), ("pull_request", 100, 5)]
