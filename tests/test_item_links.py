"""The contract of `ItemLinks`: the same tests run on the fake and on Postgres."""

import asyncio
from collections.abc import Sequence

import psycopg
import pytest
from fakes import InMemoryItemLinks, InMemorySearchBackend, SearchDocument
from payloads import pr_payload
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg_pool import AsyncConnectionPool
from test_search_backend import PostgresHarness, doc

from indexer.adapters.outbound.item_links_postgres_adapter import ItemLinksPostgresAdapter
from indexer.adapters.outbound.pull_request_projection_postgres_adapter import (
    PullRequestProjectionPostgresAdapter,
)
from indexer.domain.pull_request_snapshot import parse_pull_request_event
from indexer.domain.search import ItemKind

PR = ItemKind.PULL_REQUEST
ISSUE = ItemKind.ISSUE
REPO = "gitsudo-io/indexer"
OTHER = "gitsudo-io/other"

Link = tuple[str, int, str, str, int]

DOCUMENTS = [
    doc(1, "Fix it", number=10),
    doc(1, "It is broken", number=4, kind=ISSUE),
    doc(2, "It is broken too", number=5, kind=ISSUE),
    doc(3, "Elsewhere", number=4, kind=ISSUE, repository=OTHER),
]


def linked(
    store: str, links: Sequence[Link], kind: ItemKind, item_id: int
) -> list[tuple[str, str, int]]:
    """Ask the fake or Postgres, with these documents and links."""
    documents: list[SearchDocument] = DOCUMENTS
    if store == "memory":
        adapter = InMemoryItemLinks(InMemorySearchBackend(documents), links)
        hits = asyncio.run(adapter.linked(kind, item_id))
    else:
        with fresh_database() as url:
            apply_migrations(url)
            PostgresHarness(url).load(documents)
            with psycopg.connect(url, autocommit=True) as conn:
                ids = dict(
                    conn.execute(
                        "SELECT o.name || '/' || r.name, r.id FROM repositories r"
                        " JOIN repository_owners o ON o.id = r.owner_id"
                    ).fetchall()
                )
                for repository, number, type_, target, target_number in links:
                    conn.execute(
                        "INSERT INTO item_links VALUES (%s, %s, %s, %s, %s, 'body', now())",
                        (ids[repository], number, type_, target.lower(), target_number),
                    )

            async def run():
                pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
                async with pool:
                    await pool.open()
                    return await ItemLinksPostgresAdapter(pool).linked(kind, item_id)

            hits = asyncio.run(run())
    return [(str(hit.link), hit.repository, hit.number) for hit in hits]


STORES = ["memory", pytest.param("postgres", marks=needs_postgres)]


@pytest.mark.parametrize("store", STORES)
def test_closes_is_read_from_both_sides(store: str) -> None:
    links = [(REPO, 10, "closes", REPO, 4), (REPO, 10, "closes", OTHER, 4)]

    assert linked(store, links, PR, 1) == [("closes", REPO, 4), ("closes", OTHER, 4)]
    assert linked(store, links, ISSUE, 1) == [("closed_by", REPO, 10)]
    assert linked(store, links, ISSUE, 3) == [("closed_by", REPO, 10)]


@pytest.mark.parametrize("store", STORES)
def test_relates_to_is_read_from_both_sides_after_closes(store: str) -> None:
    links = [(REPO, 4, "relates_to", REPO, 5), (REPO, 10, "closes", REPO, 4)]

    assert linked(store, links, ISSUE, 1) == [("closed_by", REPO, 10), ("relates_to", REPO, 5)]
    assert linked(store, links, ISSUE, 2) == [("relates_to", REPO, 4)]


@pytest.mark.parametrize("store", STORES)
def test_a_missing_target_and_a_closes_of_a_pull_request_are_left_out(store: str) -> None:
    links = [(REPO, 10, "closes", REPO, 99), (REPO, 10, "closes", REPO, 10)]

    assert linked(store, links, PR, 1) == []


@needs_postgres
def test_the_projection_keeps_the_links_of_the_newest_body() -> None:
    def snapshot(body: str, updated_at: str):
        payload = pr_payload(pr_id=1, number=10, updated_at=updated_at)
        payload["pull_request"]["body"] = body
        return parse_pull_request_event(payload)

    with fresh_database() as url:
        apply_migrations(url)

        async def apply() -> None:
            pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
            async with pool:
                await pool.open()
                projection = PullRequestProjectionPostgresAdapter(pool)
                await projection.apply(snapshot("Closes #4", "2026-12-14T10:00:00Z"))
                await projection.apply(snapshot("Closes #5", "2026-12-14T11:00:00Z"))
                await projection.apply(snapshot("Closes #4", "2026-12-14T09:00:00Z"))

        asyncio.run(apply())

        with psycopg.connect(url) as conn:
            rows = conn.execute("SELECT number, target_number FROM item_links").fetchall()

    assert rows == [(10, 5)]
