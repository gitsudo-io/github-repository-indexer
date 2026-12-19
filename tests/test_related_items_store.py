"""The contract of `RelatedItemsStore`: the same tests run on the fake and on Postgres."""

import asyncio
from collections.abc import Awaitable, Callable, Generator, Sequence
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from fakes import InMemoryRelatedItemsStore, SearchDocument
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg import sql
from psycopg_pool import AsyncConnectionPool
from test_search_backend import PostgresHarness, doc

from indexer.adapters.outbound.pull_request_search_index_postgres_adapter import (
    PullRequestSearchIndexPostgresAdapter,
)
from indexer.adapters.outbound.related_items_store_postgres_adapter import (
    RelatedItemsStorePostgresAdapter,
)
from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.domain.search import ItemKind, SearchHit
from indexer.ports.related_items_store import PendingSelection, RelatedItemsStore, StoredRelated

PR = ItemKind.PULL_REQUEST
ISSUE = ItemKind.ISSUE


def hit(id_: int, score: float = 0.5, rerank: float | None = 0.9) -> SearchHit:
    return SearchHit(
        id_,
        ItemKind.PULL_REQUEST,
        id_,
        f"Title {id_}",
        "open",
        "gitsudo-io/indexer",
        score,
        "",
        "",
        rerank,
    )


class Harness:
    """A store that the tests fill with pull requests. This one is the fake."""

    def __init__(self) -> None:
        self.store: RelatedItemsStore = InMemoryRelatedItemsStore()

    def load(self, documents: Sequence[SearchDocument]) -> None:
        self.store.indexed = {d.key for d in documents}  # pyright: ignore[reportAttributeAccessIssue]

    def call(self, call: Callable[[RelatedItemsStore], Awaitable[Any]]) -> Any:
        return asyncio.run(call(self.store))

    def get(self, id_: int) -> StoredRelated | None:
        return self.call(lambda s: s.get(ItemKind.PULL_REQUEST, id_))

    def save(self, id_: int, content_hash: str, hits: Sequence[SearchHit]) -> None:
        self.call(lambda s: s.save(ItemKind.PULL_REQUEST, id_, content_hash, hits))


class PostgresStoreHarness(Harness):
    def __init__(self, url: str) -> None:
        self.url = url
        self._documents = PostgresHarness(url)

    def load(self, documents: Sequence[SearchDocument]) -> None:
        self._documents.load(documents)

    def call(self, call: Callable[[RelatedItemsStore], Awaitable[Any]]) -> Any:
        async def run() -> Any:
            pool: AsyncConnectionPool = AsyncConnectionPool(self.url, open=False)
            async with pool:
                await pool.open()
                return await call(RelatedItemsStorePostgresAdapter(pool))

        return asyncio.run(run())


@pytest.fixture(params=["memory", pytest.param("postgres", marks=needs_postgres)])
def harness(request: pytest.FixtureRequest) -> Generator[Harness]:
    if request.param == "memory":
        yield Harness()
        return
    with fresh_database() as url:
        apply_migrations(url)
        yield PostgresStoreHarness(url)


def three(harness: Harness) -> None:
    harness.load([doc(1, "One"), doc(2, "Two"), doc(3, "Three")])


def test_nothing_is_stored_before_the_first_save(harness: Harness) -> None:
    three(harness)

    assert harness.get(1) is None


def test_a_saved_list_comes_back_in_rank_order_with_the_hash(harness: Harness) -> None:
    three(harness)

    harness.save(1, "h1", [hit(3, 0.4, 0.9), hit(2, 0.6, 0.1)])
    stored = harness.get(1)

    assert stored is not None
    assert stored.content_hash == "h1"
    assert [h.id for h in stored.hits] == [3, 2]
    assert [h.rerank_score for h in stored.hits] == [0.9, 0.1]
    assert stored.computed_at is not None


def test_an_empty_list_is_a_computed_list(harness: Harness) -> None:
    three(harness)

    harness.save(1, "h1", [])
    stored = harness.get(1)

    assert stored is not None and stored.hits == []


def test_a_second_save_replaces_the_list(harness: Harness) -> None:
    three(harness)

    harness.save(1, "h1", [hit(2), hit(3)])
    harness.save(1, "h2", [hit(3)])
    stored = harness.get(1)

    assert stored is not None
    assert (stored.content_hash, [h.id for h in stored.hits]) == ("h2", [3])


def test_a_list_without_a_rerank_score_keeps_none(harness: Harness) -> None:
    three(harness)

    harness.save(1, "h1", [hit(2, rerank=None)])

    stored = harness.get(1)
    assert stored is not None and stored.hits[0].rerank_score is None


def test_a_pull_request_that_is_not_indexed_cannot_have_a_list(harness: Harness) -> None:
    three(harness)

    with pytest.raises(LookupError):
        harness.save(99, "h", [])


@needs_postgres
class TestPostgres:
    """What only the database does."""

    @pytest.fixture
    def pg(self) -> Generator[PostgresStoreHarness]:
        with fresh_database() as url:
            apply_migrations(url)
            harness = PostgresStoreHarness(url)
            harness.load([doc(1, "Retry the webhook", "Body"), doc(2, "Fix the cache", "Body")])
            yield harness

    def test_the_state_and_the_title_are_read_when_the_list_is_read(
        self, pg: PostgresStoreHarness
    ) -> None:
        pg.save(1, "h1", [hit(2)])
        with psycopg.connect(pg.url, autocommit=True) as conn:
            conn.execute("UPDATE pull_requests SET state = 'closed', title = 'New' WHERE id = 2")

        stored = pg.get(1)

        assert stored is not None
        assert (stored.hits[0].state, stored.hits[0].title) == ("closed", "New")
        assert stored.hits[0].repository == "gitsudo-io/indexer"

    def test_saving_the_embedding_again_does_not_reset_the_related_columns(
        self, pg: PostgresStoreHarness
    ) -> None:
        pg.save(1, "h1", [hit(2)])
        item = IndexablePullRequest(1, "Retry the webhook", "Body")
        url = pg.url

        async def save_embedding() -> None:
            pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
            async with pool:
                await pool.open()
                await PullRequestSearchIndexPostgresAdapter(pool).save([item], [[0.5] * 1024])

        asyncio.run(save_embedding())

        stored = pg.get(1)
        assert stored is not None and stored.content_hash == "h1"

    def test_deleting_the_search_row_deletes_the_list(self, pg: PostgresStoreHarness) -> None:
        pg.save(1, "h1", [hit(2)])
        with psycopg.connect(pg.url, autocommit=True) as conn:
            conn.execute("DELETE FROM pull_request_search WHERE pull_request_id = 1")

        assert pg.get(1) is None

    def test_pending_gives_the_pull_requests_with_no_list_or_an_old_one(
        self, pg: PostgresStoreHarness
    ) -> None:
        current = IndexablePullRequest(1, "Retry the webhook", "Body").content_hash
        assert pg.call(lambda s: s.pending(10)) == [
            (ItemKind.PULL_REQUEST, 1),
            (ItemKind.PULL_REQUEST, 2),
        ]

        pg.save(1, current, [])
        assert pg.call(lambda s: s.pending(10)) == [(ItemKind.PULL_REQUEST, 2)]

        pg.save(1, "an old hash", [])
        assert pg.call(lambda s: s.pending(10)) == [
            (ItemKind.PULL_REQUEST, 1),
            (ItemKind.PULL_REQUEST, 2),
        ]
        assert pg.call(lambda s: s.pending(1)) == [(ItemKind.PULL_REQUEST, 1)]

    def test_clear_deletes_all_the_lists(self, pg: PostgresStoreHarness) -> None:
        pg.save(1, "h1", [hit(2)])
        pg.save(2, "h2", [hit(1)])

        pg.call(lambda s: s.clear())

        assert pg.get(1) is None and pg.get(2) is None


def test_a_list_has_both_kinds_and_an_issue_can_have_one(harness: Harness) -> None:
    harness.load([doc(1, "One"), doc(1, "Issue one", kind=ISSUE, number=2)])
    issue_hit = SearchHit(1, ISSUE, 2, "Issue one", "open", "gitsudo-io/indexer", 0.5, "")

    harness.call(lambda s: s.save(ISSUE, 1, "h1", [hit(1), issue_hit]))
    harness.call(lambda s: s.save(PR, 1, "h2", [issue_hit]))

    for_issue = harness.call(lambda s: s.get(ISSUE, 1))
    for_pull_request = harness.call(lambda s: s.get(PR, 1))
    assert [(h.kind, h.id) for h in for_issue.hits] == [(PR, 1), (ISSUE, 1)]
    assert [(h.kind, h.id) for h in for_pull_request.hits] == [(ISSUE, 1)]
    assert for_pull_request.content_hash == "h2"


@needs_postgres
def test_a_deleted_target_drops_out_and_pending_covers_issues() -> None:
    with fresh_database() as url:
        apply_migrations(url)
        harness = PostgresStoreHarness(url)
        harness.load([doc(1, "One", "Body"), doc(1, "Two", "Body", kind=ISSUE, number=2)])
        assert harness.call(lambda s: s.pending(10)) == [(ISSUE, 1), (PR, 1)]
        current = IndexablePullRequest(1, "Two", "Body").content_hash
        harness.call(lambda s: s.save(ISSUE, 1, current, [hit(1)]))
        assert harness.call(lambda s: s.pending(10)) == [(PR, 1)]

        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("DELETE FROM pull_request_search")
            conn.execute("DELETE FROM pull_requests")

        assert harness.call(lambda s: s.get(ISSUE, 1)).hits == []


def day(number: int) -> datetime:
    return datetime(2026, 1, number, 12, tzinfo=UTC)


def pending_by_time(url: str) -> PostgresStoreHarness:
    """Five items: the days are the days of January 2026, and the issue is the fourth."""
    harness = PostgresStoreHarness(url)
    harness.load(
        [
            doc(1, "One", "Body"),
            doc(2, "Two", "Body"),
            doc(3, "Three", "Body", repository="gitsudo-io/other"),
            doc(1, "Four", "Body", kind=ISSUE, number=4),
            doc(4, "Five", "Body"),
        ]
    )
    with psycopg.connect(url, autocommit=True) as conn:
        for table, id_, number in [
            ("pull_requests", 1, 1),
            ("pull_requests", 2, 2),
            ("pull_requests", 3, 3),
            ("issues", 1, 4),
            ("pull_requests", 4, 5),
        ]:
            conn.execute(
                sql.SQL("UPDATE {} SET created_at = %s WHERE id = %s").format(
                    sql.Identifier(table)
                ),
                (day(number), id_),
            )
    return harness


@needs_postgres
@pytest.mark.parametrize(
    ("selection", "limit", "expected"),
    [
        (PendingSelection(), 10, [(PR, 1), (PR, 2), (PR, 3), (ISSUE, 1), (PR, 4)]),
        (
            PendingSelection(direction="backward"),
            10,
            [(PR, 4), (ISSUE, 1), (PR, 3), (PR, 2), (PR, 1)],
        ),
        (PendingSelection(), 2, [(PR, 1), (PR, 2)]),
        (PendingSelection(direction="backward"), 2, [(PR, 4), (ISSUE, 1)]),
        (
            PendingSelection(repository="gitsudo-io/indexer"),
            10,
            [(PR, 1), (PR, 2), (ISSUE, 1), (PR, 4)],
        ),
        (PendingSelection(repository="gitsudo-io/other"), 10, [(PR, 3)]),
        # The bounds are not included: day 2 and day 4 are the days of two items.
        (PendingSelection(after=day(2)), 10, [(PR, 3), (ISSUE, 1), (PR, 4)]),
        (PendingSelection(before=day(4)), 10, [(PR, 1), (PR, 2), (PR, 3)]),
        (PendingSelection(after=day(2), before=day(4)), 10, [(PR, 3)]),
        (PendingSelection(first=2), 10, [(PR, 1), (PR, 2)]),
        (PendingSelection(last=2), 10, [(ISSUE, 1), (PR, 4)]),
        (PendingSelection(first=2, direction="backward"), 10, [(PR, 2), (PR, 1)]),
        (PendingSelection(last=2, direction="backward"), 10, [(PR, 4), (ISSUE, 1)]),
        (PendingSelection(first=2, after=day(1)), 10, [(PR, 2), (PR, 3)]),
        (PendingSelection(last=2, before=day(5)), 10, [(PR, 3), (ISSUE, 1)]),
        (
            PendingSelection(last=2, repository="gitsudo-io/indexer", direction="backward"),
            10,
            [(PR, 4), (ISSUE, 1)],
        ),
        # Only the listed items, in the order of their time. An item that is not listed waits.
        (PendingSelection(items=((PR, 4), (PR, 1))), 10, [(PR, 1), (PR, 4)]),
        (PendingSelection(items=((ISSUE, 1),)), 10, [(ISSUE, 1)]),
        # The two kinds have separate ID spaces: (issue, 3) is not (pull_request, 3).
        (PendingSelection(items=((ISSUE, 3),)), 10, []),
        (PendingSelection(items=((PR, 99),)), 10, []),
        (
            PendingSelection(items=((PR, 1), (PR, 3), (PR, 4)), repository="gitsudo-io/indexer"),
            10,
            [(PR, 1), (PR, 4)],
        ),
        (
            PendingSelection(items=((PR, 1), (PR, 2), (PR, 4)), last=2, direction="backward"),
            10,
            [(PR, 4), (PR, 2)],
        ),
        # With force, an item that has a current list is given too (here, none has one yet).
        (PendingSelection(force=True), 10, [(PR, 1), (PR, 2), (PR, 3), (ISSUE, 1), (PR, 4)]),
        # The limit of the call still counts.
        (PendingSelection(last=3), 1, [(PR, 4)]),
        (PendingSelection(first=1), 5, [(PR, 1)]),
    ],
)
def test_pending_follows_the_selection(
    selection: PendingSelection, limit: int, expected: list[tuple[ItemKind, int]]
) -> None:
    with fresh_database() as url:
        apply_migrations(url)
        harness = pending_by_time(url)

        assert harness.call(lambda s: s.pending(limit, selection)) == expected


@needs_postgres
def test_pending_leaves_out_an_item_with_a_current_list_and_raises_for_an_unknown_repository() -> (
    None
):
    with fresh_database() as url:
        apply_migrations(url)
        harness = pending_by_time(url)
        current = IndexablePullRequest(2, "Two", "Body").content_hash
        harness.call(lambda s: s.save(PR, 2, current, []))

        assert harness.call(lambda s: s.pending(10, PendingSelection(first=2))) == [
            (PR, 1),
            (PR, 3),
        ]
        # With force, it is given again, and the other limits still apply.
        assert harness.call(lambda s: s.pending(10, PendingSelection(force=True, first=2))) == [
            (PR, 1),
            (PR, 2),
        ]
        assert harness.call(
            lambda s: s.pending(10, PendingSelection(force=True, items=((PR, 2),)))
        ) == [(PR, 2)]
        # A listed item that has a current list is not given again.
        assert harness.call(
            lambda s: s.pending(10, PendingSelection(items=((PR, 1), (PR, 2))))
        ) == [(PR, 1)]
        with pytest.raises(LookupError, match="gitsudo-io/nothing"):
            harness.call(lambda s: s.pending(10, PendingSelection(repository="gitsudo-io/nothing")))


def test_a_selection_must_make_sense() -> None:
    with pytest.raises(ValueError, match="first and last"):
        PendingSelection(first=1, last=1)
    with pytest.raises(ValueError, match="1 or more"):
        PendingSelection(last=0)
    with pytest.raises(ValueError, match="more than once"):
        PendingSelection(items=((PR, 1), (PR, 1)))
    with pytest.raises(ValueError, match="earlier"):
        PendingSelection(after=day(3), before=day(3))
    with pytest.raises(ValueError, match="forward or backward"):
        PendingSelection(direction="sideways")  # pyright: ignore[reportArgumentType]
