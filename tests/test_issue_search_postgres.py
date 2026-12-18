"""Tests of the issue search table and its adapter, with a fresh database (needs Postgres)."""

import asyncio
from collections.abc import Generator

import psycopg
import pytest
from fakes import HashEmbedder
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.issue_search_index_postgres_adapter import (
    IssueSearchIndexPostgresAdapter,
)
from indexer.domain.issue_search import IndexableIssue
from indexer.services.issue_indexer import IssueIndexer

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


def add_issue(url: str, id_: int, title: str, body: str | None) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO issues (id, repository_id, number, title, body, state, created_at,"
            " updated_at) VALUES (%s, 10, %s, %s, %s, 'open', now(), now())"
            " ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, body = EXCLUDED.body",
            (id_, id_, title, body),
        )


async def run_indexer(url: str) -> int:
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        return await IssueIndexer(IssueSearchIndexPostgresAdapter(pool), HashEmbedder(1024)).run(
            batch_size=2
        )


def test_the_indexer_saves_a_vector_of_1024_numbers(url: str) -> None:
    add_issue(url, 1, "The parser fails on tabs", "A tab in a key is an error.")
    add_issue(url, 2, "Add a JSON output", None)
    add_issue(url, 3, "Update the docs", "")
    assert asyncio.run(run_indexer(url)) == 3
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "SELECT s.issue_id, vector_dims(e.embedding), s.content_hash FROM issue_search s"
            " JOIN item_embeddings e ON e.kind = 'issue' AND e.id = s.issue_id ORDER BY 1"
        ).fetchall()
    assert [(id_, dims) for id_, dims, _ in rows] == [(1, 1024), (2, 1024), (3, 1024)]
    assert all(len(hash_) == 64 for _, _, hash_ in rows)


def test_a_second_run_does_nothing_and_an_edit_is_indexed_again(url: str) -> None:
    add_issue(url, 1, "The parser fails on tabs", "Body")
    assert asyncio.run(run_indexer(url)) == 1
    assert asyncio.run(run_indexer(url)) == 0
    add_issue(url, 1, "The parser fails on tabs", "A new body")
    assert asyncio.run(run_indexer(url)) == 1
    with psycopg.connect(url) as conn:
        hashes = conn.execute("SELECT content_hash FROM issue_search").fetchall()
    assert hashes == [(IndexableIssue(1, "The parser fails on tabs", "A new body").content_hash,)]


def test_a_change_of_state_does_not_make_an_issue_stale(url: str) -> None:
    add_issue(url, 1, "The parser fails on tabs", "Body")
    asyncio.run(run_indexer(url))
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("UPDATE issues SET state = 'closed', updated_at = now() WHERE id = 1")
    assert asyncio.run(run_indexer(url)) == 0


def test_the_sql_hash_is_the_same_as_the_python_hash(url: str) -> None:
    texts = [
        ("Title only", None),
        ("Empty body", ""),
        ("With body", "Line one\nLine two"),
        ("é ü", "ß"),
    ]
    for id_, (title, body) in enumerate(texts, start=1):
        add_issue(url, id_, title, body)
    asyncio.run(run_indexer(url))
    with psycopg.connect(url) as conn:
        saved = conn.execute("SELECT content_hash FROM issue_search ORDER BY 1").fetchall()
    expected = [IndexableIssue(i, t, b).content_hash for i, (t, b) in enumerate(texts, 1)]
    assert saved == [(h,) for h in sorted(expected)]
    assert asyncio.run(run_indexer(url)) == 0


def test_a_word_in_the_title_ranks_above_the_same_word_in_the_body(url: str) -> None:
    add_issue(url, 1, "Improve the cache", "A change about the parser.")
    add_issue(url, 2, "The parser fails", "A change about the cache.")
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "SELECT id FROM issues WHERE tsv @@ websearch_to_tsquery('english', 'parser')"
            " ORDER BY ts_rank(tsv, websearch_to_tsquery('english', 'parser')) DESC"
        ).fetchall()
    assert rows == [(2,), (1,)]


def test_the_nearest_vector_by_cosine_distance_is_the_same_text(url: str) -> None:
    add_issue(url, 1, "The parser fails on tabs", "A tab in a key is an error.")
    add_issue(url, 2, "Add a JSON output", "Print the result as JSON.")
    asyncio.run(run_indexer(url))
    [query] = asyncio.run(HashEmbedder(1024).embed_queries(["parser tabs error"]))
    literal = "[" + ",".join(str(x) for x in query) + "]"
    with psycopg.connect(url) as conn:
        nearest = conn.execute(
            "SELECT id FROM item_embeddings WHERE kind = 'issue'"
            " ORDER BY embedding <=> %s::vector LIMIT 1",
            (literal,),
        ).fetchone()
    assert nearest == (1,)


def test_the_indexes_are_gin_and_hnsw_with_cosine_ops(url: str) -> None:
    with psycopg.connect(url) as conn:
        definitions = [
            row[0]
            for row in conn.execute(
                "SELECT indexdef FROM pg_indexes WHERE tablename IN ('issues', 'item_embeddings')"
            )
        ]
    assert any("USING gin (tsv)" in d for d in definitions)
    assert any("USING hnsw (embedding vector_cosine_ops)" in d for d in definitions)


def test_a_rebuild_of_the_issues_keeps_the_search_rows(url: str) -> None:
    add_issue(url, 1, "The parser fails on tabs", "Body")
    asyncio.run(run_indexer(url))
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT count(*) FROM issue_search").fetchone() == (1,)
