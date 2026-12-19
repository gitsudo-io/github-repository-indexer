"""Tests of `item_embeddings`: the repository, the state and the labels follow the item (ADR 0018).

The table has the columns that a filtered search needs. The projection of the item and the
indexer keep them current. These tests need the compose Postgres (with the `vector` extension).
"""

import asyncio
from collections.abc import Callable, Coroutine, Generator
from typing import Any

import pytest
from fakes import HashEmbedder
from payloads import issue_payload, pr_payload
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.issue_projection_postgres_adapter import (
    IssueProjectionPostgresAdapter,
)
from indexer.adapters.outbound.issue_search_index_postgres_adapter import (
    IssueSearchIndexPostgresAdapter,
)
from indexer.adapters.outbound.pull_request_projection_postgres_adapter import (
    PullRequestProjectionPostgresAdapter,
)
from indexer.adapters.outbound.pull_request_search_index_postgres_adapter import (
    PullRequestSearchIndexPostgresAdapter,
)
from indexer.domain.issue_snapshot import parse_issue_event
from indexer.domain.pull_request_snapshot import parse_pull_request_event
from indexer.services.issue_indexer import IssueIndexer
from indexer.services.pull_request_indexer import PullRequestIndexer

pytestmark = needs_postgres

T10, T11, T12 = ("2026-12-14T10:00:00Z", "2026-12-14T11:00:00Z", "2026-12-14T12:00:00Z")

# The rows whose copy of the repository, the state or the labels is not the one of the item. The
# labels are read from the link tables here, and not with the SQL of the code under test.
OUT_OF_SYNC = """
SELECT e.kind, e.id
FROM item_embeddings e
JOIN (
    SELECT 'pull_request' AS kind, p.id, p.repository_id, p.state,
           ARRAY(SELECT label_id FROM pull_request_labels WHERE pull_request_id = p.id
                 ORDER BY label_id) AS label_ids
    FROM pull_requests p
    UNION ALL
    SELECT 'issue', i.id, i.repository_id, i.state,
           ARRAY(SELECT label_id FROM issue_labels WHERE issue_id = i.id ORDER BY label_id)
    FROM issues i
) item ON item.kind = e.kind AND item.id = e.id
WHERE (e.repository_id, e.state, e.label_ids)
      IS DISTINCT FROM (item.repository_id, item.state, item.label_ids)
"""

Runner = Callable[[Coroutine[Any, Any, Any]], Any]


@pytest.fixture
def run() -> Generator[Runner]:
    """Run the coroutines on one event loop: the pool belongs to the loop that opened it."""
    with asyncio.Runner() as runner:
        yield runner.run


@pytest.fixture
def pool(run: Runner) -> Generator[AsyncConnectionPool]:
    with fresh_database() as url:
        apply_migrations(url)
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
        run(pool.open())
        yield pool
        run(pool.close())


def rows(pool: AsyncConnectionPool, run: Runner, query: str) -> list[tuple]:
    async def fetch() -> list[tuple]:
        async with pool.connection() as connection:
            cursor = await connection.execute(query)  # pyright: ignore[reportCallIssue, reportArgumentType]
            return await cursor.fetchall()

    return run(fetch())


def embedding(pool: AsyncConnectionPool, run: Runner, kind: str) -> tuple:
    """(state, number of labels, the version of the row) of the only row of the kind."""
    (row,) = rows(
        pool,
        run,
        "SELECT state, cardinality(label_ids), xmin::text FROM item_embeddings"
        f" WHERE kind = '{kind}'",
    )
    return row


class PullRequestCase:
    kind = "pull_request"

    def __init__(self, pool: AsyncConnectionPool, run: Runner) -> None:
        self.pool, self.run = pool, run
        self.projection = PullRequestProjectionPostgresAdapter(pool)

    def apply(self, **kwargs: Any) -> bool:
        snapshot = parse_pull_request_event(pr_payload(**kwargs))
        return self.run(self.projection.apply(snapshot))

    def index(self) -> int:
        indexer = PullRequestIndexer(
            PullRequestSearchIndexPostgresAdapter(self.pool), HashEmbedder(1024)
        )
        return self.run(indexer.run())


class IssueCase:
    kind = "issue"

    def __init__(self, pool: AsyncConnectionPool, run: Runner) -> None:
        self.pool, self.run = pool, run
        self.projection = IssueProjectionPostgresAdapter(pool)

    def apply(self, **kwargs: Any) -> bool:
        snapshot = parse_issue_event(issue_payload(**kwargs))
        return self.run(self.projection.apply(snapshot))

    def index(self) -> int:
        indexer = IssueIndexer(IssueSearchIndexPostgresAdapter(self.pool), HashEmbedder(1024))
        return self.run(indexer.run())


@pytest.fixture(params=[PullRequestCase, IssueCase], ids=["pull_request", "issue"])
def case(
    request: pytest.FixtureRequest, pool: AsyncConnectionPool, run: Runner
) -> PullRequestCase | IssueCase:
    return request.param(pool, run)


def test_the_indexer_copies_the_state_and_the_labels_with_the_vector(
    case: PullRequestCase | IssueCase, pool: AsyncConnectionPool, run: Runner
) -> None:
    case.apply(state="closed", labels=["bug", "docs"], updated_at=T10)

    assert case.index() == 1

    state, label_count, _ = embedding(pool, run, case.kind)
    assert (state, label_count) == ("closed", 2)
    assert rows(pool, run, OUT_OF_SYNC) == []


def test_a_new_state_and_new_labels_reach_the_row_of_an_embedded_item(
    case: PullRequestCase | IssueCase, pool: AsyncConnectionPool, run: Runner
) -> None:
    case.apply(state="open", labels=["bug"], updated_at=T10)
    case.index()

    assert case.apply(state="closed", labels=["bug", "docs", "ci"], updated_at=T11) is True

    state, label_count, _ = embedding(pool, run, case.kind)
    assert (state, label_count) == ("closed", 3)
    assert rows(pool, run, OUT_OF_SYNC) == []

    case.apply(state="closed", labels=[], updated_at=T12)  # all the labels go
    assert embedding(pool, run, case.kind)[:2] == ("closed", 0)
    assert rows(pool, run, OUT_OF_SYNC) == []


def test_an_event_that_is_not_newer_does_not_undo_the_state(
    case: PullRequestCase | IssueCase, pool: AsyncConnectionPool, run: Runner
) -> None:
    case.apply(state="open", updated_at=T10)
    case.index()
    case.apply(state="closed", labels=["bug"], updated_at=T12)

    assert case.apply(state="open", labels=[], updated_at=T11) is False  # an old event

    assert embedding(pool, run, case.kind)[:2] == ("closed", 1)
    assert rows(pool, run, OUT_OF_SYNC) == []


def test_an_event_that_changes_neither_state_nor_labels_writes_no_new_row(
    case: PullRequestCase | IssueCase, pool: AsyncConnectionPool, run: Runner
) -> None:
    case.apply(state="open", labels=["bug"], updated_at=T10)
    case.index()
    version = embedding(pool, run, case.kind)[2]

    case.apply(state="open", labels=["bug"], updated_at=T11, title="Another title")

    assert embedding(pool, run, case.kind)[2] == version


def test_an_item_that_is_not_embedded_has_no_row(
    case: PullRequestCase | IssueCase, pool: AsyncConnectionPool, run: Runner
) -> None:
    case.apply(state="open", labels=["bug"], updated_at=T10)
    case.apply(state="closed", updated_at=T11)

    assert rows(pool, run, "SELECT 1 FROM item_embeddings") == []


def test_the_indexer_updates_the_row_when_the_text_changes(
    case: PullRequestCase | IssueCase, pool: AsyncConnectionPool, run: Runner
) -> None:
    case.apply(state="open", labels=["bug"], updated_at=T10, title="First")
    case.index()
    case.apply(state="closed", labels=["bug", "docs"], updated_at=T11, title="Second")

    assert case.index() == 1  # the new title needs a new vector

    assert embedding(pool, run, case.kind)[:2] == ("closed", 2)
    assert rows(pool, run, OUT_OF_SYNC) == []


def test_a_fresh_database_has_the_columns_and_the_three_indexes(
    pool: AsyncConnectionPool, run: Runner
) -> None:
    indexes = rows(pool, run, "SELECT indexdef FROM pg_indexes WHERE tablename = 'item_embeddings'")
    text = " ".join(definition for (definition,) in indexes)

    assert "USING hnsw (embedding vector_cosine_ops)" in text
    assert "USING gin (label_ids)" in text
    assert "(repository_id, kind)" in text
    options = rows(pool, run, "SELECT reloptions FROM pg_class WHERE relname = 'item_embeddings'")
    assert options == [(["fillfactor=80"],)]
