"""Tests of scripts/rebuild-tables.py, each with a fresh database (needs the compose Postgres)."""

import json
from collections.abc import Generator

import psycopg
import pytest
from payloads import issue_payload, pr_payload
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres
from psycopg.types.json import Jsonb

rebuild = load_script("rebuild-tables.py")

pytestmark = needs_postgres


@pytest.fixture
def conn(monkeypatch: pytest.MonkeyPatch) -> Generator[psycopg.Connection]:
    with fresh_database() as url:
        apply_migrations(url)
        monkeypatch.setenv("INDEXER_DATABASE_URL", url)
        with psycopg.connect(url, autocommit=True) as connection:
            yield connection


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


def add_event_without_payload(
    conn: psycopg.Connection, delivery_id: str, body: bytes, *, event: str = "pull_request"
) -> None:
    """An event as the delivery store saves it when the body has `\\u0000`."""
    conn.execute(
        "INSERT INTO webhook_events"
        " (delivery_id, target_id, event, action, headers, body, payload, received_at)"
        " VALUES (%s, '10', %s, NULL, %s, %s, NULL, '2026-12-14T12:00:00Z')",
        (delivery_id, event, Jsonb({}), body),
    )


def pull_requests(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT id, repository_id, number, title, state, updated_at FROM pull_requests ORDER BY id"
    ).fetchall()


def links(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT pl.pull_request_id, l.name FROM pull_request_labels pl"
        " JOIN labels l ON l.id = pl.label_id ORDER BY 1, 2"
    ).fetchall()


def label_rows(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute("SELECT name, color, updated_at FROM labels ORDER BY name").fetchall()


def run(*args: str) -> int:
    return rebuild.main(list(args))


def run_tables(*tables: str) -> None:
    for table in tables:
        assert run("--table", table) == 0


def run_pull_requests() -> int:
    """Rebuild the tables that `pull_requests` needs, in order, and then `pull_requests`."""
    run_tables("owners", "repositories", "labels")
    return run("--table", "pull_requests")


def test_the_table_option_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run()

    assert exit_info.value.code == 2
    assert "--table" in capsys.readouterr().err


def test_an_unknown_table_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run("--table", "comments")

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

    assert run_pull_requests() == 0

    rows = pull_requests(conn)
    assert [(row[0], row[1], row[2], row[3], row[4]) for row in rows] == [
        (1, 10, 1, "First", "open"),
        (2, 10, 2, "Second", "closed"),
    ]
    assert "rebuilt pull_requests: deleted 0, read 2 events, applied 2" in capsys.readouterr().out


def test_it_deletes_the_rows_that_the_events_do_not_explain(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1))
    run_pull_requests()
    conn.execute(
        "INSERT INTO pull_requests VALUES (99, 10, 99, 'Stale', NULL, 'open', now(), now())"
    )
    capsys.readouterr()

    assert run_pull_requests() == 0

    assert [row[0] for row in pull_requests(conn)] == [1]
    assert "deleted 2" in capsys.readouterr().out


def test_it_gives_the_same_table_when_it_runs_again(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, title="Old", updated_at="2026-12-14T10:00:00Z"))
    add_event(conn, "d2", pr_payload(pr_id=1, title="New", updated_at="2026-12-14T11:00:00Z"))
    run_pull_requests()
    first = pull_requests(conn)

    run_pull_requests()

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

    run_pull_requests()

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

    run_pull_requests()

    assert pull_requests(conn)[0][3] == "Second"


def test_events_of_other_kinds_are_ignored(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload())
    add_event(conn, "d2", {"ref": "refs/heads/main", "commits": []}, event="push")

    assert run_pull_requests() == 0

    assert len(pull_requests(conn)) == 1


def test_an_event_that_is_not_valid_is_skipped_with_a_warning(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "good", pr_payload(pr_id=1))
    add_event(conn, "bad", {"action": "opened"})
    add_event(conn, "none", None)

    assert run_pull_requests() == 0

    out = capsys.readouterr().out
    assert "skipped bad: pull_request is missing" in out
    assert "skipped none" in out
    assert "applied 1, older 0, invalid 2" in out
    assert [row[0] for row in pull_requests(conn)] == [1]


def test_a_failure_rolls_back_and_the_table_keeps_its_rows(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, number=1))
    run_pull_requests()
    # Two pull requests with the same number in one repository break the unique constraint.
    add_event(conn, "d2", pr_payload(pr_id=2, number=1), received_at="2026-12-14T12:01:00Z")
    capsys.readouterr()

    assert run_pull_requests() == 1

    assert "was not rebuilt (it keeps its rows)" in capsys.readouterr().err
    assert [row[0] for row in pull_requests(conn)] == [1]


def test_pull_requests_gives_back_the_pull_request_labels(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, number=1, labels=["bug", "docs"]))
    add_event(conn, "d2", pr_payload(pr_id=2, number=2, labels=["docs"]))

    assert run_pull_requests() == 0

    assert links(conn) == [(1, "bug"), (1, "docs"), (2, "docs")]
    assert [row[0] for row in label_rows(conn)] == ["bug", "docs"]


def test_pull_requests_uses_the_newest_label_list_of_each_pull_request(
    conn: psycopg.Connection,
) -> None:
    # The label "bug" was removed in the newest event. It arrived first.
    add_event(
        conn,
        "d1",
        pr_payload(pr_id=1, labels=["docs"], updated_at="2026-12-14T11:00:00Z"),
        received_at="2026-12-14T12:00:00Z",
    )
    add_event(
        conn,
        "d2",
        pr_payload(pr_id=1, labels=["bug", "docs"], updated_at="2026-12-14T10:00:00Z"),
        received_at="2026-12-14T12:01:00Z",
    )

    run_pull_requests()

    assert links(conn) == [(1, "docs")]


def test_pull_requests_deletes_the_links_that_the_events_do_not_explain(
    conn: psycopg.Connection,
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, labels=["bug"]))
    run_pull_requests()
    conn.execute("INSERT INTO labels VALUES (7, 10, 'stale', 'ffffff', NULL, now())")
    conn.execute("INSERT INTO pull_request_labels VALUES (1, 7)")

    assert run("--table", "pull_requests") == 0

    assert links(conn) == [(1, "bug")]


def test_labels_makes_the_labels_from_the_events(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, number=1, labels=["bug", "docs"]))
    add_event(conn, "d2", pr_payload(pr_id=2, number=2, labels=["docs"]))
    run_tables("owners", "repositories")
    capsys.readouterr()

    assert run("--table", "labels") == 0

    assert [row[0] for row in label_rows(conn)] == ["bug", "docs"]
    assert "rebuilt labels: deleted 0, read 2 events, applied 3, older 0" in capsys.readouterr().out


def test_labels_leaves_the_pull_requests_and_their_links_alone(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, labels=["bug", "docs"]))
    run_pull_requests()
    before = (pull_requests(conn), links(conn))

    assert run("--table", "labels") == 0

    assert (pull_requests(conn), links(conn)) == before


def test_labels_deletes_the_labels_that_the_events_do_not_explain(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, labels=["bug"]))
    run_tables("owners", "repositories", "labels")
    conn.execute("INSERT INTO labels VALUES (7, 10, 'stale', 'ffffff', NULL, now())")
    capsys.readouterr()

    assert run("--table", "labels") == 0

    assert [row[0] for row in label_rows(conn)] == ["bug"]
    assert "deleted 2" in capsys.readouterr().out


def test_labels_uses_the_newest_version_of_a_label(conn: psycopg.Connection) -> None:
    old = pr_payload(pr_id=1, number=1, labels=["bug"], updated_at="2026-12-14T10:00:00Z")
    new = pr_payload(pr_id=2, number=2, labels=["bug"], updated_at="2026-12-14T11:00:00Z")
    new["pull_request"]["labels"][0]["color"] = "ffffff"  # the label was changed
    add_event(conn, "d1", new, received_at="2026-12-14T12:00:00Z")  # it arrived first
    add_event(conn, "d2", old, received_at="2026-12-14T12:01:00Z")

    run_tables("owners", "repositories", "labels")

    assert [(row[0], row[1]) for row in label_rows(conn)] == [("bug", "ffffff")]


def test_labels_fails_and_keeps_its_rows_if_a_pull_request_still_needs_a_label(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, labels=["bug"]))
    run_pull_requests()
    # The label 7 has a link, but no event names it.
    conn.execute("INSERT INTO labels VALUES (7, 10, 'orphan', 'ffffff', NULL, now())")
    conn.execute("INSERT INTO pull_request_labels VALUES (1, 7)")
    capsys.readouterr()

    assert run("--table", "labels") == 1

    err = capsys.readouterr().err
    assert "was not rebuilt (it keeps its rows)" in err
    assert "Rebuild pull_requests: uv run scripts/rebuild-tables.py --table pull_requests" in err
    assert [row[0] for row in label_rows(conn)] == ["bug", "orphan"]
    assert links(conn) == [(1, "bug"), (1, "orphan")]


def test_owners_writes_only_the_owners(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload(labels=["bug"]))

    assert run("--table", "owners") == 0

    assert conn.execute("SELECT id, name, type FROM repository_owners").fetchall() == [
        (121780924, "gitsudo-io", "Organization")
    ]
    for table in ("repositories", "labels", "pull_requests", "pull_request_labels"):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)


def test_repositories_writes_only_the_repositories(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload(labels=["bug"]))
    run_tables("owners")

    assert run("--table", "repositories") == 0

    assert conn.execute("SELECT id, owner_id, name, visibility FROM repositories").fetchall() == [
        (10, 121780924, "indexer", "public")
    ]
    for table in ("labels", "pull_requests"):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)


def test_a_table_that_others_point_to_can_be_rebuilt_when_they_have_rows(
    conn: psycopg.Connection,
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, labels=["bug"]))
    run_pull_requests()
    before = (pull_requests(conn), links(conn), label_rows(conn))

    for table in ("owners", "repositories", "labels"):
        assert run("--table", table) == 0

    assert (pull_requests(conn), links(conn), label_rows(conn)) == before


@pytest.mark.parametrize(
    ("table", "missing"),
    [("repositories", "owners"), ("labels", "repositories"), ("pull_requests", "repositories")],
)
def test_a_table_says_which_table_to_rebuild_first(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str], table: str, missing: str
) -> None:
    add_event(conn, "d1", pr_payload(labels=["bug"]))

    assert run("--table", table) == 1

    err = capsys.readouterr().err
    assert f"{table} was not rebuilt (it keeps its rows)" in err
    assert f"Rebuild {missing} first: uv run scripts/rebuild-tables.py --table {missing}" in err


def test_pull_requests_says_to_rebuild_the_labels_first(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(labels=["bug"]))
    run_tables("owners", "repositories")  # the labels are missing
    capsys.readouterr()

    assert run("--table", "pull_requests") == 1

    err = capsys.readouterr().err
    assert "Rebuild labels first: uv run scripts/rebuild-tables.py --table labels" in err
    assert pull_requests(conn) == []


def test_owners_says_to_rebuild_the_repositories_if_one_points_to_an_unknown_owner(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload())
    run_tables("owners", "repositories")
    # A repository of an owner that no event names.
    conn.execute("INSERT INTO repository_owners VALUES (5, 'ghost', 'User', now())")
    conn.execute("INSERT INTO repositories VALUES (50, 5, 'ghost-repo', NULL, 'public', now())")
    capsys.readouterr()

    assert run("--table", "owners") == 1

    err = capsys.readouterr().err
    assert "Rebuild repositories: uv run scripts/rebuild-tables.py --table repositories" in err
    assert conn.execute("SELECT count(*) FROM repository_owners").fetchone() == (2,)


def snapshot_of_tables(conn: psycopg.Connection) -> dict[str, list[tuple]]:
    queries = {
        "owners": "SELECT id, name, type, updated_at FROM repository_owners ORDER BY id",
        "repositories": "SELECT id, owner_id, name, updated_at FROM repositories ORDER BY id",
        "labels": "SELECT id, repository_id, name, color, updated_at FROM labels ORDER BY id",
        "pull_requests": "SELECT id, repository_id, number, title, state FROM pull_requests"
        " ORDER BY id",
        "links": "SELECT pull_request_id, label_id FROM pull_request_labels ORDER BY 1, 2",
    }
    return {name: conn.execute(query).fetchall() for name, query in queries.items()}  # pyright: ignore[reportArgumentType, reportCallIssue]


def add_several_events(conn: psycopg.Connection) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, number=1, labels=["bug", "docs"]))
    add_event(
        conn, "d2", pr_payload(pr_id=2, number=2, labels=["docs"], repo_id=11, repo_name="other"),
        received_at="2026-12-14T12:01:00Z",
    )  # fmt: skip
    add_event(
        conn,
        "d3",
        pr_payload(pr_id=1, number=1, labels=["docs"], updated_at="2026-12-14T11:00:00Z"),
        received_at="2026-12-14T12:02:00Z",
    )


def test_the_order_of_the_tables_follows_the_dependencies() -> None:
    order = rebuild.build_order(set(rebuild.TABLES))

    assert order == ["owners", "repositories", "labels", "pull_requests", "issues", "links"]


@pytest.mark.parametrize(
    ("selected", "expected"),
    [
        ({"pull_requests", "labels"}, ["labels", "pull_requests"]),
        ({"labels", "pull_requests"}, ["labels", "pull_requests"]),
        ({"pull_requests", "owners"}, ["owners", "pull_requests"]),
        ({"labels"}, ["labels"]),
        ({"issues", "pull_requests"}, ["pull_requests", "issues"]),
        ({"issues", "labels", "owners"}, ["owners", "labels", "issues"]),
    ],
)
def test_a_subset_of_the_tables_is_put_in_the_order_of_the_dependencies(
    selected: set[str], expected: list[str]
) -> None:
    assert rebuild.build_order(selected) == expected


def test_every_table_that_a_table_needs_comes_before_it() -> None:
    order = rebuild.build_order(set(rebuild.TABLES))

    for table, needs in rebuild.DEPENDS_ON.items():
        assert all(order.index(need) < order.index(table) for need in needs)


@pytest.mark.parametrize(
    "args",
    [
        ("--table", "labels,pull_requests"),
        ("--table", "pull_requests,labels"),
        ("--table", "pull_requests", "--table", "labels"),
        ("--table", "labels", "--table", "labels,pull_requests"),
    ],
)
def test_more_than_one_table_can_be_given(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str], args: tuple[str, ...]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, labels=["bug"]))
    run_tables("owners", "repositories")
    capsys.readouterr()

    assert run(*args) == 0

    out = capsys.readouterr().out
    assert out.index("rebuilt labels:") < out.index(
        "rebuilt pull_requests:"
    )  # the order of the graph
    assert links(conn) == [(1, "bug")]


def test_all_gives_the_same_tables_as_one_table_after_the_other(
    conn: psycopg.Connection,
) -> None:
    add_several_events(conn)
    run_tables("owners", "repositories", "labels", "pull_requests")
    one_by_one = snapshot_of_tables(conn)

    assert run("--all") == 0

    assert snapshot_of_tables(conn) == one_by_one
    assert one_by_one["links"] != []


def test_all_works_on_an_empty_database_and_reports_each_table(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_several_events(conn)

    assert run("--all") == 0

    out = capsys.readouterr().out
    for name in ("owners", "repositories", "labels", "pull_requests"):
        assert f"rebuilt {name}: deleted 0, read 3 events" in out
    assert [row[0] for row in label_rows(conn)] == ["bug", "docs"]
    assert links(conn) == [(1, "docs"), (2, "docs")]


def test_all_reads_the_events_once(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1))
    add_event(conn, "bad", {"action": "opened"})

    assert run("--all") == 0

    out = capsys.readouterr().out
    assert out.count("skipped bad") == 1  # one pass: the warning is printed once


def test_all_deletes_the_rows_that_the_events_do_not_explain(
    conn: psycopg.Connection,
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, labels=["bug"]))
    run("--all")
    conn.execute("INSERT INTO labels VALUES (7, 10, 'stale', 'ffffff', NULL, now())")
    conn.execute("INSERT INTO pull_request_labels VALUES (1, 7)")

    assert run("--all") == 0

    assert [row[0] for row in label_rows(conn)] == ["bug"]
    assert links(conn) == [(1, "bug")]


def test_all_cannot_be_used_with_table(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run("--all", "--table", "labels")

    assert exit_info.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["comments", "labels,comments", ",", ""])
def test_a_list_with_an_unknown_table_is_refused(
    capsys: pytest.CaptureFixture[str], value: str
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run("--table", value)

    assert exit_info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_a_failure_with_more_than_one_table_rolls_back_all_of_them(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, number=1, labels=["bug"]))
    run("--all")
    before = snapshot_of_tables(conn)
    # Two pull requests with the same number in one repository break the unique constraint.
    add_event(conn, "d2", pr_payload(pr_id=2, number=1), received_at="2026-12-14T12:01:00Z")
    capsys.readouterr()

    assert run("--table", "labels,pull_requests") == 1

    assert (
        "labels, pull_requests were not rebuilt (they keep their rows)" in capsys.readouterr().err
    )
    assert snapshot_of_tables(conn) == before


def test_the_hint_says_to_add_the_missing_table_to_the_list(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event(conn, "d1", pr_payload(labels=["bug"]))
    run_tables("owners")  # the repositories are missing
    capsys.readouterr()

    assert run("--table", "labels,pull_requests") == 1

    err = capsys.readouterr().err
    assert (
        "Rebuild repositories first: uv run scripts/rebuild-tables.py --table repositories" in err
    )
    assert "--table repositories,labels" in err


# ---- issues ----


def issues(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT id, repository_id, number, title, state, updated_at FROM issues ORDER BY id"
    ).fetchall()


def add_issue_event(conn: psycopg.Connection, delivery_id: str, **kwargs: object) -> None:
    add_event(conn, delivery_id, issue_payload(**kwargs), event="issues")  # type: ignore[arg-type]


def run_issues() -> int:
    run_tables("owners", "repositories", "labels")
    return run("--table", "issues")


def test_it_makes_the_issues_from_the_events(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_issue_event(conn, "d1", issue_id=1, number=1, title="First")
    add_issue_event(conn, "d2", issue_id=2, number=2, title="Second", state="closed")

    assert run_issues() == 0

    assert [row[:5] for row in issues(conn)] == [
        (1, 10, 1, "First", "open"),
        (2, 10, 2, "Second", "closed"),
    ]
    assert "rebuilt issues: deleted 0, read 2 events, applied 2" in capsys.readouterr().out


def test_it_links_the_labels_of_the_issues(conn: psycopg.Connection) -> None:
    add_issue_event(conn, "d1", issue_id=1, labels=["bug", "docs"])

    assert run_issues() == 0

    rows = conn.execute(
        "SELECT il.issue_id, l.name FROM issue_labels il JOIN labels l ON l.id = il.label_id"
        " ORDER BY 2"
    ).fetchall()
    assert rows == [(1, "bug"), (1, "docs")]


def test_it_deletes_the_issues_that_the_events_do_not_explain(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_issue_event(conn, "d1", issue_id=1)
    run_issues()
    conn.execute(
        "INSERT INTO issues (id, repository_id, number, title, state, created_at, updated_at)"
        " VALUES (99, 10, 99, 'Stale', 'open', now(), now())"
    )
    capsys.readouterr()

    assert run_issues() == 0

    assert [row[0] for row in issues(conn)] == [1]


def test_the_newest_update_of_an_issue_wins_whatever_the_order_of_arrival(
    conn: psycopg.Connection,
) -> None:
    add_issue_event(
        conn,
        "d1",
        issue_id=1,
        title="New",
        updated_at="2026-12-14T11:00:00Z",
    )
    add_issue_event(
        conn,
        "d2",
        issue_id=1,
        title="Old",
        updated_at="2026-12-14T10:00:00Z",
    )

    assert run_issues() == 0

    assert [row[3] for row in issues(conn)] == ["New"]


def test_the_issues_and_the_pull_requests_do_not_read_each_others_events(
    conn: psycopg.Connection,
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, number=1))
    add_issue_event(conn, "d2", issue_id=2, number=2)

    run_tables("owners", "repositories", "labels")
    assert run("--table", "pull_requests") == 0
    assert run("--table", "issues") == 0

    assert [row[0] for row in pull_requests(conn)] == [1]
    assert [row[0] for row in issues(conn)] == [2]


def test_the_owners_the_repositories_and_the_labels_come_from_both_kinds_of_event(
    conn: psycopg.Connection,
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, repo_id=10, repo_name="indexer", labels=["bug"]))
    add_issue_event(conn, "d2", issue_id=2, repo_id=20, repo_name="other", labels=["docs"])

    assert run("--all") == 0

    assert conn.execute("SELECT id FROM repositories ORDER BY id").fetchall() == [(10,), (20,)]
    assert conn.execute("SELECT name FROM labels ORDER BY name").fetchall() == [
        ("bug",),
        ("docs",),
    ]
    assert [row[0] for row in pull_requests(conn)] == [1]
    assert [row[0] for row in issues(conn)] == [2]


def test_an_issue_event_that_is_not_valid_is_skipped_with_a_warning(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_issue_event(conn, "d1", issue_id=1)
    add_event(conn, "bad", {"action": "opened"}, event="issues")

    assert run_issues() == 0

    out = capsys.readouterr().out
    assert "warning: skipped bad" in out
    assert [row[0] for row in issues(conn)] == [1]


def test_a_failing_issue_rebuild_keeps_the_issues_and_says_which_table_to_rebuild(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_issue_event(conn, "d1", issue_id=1)
    run_issues()
    capsys.readouterr()
    conn.execute("DELETE FROM issue_labels")
    add_issue_event(conn, "d2", issue_id=2, number=2, repo_id=77)  # its repository is not there

    assert run("--table", "issues") == 1

    assert [row[0] for row in issues(conn)] == [1]
    assert "Rebuild repositories first" in capsys.readouterr().err


INSERT_EMBEDDING = (
    "INSERT INTO item_embeddings (kind, id, repository_id, state, label_ids, embedding)"
    " VALUES (%s, 1, 10, 'open', '{}', array_fill(0::real, ARRAY[1024])::vector)"
)


def test_the_pull_request_rebuild_fixes_the_state_and_labels_in_item_embeddings(
    conn: psycopg.Connection,
) -> None:
    add_event(conn, "d1", pr_payload(pr_id=1, state="closed", labels=["bug", "docs"]))
    run_pull_requests()
    conn.execute(INSERT_EMBEDDING, ("pull_request",))  # an old copy: open, with no label

    assert run("--table", "pull_requests") == 0

    row = conn.execute("SELECT state, cardinality(label_ids) FROM item_embeddings").fetchone()
    assert row == ("closed", 2)


def test_the_issue_rebuild_fixes_the_state_and_labels_in_item_embeddings(
    conn: psycopg.Connection,
) -> None:
    add_issue_event(conn, "d1", issue_id=1, state="closed", labels=["bug"])
    run_issues()
    conn.execute(INSERT_EMBEDDING, ("issue",))  # an old copy: open, with no label

    assert run("--table", "issues") == 0

    row = conn.execute("SELECT state, cardinality(label_ids) FROM item_embeddings").fetchone()
    assert row == ("closed", 1)


def test_an_event_without_a_payload_is_read_from_its_body(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    body = json.dumps(pr_payload(pr_id=1, title="a\x00b")).encode()
    add_event_without_payload(conn, "d1", body)

    assert run_pull_requests() == 0

    assert [row[3] for row in pull_requests(conn)] == [r"a\x00b"]
    assert "read 1 events, applied 1, older 0, invalid 0" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("without_payload", "with_payload"),
    [
        ("2026-12-14T10:00:00Z", "2026-12-14T11:00:00Z"),
        ("2026-12-14T11:00:00Z", "2026-12-14T10:00:00Z"),
    ],
)
def test_an_event_without_a_payload_keeps_its_place_in_the_replay_order(
    conn: psycopg.Connection, without_payload: str, with_payload: str
) -> None:
    body = json.dumps(pr_payload(pr_id=1, title="no payload", updated_at=without_payload))
    add_event_without_payload(conn, "d1", body.encode())
    add_event(conn, "d2", pr_payload(pr_id=1, title="payload", updated_at=with_payload))

    assert run_pull_requests() == 0

    newest = "no payload" if without_payload > with_payload else "payload"
    assert [row[3] for row in pull_requests(conn)] == [newest]


def test_a_body_that_is_not_json_is_skipped_with_a_warning(
    conn: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_event_without_payload(conn, "d1", b"not JSON")

    assert run("--table", "owners") == 0

    output = capsys.readouterr().out
    assert "warning: skipped d1: the body is not JSON" in output
    assert "invalid 1" in output
