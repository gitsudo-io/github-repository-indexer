"""Tests of the search table and its adapter, with a fresh database (needs the compose Postgres).

The Postgres must have the `vector` extension (the image `pgvector/pgvector`).
"""

import asyncio
from collections.abc import Generator

import psycopg
import pytest
from fakes import HashEmbedder
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.pull_request_search_index_postgres_adapter import (
    PullRequestSearchIndexPostgresAdapter,
)
from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.services.pull_request_indexer import PullRequestIndexer

pytestmark = needs_postgres


@pytest.fixture
def url() -> Generator[str]:
    with fresh_database() as database_url:
        apply_migrations(database_url)
        with psycopg.connect(database_url, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO repository_owners VALUES (1, 'gitsudo-io', 'Organization', now())"
            )
            conn.execute(
                "INSERT INTO repositories VALUES (10, 1, 'indexer', NULL, 'public', now())"
            )
        yield database_url


def add_pull_request(url: str, id_: int, title: str, body: str | None) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO pull_requests VALUES (%s, 10, %s, %s, %s, 'open', now(), now())"
            " ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, body = EXCLUDED.body",
            (id_, id_, title, body),
        )


async def run_indexer(url: str) -> int:
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        return await PullRequestIndexer(
            PullRequestSearchIndexPostgresAdapter(pool), HashEmbedder(1024)
        ).run(batch_size=2)


def test_the_indexer_saves_a_vector_of_1024_numbers(url: str) -> None:
    add_pull_request(url, 1, "Fix the login bug", "The OAuth token is stale.")
    add_pull_request(url, 2, "Add dark mode", None)
    add_pull_request(url, 3, "Update the docs", "")
    assert asyncio.run(run_indexer(url)) == 3
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "SELECT s.pull_request_id, vector_dims(e.embedding), s.content_hash"
            " FROM pull_request_search s"
            " JOIN item_embeddings e ON e.kind = 'pull_request' AND e.id = s.pull_request_id"
            " ORDER BY 1"
        ).fetchall()
    assert [(id_, dims) for id_, dims, _ in rows] == [(1, 1024), (2, 1024), (3, 1024)]
    assert all(len(hash_) == 64 for _, _, hash_ in rows)


def test_a_second_run_does_nothing_and_an_edit_is_indexed_again(url: str) -> None:
    add_pull_request(url, 1, "Fix the login bug", "Body")
    assert asyncio.run(run_indexer(url)) == 1
    assert asyncio.run(run_indexer(url)) == 0
    add_pull_request(url, 1, "Fix the login bug", "A new body")
    assert asyncio.run(run_indexer(url)) == 1
    with psycopg.connect(url) as conn:
        hashes = conn.execute("SELECT content_hash FROM pull_request_search").fetchall()
    assert hashes == [(IndexablePullRequest(1, "Fix the login bug", "A new body").content_hash,)]


def test_a_word_in_the_title_ranks_above_the_same_word_in_the_body(url: str) -> None:
    add_pull_request(url, 1, "Improve the cache", "A change about the login page.")
    add_pull_request(url, 2, "Fix the login bug", "A change about the cache.")
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "SELECT id FROM pull_requests"
            " WHERE tsv @@ websearch_to_tsquery('english', 'login')"
            " ORDER BY ts_rank(tsv, websearch_to_tsquery('english', 'login')) DESC"
        ).fetchall()
    assert rows == [(2,), (1,)]


def test_the_nearest_vector_by_cosine_distance_is_the_same_text(url: str) -> None:
    add_pull_request(url, 1, "Fix the login bug", "The OAuth token is stale.")
    add_pull_request(url, 2, "Add dark mode", "Colors for the settings page.")
    asyncio.run(run_indexer(url))
    [query] = asyncio.run(HashEmbedder(1024).embed_queries(["login bug OAuth"]))
    literal = "[" + ",".join(str(x) for x in query) + "]"
    with psycopg.connect(url) as conn:
        nearest = conn.execute(
            "SELECT id FROM item_embeddings WHERE kind = 'pull_request'"
            " ORDER BY embedding <=> %s::vector LIMIT 1",
            (literal,),
        ).fetchone()
    assert nearest == (1,)


def test_the_sql_hash_is_the_same_as_the_python_hash(url: str) -> None:
    texts = [
        ("Title only", None),
        ("Empty body", ""),
        ("With body", "Line one\nLine two"),
        ("é ü", "ß"),
    ]
    for id_, (title, body) in enumerate(texts, start=1):
        add_pull_request(url, id_, title, body)
    asyncio.run(run_indexer(url))
    with psycopg.connect(url) as conn:
        saved = conn.execute("SELECT content_hash FROM pull_request_search ORDER BY 1").fetchall()
    expected = [IndexablePullRequest(i, t, b).content_hash for i, (t, b) in enumerate(texts, 1)]
    assert saved == [(h,) for h in sorted(expected)]
    assert asyncio.run(run_indexer(url)) == 0


def test_the_indexes_are_gin_and_hnsw_with_cosine_ops(url: str) -> None:
    with psycopg.connect(url) as conn:
        definitions = [
            row[0]
            for row in conn.execute(
                "SELECT indexdef FROM pg_indexes"
                " WHERE tablename IN ('pull_requests', 'item_embeddings')"
            )
        ]
    assert any("USING gin (tsv)" in d for d in definitions)
    assert any("USING hnsw (embedding vector_cosine_ops)" in d for d in definitions)


def test_a_pull_request_that_has_a_search_row_cannot_be_deleted_alone(url: str) -> None:
    add_pull_request(url, 1, "Fix the login bug", "Body")
    asyncio.run(run_indexer(url))
    with (
        psycopg.connect(url, autocommit=True) as conn,
        pytest.raises(psycopg.errors.ForeignKeyViolation),
    ):
        conn.execute("DELETE FROM pull_requests")


def test_a_rebuild_of_pull_requests_keeps_the_search_rows(url: str) -> None:
    add_pull_request(url, 1, "Fix the login bug", "Body")
    asyncio.run(run_indexer(url))
    with psycopg.connect(url) as conn, conn.transaction():
        conn.execute("SET CONSTRAINTS ALL DEFERRED")
        conn.execute("DELETE FROM pull_requests")
        conn.execute(
            "INSERT INTO pull_requests VALUES (1, 10, 1, 'Fix the login bug', 'Body', 'open',"
            " now(), now())"
        )
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT count(*) FROM pull_request_search").fetchone() == (1,)
    assert asyncio.run(run_indexer(url)) == 0


def test_stale_for_gives_only_the_asked_pull_requests_that_are_stale(url: str) -> None:
    add_pull_request(url, 1, "One", "a")
    add_pull_request(url, 2, "Two", "b")
    add_pull_request(url, 3, "Three", "c")

    async def stale(ids: list[int]) -> list[int]:
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
        async with pool:
            await pool.open()
            adapter = PullRequestSearchIndexPostgresAdapter(pool)
            return [item.pull_request_id for item in await adapter.stale_for(ids)]

    assert asyncio.run(stale([2, 3])) == [2, 3]
    assert asyncio.run(stale([])) == []
    asyncio.run(run_indexer(url))
    assert asyncio.run(stale([1, 2, 3])) == []
    add_pull_request(url, 2, "Two", "changed")
    assert asyncio.run(stale([1, 2, 3])) == [2]
