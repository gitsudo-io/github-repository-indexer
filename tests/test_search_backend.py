"""The contract of `SearchBackend`: the same tests run on the fake and on Postgres."""

import asyncio
from collections.abc import Awaitable, Callable, Generator, Sequence
from typing import Any

import pytest
from fakes import HashEmbedder, InMemorySearchBackend, SearchDocument
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg import sql
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.pull_request_search_index_postgres_adapter import vector_literal
from indexer.adapters.outbound.search_backend_postgres_adapter import SearchBackendPostgresAdapter
from indexer.domain.search import ItemKind, SearchFilters, SearchHit, SearchMode
from indexer.ports.search_backend import SearchBackend

EMBEDDER = HashEmbedder(1024)


def doc(
    id_: int,
    title: str,
    body: str | None = None,
    *,
    state: str = "open",
    repository: str = "gitsudo-io/indexer",
    labels: tuple[str, ...] = (),
    embedded: bool = True,
    kind: ItemKind = ItemKind.PULL_REQUEST,
    number: int | None = None,
) -> SearchDocument:
    vector = None
    if embedded:
        vector = asyncio.run(EMBEDDER.embed_documents([f"{title}\n\n{body}" if body else title]))[0]
    number = id_ if number is None else number
    return SearchDocument(id_, number, title, body, state, repository, labels, vector, kind)


class Harness:
    """A backend that the tests fill with documents. A subclass knows how to fill its backend."""

    backend: SearchBackend

    def load(self, documents: Sequence[SearchDocument]) -> None:
        raise NotImplementedError

    def search(
        self,
        query: str,
        *,
        mode: SearchMode = SearchMode.HYBRID,
        filters: SearchFilters = SearchFilters(),  # noqa: B008
        limit: int = 10,
    ) -> list[SearchHit]:
        [vector] = asyncio.run(EMBEDDER.embed_queries([query]))
        return asyncio.run(self._search(query, vector, mode, filters, limit))

    async def _search(
        self,
        query: str,
        vector: Sequence[float],
        mode: SearchMode,
        filters: SearchFilters,
        limit: int,
    ) -> list[SearchHit]:
        return await self.backend.search(query, vector, mode=mode, filters=filters, limit=limit)

    def similar(
        self,
        pull_request_id: int,
        *,
        filters: SearchFilters = SearchFilters(),  # noqa: B008
        limit: int = 10,
    ) -> list[SearchHit]:
        return asyncio.run(
            self._call(
                lambda b: b.similar(
                    ItemKind.PULL_REQUEST, pull_request_id, filters=filters, limit=limit
                )
            )
        )

    def get(self, repository: str, number: int) -> SearchHit | None:
        return asyncio.run(self._call(lambda b: b.get(repository, number)))

    async def _call(self, call: Callable[[SearchBackend], Awaitable[Any]]) -> Any:
        return await call(self.backend)


class MemoryHarness(Harness):
    def __init__(self) -> None:
        self.backend = InMemorySearchBackend()

    def load(self, documents: Sequence[SearchDocument]) -> None:
        self.backend.documents = list(documents)  # pyright: ignore[reportAttributeAccessIssue]


class PostgresHarness(Harness):
    """An async pool belongs to the event loop that opened it, so each call makes its own."""

    def __init__(self, url: str) -> None:
        self.url = url

    def load(self, documents: Sequence[SearchDocument]) -> None:
        asyncio.run(self._load(documents))

    async def _search(
        self,
        query: str,
        vector: Sequence[float],
        mode: SearchMode,
        filters: SearchFilters,
        limit: int,
    ) -> list[SearchHit]:
        pool: AsyncConnectionPool = AsyncConnectionPool(self.url, open=False)
        async with pool:
            await pool.open()
            backend = SearchBackendPostgresAdapter(pool)
            return await backend.search(query, vector, mode=mode, filters=filters, limit=limit)

    async def _call(self, call: Callable[[SearchBackend], Awaitable[Any]]) -> Any:
        pool: AsyncConnectionPool = AsyncConnectionPool(self.url, open=False)
        async with pool:
            await pool.open()
            return await call(SearchBackendPostgresAdapter(pool))

    async def _load(self, documents: Sequence[SearchDocument]) -> None:
        pool: AsyncConnectionPool = AsyncConnectionPool(self.url, open=False)
        async with pool:
            await pool.open()
            async with pool.connection() as connection:
                await self._insert(connection, documents)

    async def _insert(self, connection: Any, documents: Sequence[SearchDocument]) -> None:
        owners = {d.repository.split("/")[0] for d in documents}
        repositories = {d.repository for d in documents}
        labels = {(d.repository, name) for d in documents for name in d.labels}
        owner_ids = {name: i for i, name in enumerate(sorted(owners), start=1)}
        repository_ids = {name: 10 + i for i, name in enumerate(sorted(repositories))}
        # A label belongs to one repository, so two repositories have two labels of one name.
        label_ids = {label: 100 + i for i, label in enumerate(sorted(labels))}
        for name, id_ in owner_ids.items():
            await connection.execute(
                "INSERT INTO repository_owners VALUES (%s, %s, 'Organization', now())",
                (id_, name),
            )
        for name, id_ in repository_ids.items():
            owner, short = name.split("/")
            await connection.execute(
                "INSERT INTO repositories VALUES (%s, %s, %s, NULL, 'public', now())",
                (id_, owner_ids[owner], short),
            )
        for (repository, name), id_ in label_ids.items():
            await connection.execute(
                "INSERT INTO labels VALUES (%s, %s, %s, 'ffffff', NULL, now())",
                (id_, repository_ids[repository], name),
            )
        for d in documents:
            row = (d.id, repository_ids[d.repository], d.number, d.title, d.body, d.state)
            if d.kind == ItemKind.ISSUE:
                await connection.execute(
                    "INSERT INTO issues (id, repository_id, number, title, body, state,"
                    " created_at, updated_at, html_url)"
                    " VALUES (%s, %s, %s, %s, %s, %s, now(), now(), 'x')",
                    row,
                )
                labels_table, search_table, column = "issue_labels", "issue_search", "issue_id"
            else:
                await connection.execute(
                    "INSERT INTO pull_requests VALUES (%s, %s, %s, %s, %s, %s, now(), now())", row
                )
                labels_table = "pull_request_labels"
                search_table, column = "pull_request_search", "pull_request_id"
            for name in d.labels:
                await connection.execute(
                    sql.SQL("INSERT INTO {} VALUES (%s, %s)").format(sql.Identifier(labels_table)),
                    (d.id, label_ids[d.repository, name]),
                )
            if d.vector is not None:
                await connection.execute(
                    sql.SQL("INSERT INTO {} ({}, content_hash) VALUES (%s, 'x')").format(
                        sql.Identifier(search_table), sql.Identifier(column)
                    ),
                    (d.id,),
                )
                await connection.execute(
                    "INSERT INTO item_embeddings"
                    " (kind, id, repository_id, state, label_ids, embedding)"
                    " VALUES (%s, %s, %s, %s, %s::bigint[], %s::vector)",
                    (
                        d.kind.value,
                        d.id,
                        repository_ids[d.repository],
                        d.state,
                        sorted(label_ids[d.repository, name] for name in d.labels),
                        vector_literal(d.vector),
                    ),
                )


@pytest.fixture(params=["memory", pytest.param("postgres", marks=needs_postgres)])
def harness(request: pytest.FixtureRequest) -> Generator[Harness]:
    if request.param == "memory":
        yield MemoryHarness()
        return
    with fresh_database() as url:
        apply_migrations(url)
        yield PostgresHarness(url)


def ids(hits: list[SearchHit]) -> list[int]:
    return [hit.id for hit in hits]


def test_lexical_search_finds_the_pull_requests_that_have_the_word(harness: Harness) -> None:
    harness.load([doc(1, "Add a webhook", "Saves it"), doc(2, "Fix the cache", "Clears it")])

    assert ids(harness.search("webhook", mode=SearchMode.LEXICAL)) == [1]
    assert harness.search("nothing", mode=SearchMode.LEXICAL) == []


def test_a_word_in_the_title_ranks_above_the_same_word_in_the_body(harness: Harness) -> None:
    harness.load([doc(1, "Tidy the code", "The cache is cleared"), doc(2, "Clear the cache")])

    assert ids(harness.search("cache", mode=SearchMode.LEXICAL)) == [2, 1]


def test_a_query_of_stop_words_finds_nothing_lexically(harness: Harness) -> None:
    harness.load([doc(1, "Add a webhook")])

    assert harness.search("the", mode=SearchMode.LEXICAL) == []


def test_dense_search_ranks_the_closest_text_first(harness: Harness) -> None:
    harness.load(
        [
            doc(1, "Add retry logic to the webhook handler"),
            doc(2, "Update the build image"),
            doc(3, "Retry the webhook handler"),
        ]
    )

    hits = harness.search("retry the webhook handler", mode=SearchMode.DENSE)

    assert ids(hits)[0] == 3
    assert len(hits) == 3
    assert hits[0].score >= hits[1].score >= hits[2].score


def test_a_pull_request_without_an_embedding_is_found_only_by_words(harness: Harness) -> None:
    harness.load([doc(1, "Add a webhook", embedded=False), doc(2, "Fix the cache")])

    assert ids(harness.search("webhook", mode=SearchMode.LEXICAL)) == [1]
    assert 1 not in ids(harness.search("webhook", mode=SearchMode.DENSE))
    assert 1 in ids(harness.search("webhook", mode=SearchMode.HYBRID))


def test_hybrid_search_puts_a_pull_request_that_both_parts_find_first(harness: Harness) -> None:
    harness.load(
        [
            doc(1, "Cache the webhook secret"),
            doc(2, "Add a webhook", "Saves it"),
            doc(3, "Update the build image"),
        ]
    )

    hits = harness.search("cache the webhook secret")

    assert ids(hits)[0] == 1
    assert len(set(ids(hits))) == len(hits)  # each pull request is there once


def test_a_hit_has_its_data_and_a_link(harness: Harness) -> None:
    harness.load([doc(7, "Add a webhook", "It saves each delivery", state="closed")])

    [hit] = harness.search("webhook", mode=SearchMode.LEXICAL)

    assert (hit.id, hit.number, hit.title, hit.state) == (
        7,
        7,
        "Add a webhook",
        "closed",
    )
    assert hit.repository == "gitsudo-io/indexer"
    assert hit.url == "https://github.com/gitsudo-io/indexer/pull/7"
    assert hit.score > 0
    assert "saves" in hit.snippet.lower()


@pytest.mark.parametrize("mode", list(SearchMode))
def test_the_filters_apply_in_every_mode(harness: Harness, mode: SearchMode) -> None:
    harness.load(
        [
            doc(1, "Fix the webhook", state="open", labels=("bug",)),
            doc(2, "Fix the webhook again", state="closed", labels=("bug", "docs")),
            doc(3, "Fix the webhook", repository="gitsudo-io/other", labels=("bug",)),
        ]
    )

    def found(**filters: Any) -> list[int]:
        return sorted(
            ids(harness.search("fix the webhook", mode=mode, filters=SearchFilters(**filters)))
        )

    assert found() == [1, 2, 3]
    assert found(state="closed") == [2]
    assert found(repository="gitsudo-io/other") == [3]
    assert found(labels=("bug",)) == [1, 2, 3]
    assert found(labels=("bug", "docs")) == [2]  # all the labels
    assert found(labels=("missing",)) == []
    assert found(state="open", repository="gitsudo-io/indexer") == [1]


def test_the_limit_cuts_the_results(harness: Harness) -> None:
    harness.load([doc(i, f"Fix the webhook {i}") for i in range(1, 6)])

    assert len(harness.search("fix webhook", limit=3)) == 3


def test_an_empty_database_finds_nothing(harness: Harness) -> None:
    harness.load([])

    assert harness.search("anything") == []


def test_dense_and_hybrid_need_the_vector() -> None:
    backend: Callable[..., Any] = InMemorySearchBackend().search

    for mode in (SearchMode.DENSE, SearchMode.HYBRID):
        with pytest.raises(ValueError, match="vector"):
            asyncio.run(backend("x", None, mode=mode, filters=SearchFilters(), limit=1))


def test_get_gives_the_pull_request_with_its_body(harness: Harness) -> None:
    harness.load([doc(1, "Add a webhook", "It saves each delivery")])

    hit = harness.get("gitsudo-io/indexer", 1)

    assert hit is not None
    assert (hit.id, hit.title, hit.body) == (
        1,
        "Add a webhook",
        "It saves each delivery",
    )
    assert harness.get("gitsudo-io/indexer", 2) is None
    assert harness.get("gitsudo-io/other", 1) is None


def test_get_by_id_gives_the_same_pull_request_as_get(harness: Harness) -> None:
    harness.load([doc(1, "Add a webhook", "It saves each delivery")])

    by_id = asyncio.run(harness._call(lambda b: b.get_by_id(ItemKind.PULL_REQUEST, 1)))

    assert by_id == harness.get("gitsudo-io/indexer", 1)
    assert asyncio.run(harness._call(lambda b: b.get_by_id(ItemKind.PULL_REQUEST, 99))) is None


def test_similar_ranks_the_most_like_pull_request_first_and_never_gives_the_source(
    harness: Harness,
) -> None:
    harness.load(
        [
            doc(1, "Retry the webhook handler", "Retries when the save fails"),
            doc(2, "Update the build image"),
            doc(3, "Add retry logic to the webhook handler", "Retries when the save fails"),
        ]
    )

    hits = harness.similar(1)

    assert ids(hits)[0] == 3
    assert 1 not in ids(hits)
    assert len(set(ids(hits))) == len(hits)


def test_similar_finds_by_words_when_the_source_has_no_embedding(harness: Harness) -> None:
    harness.load(
        [
            doc(1, "Retry webhook handler", embedded=False),
            doc(2, "Update build image"),
            doc(3, "Webhook handler retry", embedded=False),
        ]
    )

    assert ids(harness.similar(1)) == [3]


def test_similar_applies_the_filters_and_the_limit(harness: Harness) -> None:
    harness.load(
        [
            doc(1, "Fix the webhook"),
            doc(2, "Fix the webhook again", state="closed"),
            doc(3, "Fix the webhook", repository="gitsudo-io/other"),
            doc(4, "Fix the webhook once more"),
        ]
    )

    assert sorted(ids(harness.similar(1))) == [2, 3, 4]
    assert ids(harness.similar(1, filters=SearchFilters(state="closed"))) == [2]
    assert ids(harness.similar(1, filters=SearchFilters(repository="gitsudo-io/other"))) == [3]
    assert len(harness.similar(1, limit=2)) == 2


def test_similar_of_an_unknown_pull_request_finds_nothing(harness: Harness) -> None:
    harness.load([doc(1, "Fix the webhook")])

    assert harness.similar(99) == []


def test_the_snippet_of_a_similar_pull_request_is_the_start_of_its_body(harness: Harness) -> None:
    template = " Checklist: tests pass, documentation updated." * 10
    harness.load(
        [
            doc(1, "Retry the webhook handler", "Retries when the save fails." + template),
            doc(2, "Retry webhook handler", "It retries the save of a webhook." + template),
        ]
    )

    [hit] = harness.similar(1)

    assert hit.snippet.startswith("It retries the save of a webhook.")
    assert len(hit.snippet) <= 200


def mixed() -> list[SearchDocument]:
    """A pull request and an issue with the same ID, and one more of each."""
    return [
        doc(1, "Fix the webhook retry", labels=("bug",), number=10),
        doc(1, "The webhook retry fails", labels=("bug",), number=11, kind=ItemKind.ISSUE),
        doc(2, "Update the build image", number=12),
        doc(3, "Webhook retry is slow", state="closed", number=13, kind=ItemKind.ISSUE),
    ]


def keys(hits: list[SearchHit]) -> list[tuple[str, int]]:
    return sorted((hit.kind.value, hit.id) for hit in hits)


@pytest.mark.parametrize("mode", list(SearchMode))
def test_search_covers_both_kinds_and_filters_by_kind(harness: Harness, mode: SearchMode) -> None:
    harness.load(mixed())

    def found(**filters: Any) -> list[tuple[str, int]]:
        return keys(harness.search("webhook retry", mode=mode, filters=SearchFilters(**filters)))

    both = [("issue", 1), ("issue", 3), ("pull_request", 1)]
    assert [key for key in found() if key != ("pull_request", 2)] == both
    assert found(kind=ItemKind.ISSUE) == [("issue", 1), ("issue", 3)]
    assert ("issue", 1) not in found(kind=ItemKind.PULL_REQUEST)
    assert found(labels=("bug",)) == [("issue", 1), ("pull_request", 1)]
    assert found(kind=ItemKind.ISSUE, state="closed") == [("issue", 3)]


def test_a_number_finds_an_issue_or_a_pull_request(harness: Harness) -> None:
    harness.load(mixed())

    issue = harness.get("gitsudo-io/indexer", 11)
    pull_request = harness.get("gitsudo-io/indexer", 10)

    assert issue is not None and pull_request is not None
    assert (issue.kind, issue.id) == (ItemKind.ISSUE, 1)
    assert issue.url == "https://github.com/gitsudo-io/indexer/issues/11"
    assert (pull_request.kind, pull_request.id) == (ItemKind.PULL_REQUEST, 1)
    assert pull_request.url == "https://github.com/gitsudo-io/indexer/pull/10"


def test_similar_gives_both_kinds_and_never_the_source(harness: Harness) -> None:
    harness.load(mixed())

    def similar(filters: SearchFilters = SearchFilters()) -> list[SearchHit]:  # noqa: B008
        return asyncio.run(
            harness._call(lambda b: b.similar(ItemKind.ISSUE, 1, filters=filters, limit=10))
        )

    assert ("issue", 1) not in keys(similar())
    assert ("pull_request", 1) in keys(similar())  # the same ID, another kind
    assert keys(similar(SearchFilters(kind=ItemKind.ISSUE))) == [("issue", 3)]
