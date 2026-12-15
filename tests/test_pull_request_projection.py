"""Tests of the `PullRequestProjection` port.

The contract tests run against the in-memory fake and the Postgres adapter. The Postgres adapter
also gets tests of the rows that it writes. They need the compose Postgres and are skipped
without it.
"""

import asyncio
import itertools
from collections.abc import Callable, Coroutine, Generator
from typing import Any

import psycopg
import pytest
from fakes import InMemoryPullRequestProjection
from payloads import pr_payload
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.pull_request_projection_postgres_adapter import (
    PullRequestProjectionPostgresAdapter,
)
from indexer.domain.pull_request_snapshot import PullRequestSnapshot, parse_pull_request_event
from indexer.ports.pull_request_projection import PullRequestProjection

Runner = Callable[[Coroutine[Any, Any, Any]], Any]
T10, T11, T12 = ("2026-12-14T10:00:00Z", "2026-12-14T11:00:00Z", "2026-12-14T12:00:00Z")


def snapshot(**kwargs: Any) -> PullRequestSnapshot:
    return parse_pull_request_event(pr_payload(**kwargs))


@pytest.fixture
def run() -> Generator[Runner]:
    """Run the coroutines on one event loop: the pool belongs to the loop that opened it."""
    with asyncio.Runner() as runner:
        yield runner.run


@pytest.fixture
def database_url() -> Generator[str]:
    with fresh_database() as url:
        apply_migrations(url)
        yield url


@pytest.fixture(params=["memory", pytest.param("postgres", marks=needs_postgres)])
def projection(request: pytest.FixtureRequest, run: Runner) -> Generator[PullRequestProjection]:
    if request.param == "memory":
        yield InMemoryPullRequestProjection()
        return
    with fresh_database() as url:
        apply_migrations(url)
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
        run(pool.open())
        yield PullRequestProjectionPostgresAdapter(pool)
        run(pool.close())


def test_a_new_pull_request_is_applied(projection: PullRequestProjection, run: Runner) -> None:
    assert run(projection.apply(snapshot(updated_at=T10))) is True


def test_a_newer_snapshot_is_applied(projection: PullRequestProjection, run: Runner) -> None:
    run(projection.apply(snapshot(updated_at=T10)))

    assert run(projection.apply(snapshot(updated_at=T11))) is True


def test_an_older_snapshot_is_refused(projection: PullRequestProjection, run: Runner) -> None:
    run(projection.apply(snapshot(updated_at=T11)))

    assert run(projection.apply(snapshot(updated_at=T10))) is False


def test_the_same_snapshot_again_is_applied(projection: PullRequestProjection, run: Runner) -> None:
    """A redelivery has the same time. It is not older, so it is applied (and changes nothing)."""
    run(projection.apply(snapshot(updated_at=T10)))

    assert run(projection.apply(snapshot(updated_at=T10))) is True


def test_pull_requests_do_not_hide_each_other(
    projection: PullRequestProjection, run: Runner
) -> None:
    run(projection.apply(snapshot(pr_id=1, number=1, updated_at=T12)))

    assert run(projection.apply(snapshot(pr_id=2, number=2, updated_at=T10))) is True


# Tests of the rows that the Postgres adapter writes.


def read(url: str, query: str) -> list[tuple]:
    with psycopg.connect(url) as conn:
        return conn.execute(query).fetchall()  # pyright: ignore[reportArgumentType, reportCallIssue]


@pytest.fixture
def adapter(database_url: str, run: Runner) -> Generator[PullRequestProjectionPostgresAdapter]:
    pool: AsyncConnectionPool = AsyncConnectionPool(database_url, open=False)
    run(pool.open())
    yield PullRequestProjectionPostgresAdapter(pool)
    run(pool.close())


@needs_postgres
def test_it_writes_the_draft_flag_the_author_the_branches_and_the_address(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    run(adapter.apply(snapshot(pr_id=5, number=3, title="Hello", repo_id=10, repo_name="indexer")))

    assert read(
        database_url,
        "SELECT draft, author_login, merged_at, closed_at, base_ref, head_ref, html_url"
        " FROM pull_requests",
    ) == [
        (
            True,
            "aisrael",
            None,
            None,
            "main",
            "data-model",
            "https://github.com/gitsudo-io/github-repository-indexer/pull/9",
        )
    ]


@needs_postgres
def test_it_writes_the_owner_the_repository_and_the_pull_request(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    run(adapter.apply(snapshot(pr_id=5, number=3, title="Hello", repo_id=10, repo_name="indexer")))

    assert read(database_url, "SELECT id, name, type FROM repository_owners") == [
        (121780924, "gitsudo-io", "Organization")
    ]
    assert read(database_url, "SELECT id, owner_id, name FROM repositories") == [
        (10, 121780924, "indexer")
    ]
    assert read(database_url, "SELECT id, repository_id, number, title FROM pull_requests") == [
        (5, 10, 3, "Hello")
    ]


@needs_postgres
def test_an_older_snapshot_does_not_change_the_pull_request_the_repository_or_the_owner(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    run(
        adapter.apply(
            snapshot(title="New", repo_name="renamed", owner_login="new-name", updated_at=T11)
        )
    )

    run(
        adapter.apply(
            snapshot(title="Old", repo_name="old-name", owner_login="old-name", updated_at=T10)
        )
    )

    assert read(database_url, "SELECT title FROM pull_requests") == [("New",)]
    assert read(database_url, "SELECT name FROM repositories") == [("renamed",)]
    assert read(database_url, "SELECT name FROM repository_owners") == [("new-name",)]


@needs_postgres
def test_an_old_event_of_another_pull_request_does_not_undo_a_newer_rename(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    """Two pull requests share one repository: the guard of one pull request is not enough."""
    run(adapter.apply(snapshot(pr_id=2, number=2, repo_name="renamed", updated_at=T12)))

    applied = run(adapter.apply(snapshot(pr_id=1, number=1, repo_name="old-name", updated_at=T11)))

    assert applied is True  # pull request 1 is new, so it is applied
    assert read(database_url, "SELECT id FROM pull_requests ORDER BY id") == [(1,), (2,)]
    assert read(database_url, "SELECT name FROM repositories") == [("renamed",)]


@needs_postgres
def test_a_newer_snapshot_updates_the_repository_and_the_owner(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    run(adapter.apply(snapshot(repo_name="old-name", owner_login="old", updated_at=T10)))

    run(adapter.apply(snapshot(repo_name="renamed", owner_login="new", updated_at=T11)))

    assert read(database_url, "SELECT name FROM repositories") == [("renamed",)]
    assert read(database_url, "SELECT name FROM repository_owners") == [("new",)]


@needs_postgres
def test_events_of_one_pull_request_at_the_same_time_leave_the_newest(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    snapshots = [snapshot(title=f"v{i}", updated_at=f"2026-12-14T10:00:0{i}Z") for i in range(8)]

    async def apply_all() -> list[bool]:
        return list(await asyncio.gather(*(adapter.apply(s) for s in reversed(snapshots))))

    run(apply_all())

    assert read(database_url, "SELECT title FROM pull_requests") == [("v7",)]


@needs_postgres
def test_every_order_of_the_events_gives_the_same_table(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    snapshots = [
        snapshot(title="opened", state="open", updated_at=T10, repo_name="a"),
        snapshot(title="edited", state="open", updated_at=T11, repo_name="b"),
        snapshot(title="closed", state="closed", updated_at=T12, repo_name="c"),
    ]
    results = set()
    for order in itertools.permutations(snapshots):
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute("DELETE FROM pull_requests; DELETE FROM repositories;")
        for item in order:
            run(adapter.apply(item))
        results.add(
            tuple(
                read(
                    database_url,
                    "SELECT p.title, p.state, r.name FROM pull_requests p"
                    " JOIN repositories r ON r.id = p.repository_id",
                )
            )
        )

    assert results == {(("closed", "closed", "c"),)}


LINKS = "SELECT pull_request_id, label_id FROM pull_request_labels ORDER BY 1, 2"
LABELS = "SELECT id, repository_id, name, color, updated_at FROM labels ORDER BY id"


@needs_postgres
def test_it_writes_the_labels_and_links_them_to_the_pull_request(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    run(adapter.apply(snapshot(pr_id=5, labels=["bug", "docs"], updated_at=T10)))

    rows = read(database_url, LABELS)
    assert [(row[1], row[2], row[3]) for row in rows] == [
        (10, "bug", "d73a4a"),
        (10, "docs", "d73a4a"),
    ]
    assert [row[0] for row in read(database_url, LINKS)] == [5, 5]
    assert len({row[1] for row in read(database_url, LINKS)}) == 2


@needs_postgres
def test_a_newer_event_replaces_the_labels_of_the_pull_request(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    run(adapter.apply(snapshot(pr_id=5, labels=["bug", "docs"], updated_at=T10)))
    run(adapter.apply(snapshot(pr_id=5, labels=["docs"], updated_at=T11)))  # "bug" was removed

    names = read(
        database_url,
        "SELECT l.name FROM pull_request_labels pl JOIN labels l ON l.id = pl.label_id",
    )
    assert names == [("docs",)]


@needs_postgres
def test_an_older_event_does_not_change_the_labels_of_the_pull_request(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    run(adapter.apply(snapshot(pr_id=5, labels=["docs"], updated_at=T11)))

    applied = run(adapter.apply(snapshot(pr_id=5, labels=["bug"], updated_at=T10)))

    assert applied is False
    names = read(
        database_url,
        "SELECT l.name FROM pull_request_labels pl JOIN labels l ON l.id = pl.label_id",
    )
    assert names == [("docs",)]


@needs_postgres
def test_a_label_is_shared_by_the_pull_requests_that_use_it(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    run(adapter.apply(snapshot(pr_id=1, number=1, labels=["bug"], updated_at=T10)))
    run(adapter.apply(snapshot(pr_id=2, number=2, labels=["bug"], updated_at=T11)))

    assert len(read(database_url, LABELS)) == 1
    assert [row[0] for row in read(database_url, LINKS)] == [1, 2]


@needs_postgres
def test_an_older_event_does_not_change_a_label_that_a_newer_event_wrote(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    newer = pr_payload(pr_id=1, number=1, labels=["bug"], updated_at=T11)
    newer["pull_request"]["labels"][0]["color"] = "ffffff"  # the label was changed
    older = pr_payload(pr_id=2, number=2, labels=["bug"], updated_at=T10)
    run(adapter.apply(parse_pull_request_event(newer)))
    run(adapter.apply(parse_pull_request_event(older)))

    assert [row[3] for row in read(database_url, LABELS)] == ["ffffff"]
    assert [row[0] for row in read(database_url, LINKS)] == [1, 2]


@needs_postgres
def test_a_pull_request_with_no_labels_has_no_links(
    adapter: PullRequestProjectionPostgresAdapter, database_url: str, run: Runner
) -> None:
    run(adapter.apply(snapshot(pr_id=5, labels=["bug"], updated_at=T10)))
    run(adapter.apply(snapshot(pr_id=5, labels=[], updated_at=T11)))

    assert read(database_url, LINKS) == []
    assert len(read(database_url, LABELS)) == 1  # the label stays: other pull requests may use it
