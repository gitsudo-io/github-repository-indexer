"""Tests of `scripts/refresh-word-stats.py` (needs Postgres)."""

import asyncio
from collections.abc import Generator

import psycopg
import pytest
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.search_backend_postgres_adapter import SearchBackendPostgresAdapter
from indexer.domain.search import ItemKind, SearchFilters

pytestmark = needs_postgres


@pytest.fixture
def url(monkeypatch: pytest.MonkeyPatch) -> Generator[str]:
    with fresh_database() as database:
        apply_migrations(database)
        with psycopg.connect(database, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO repository_owners (id, name, type, updated_at) "
                "VALUES (1, 'o', 'User', now())"
            )
            conn.execute(
                "INSERT INTO repositories (id, owner_id, name, visibility, updated_at) "
                "VALUES (10, 1, 'r', 'public', now())"
            )
            conn.execute(
                "INSERT INTO pull_requests (id, repository_id, number, title, state, "
                "created_at, updated_at) VALUES (1, 10, 1, 'timeout timeout', 'open', now(), now())"
            )
            conn.execute(
                "INSERT INTO issues (id, repository_id, number, title, state, "
                "created_at, updated_at) VALUES (2, 10, 2, 'timeout proxy', 'open', now(), now())"
            )
        monkeypatch.setenv("INDEXER_DATABASE_URL", database)
        yield database


def words(url: str) -> list[tuple[str, int, int]]:
    with psycopg.connect(url) as conn:
        return conn.execute("SELECT word, ndoc, nentry FROM word_stats ORDER BY word").fetchall()


def test_it_counts_the_pull_requests_and_the_issues_and_replaces_the_old_counts(url: str) -> None:
    script = load_script("refresh-word-stats.py")

    assert script.main([]) == 0
    assert words(url) == [("proxi", 1, 1), ("timeout", 2, 3)]

    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DELETE FROM issues")

    assert script.main(["O/R"]) == 0
    assert words(url) == [("timeout", 1, 2)]
    with psycopg.connect(url) as conn:
        assert conn.execute("SELECT documents FROM word_stats_repositories").fetchall() == [(1,)]


def test_an_unknown_repository_is_an_error(url: str) -> None:
    assert load_script("refresh-word-stats.py").main(["o/none"]) == 1


def similar_by_words(url: str, source_title: str, twin_title: str) -> list[int]:
    """Issue 3 has `source_title`, issue 4 `twin_title`, and 58 more have "timeout"."""
    with psycopg.connect(url, autocommit=True) as conn:
        titles = [source_title, twin_title, *["timeout other"] * 58]
        conn.execute("DELETE FROM issues")
        for number, title in enumerate(titles, start=3):
            conn.execute(
                "INSERT INTO issues (id, repository_id, number, title, state, "
                "created_at, updated_at) VALUES (%s, 10, %s, %s, 'open', now(), now())",
                (number, number, title),
            )
    assert load_script("refresh-word-stats.py").main([]) == 0

    async def similar() -> list[int]:
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
        async with pool:
            await pool.open()
            hits = await SearchBackendPostgresAdapter(pool).similar(
                ItemKind.ISSUE, 3, filters=SearchFilters(), limit=10
            )
            return [hit.id for hit in hits]

    return asyncio.run(similar())


def test_a_common_word_is_left_out_when_15_rare_words_stay(url: str) -> None:
    rare = " ".join(f"word{n}" for n in range(15))

    assert similar_by_words(url, f"timeout timeout {rare}", rare) == [4]


def test_the_common_words_stay_when_fewer_than_15_rare_words_would(url: str) -> None:
    hits = similar_by_words(url, "timeout proxy", "proxy")

    assert len(hits) == 10
    assert 4 in hits
