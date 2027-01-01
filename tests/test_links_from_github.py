"""The links that GitHub records: the events, the job, the backfill and the client."""

import asyncio
import json
import time
from collections.abc import Generator
from datetime import datetime

import httpx2
import psycopg
import pytest
from fakes import FakeGitHubClient
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres
from psycopg_pool import AsyncConnectionPool
from test_backfill import client_with

from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryReaderPostgresAdapter,
    DeliveryStorePostgresAdapter,
)
from indexer.adapters.outbound.link_projection_postgres_adapter import (
    LinkProjectionPostgresAdapter,
)
from indexer.domain.delivery import Delivery
from indexer.domain.job import Job, job_for
from indexer.domain.link_event import LinkPair, LinkReplacement, links_delivery, parse_link_event
from indexer.domain.search import LinkType
from indexer.ports.github_client import GitHubError
from indexer.services.backfill_links import BackfillLinks
from indexer.services.process_link_events import ProcessLinkEvents

rebuild = load_script("rebuild-tables.py")

REPO = {"id": 10, "full_name": "Gitsudo-IO/Indexer"}
NAME = "gitsudo-io/indexer"


def relates_payload(action: str, number: int = 4, related: int | None = 5) -> dict:
    payload = {"action": action, "repository": REPO, "issue": {"number": number}}
    if related is not None:
        payload["related_issue"] = {"number": related}
    return payload


def relates_delivery(delivery_id: str, action: str) -> Delivery:
    return Delivery(
        headers={
            "x-github-event": "issue_relates_to",
            "x-github-delivery": delivery_id,
            "x-github-hook-installation-target-id": "10",
        },
        body=json.dumps(relates_payload(action)).encode(),
    )


def test_the_events_are_read() -> None:
    added = parse_link_event("issue_relates_to", relates_payload("relates_to_added"))
    assert added == LinkPair(10, NAME, 4, 5, removed=False)

    one_issue = relates_payload("relates_to_added", related=None)
    assert parse_link_event("issue_relates_to", one_issue) is None

    delivery = links_delivery(10, NAME, 7, LinkType.CLOSES, [(NAME, 4)], version=1)
    assert job_for(delivery) == ("links", 10)
    assert parse_link_event("links", json.loads(delivery.body)) == LinkReplacement(
        10, 7, LinkType.CLOSES, ((NAME, 4),)
    )


@pytest.fixture
def url() -> Generator[str]:
    with fresh_database() as database_url:
        apply_migrations(database_url)
        yield database_url


async def run_jobs(pool: AsyncConnectionPool) -> None:
    """Run all the jobs that are in the table, in order."""
    async with pool.connection() as connection:
        cursor = await connection.execute("DELETE FROM jobs RETURNING id, kind, key, delivery_id")
        rows = await cursor.fetchall()
    handler = ProcessLinkEvents(
        DeliveryReaderPostgresAdapter(pool), LinkProjectionPostgresAdapter(pool)
    )
    result = await handler.process([Job(i, k, key, d, None, 1) for i, k, key, d in rows])
    assert result.failed == ()


def recorded(url: str) -> list[tuple[int, int, bool]]:
    with psycopg.connect(url) as conn:
        return conn.execute(
            "SELECT number, target_number, removed FROM item_links ORDER BY 1, 2"
        ).fetchall()


@needs_postgres
def test_a_removal_stays_after_a_redelivery_and_a_rebuild(url: str) -> None:
    async def run() -> None:
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
        async with pool:
            await pool.open()
            store = DeliveryStorePostgresAdapter(pool)
            added = relates_delivery("d-added", "relates_to_added")
            for delivery in (added, relates_delivery("d-removed", "relates_to_removed"), added):
                await store.save_with_job(delivery, "links", 10)
                await run_jobs(pool)

    asyncio.run(run())
    expected = [(4, 5, True), (5, 4, True)]

    assert recorded(url) == expected
    with psycopg.connect(url) as conn, conn.transaction():
        rebuild.rebuild(conn, ["links"])
    assert recorded(url) == expected


@needs_postgres
def test_the_backfill_saves_an_event_only_for_a_change(url: str) -> None:
    github = FakeGitHubClient(issues=[{"number": 4}], repository=REPO)
    github.manual_links = {7: [("Gitsudo-IO/Indexer", 4)], 8: []}
    github.related = {4: [(NAME, 5)]}

    async def run() -> list[int]:
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
        async with pool:
            await pool.open()
            use_case = BackfillLinks(
                github, DeliveryStorePostgresAdapter(pool), LinkProjectionPostgresAdapter(pool)
            )
            saved = []
            for step in range(3):
                if step == 2:
                    github.manual_links = {7: [], 8: []}
                saved.append((await use_case.run("o", "r")).saved)
                await run_jobs(pool)
            return saved

    assert asyncio.run(run()) == [2, 0, 1]
    assert recorded(url) == [(4, 5, False), (7, 4, True)]


def test_without_a_token_the_backfill_reads_no_manual_links() -> None:
    github = FakeGitHubClient(issues=[], repository=REPO)
    github.manual_links = {7: [(NAME, 4)]}

    class NoLinks:
        async def apply(self, change: object, at: datetime) -> None: ...

        async def github_links(self, repository_id: int) -> dict:
            return {}

    use_case = BackfillLinks(github, object(), NoLinks(), token=False)  # pyright: ignore[reportArgumentType]

    assert asyncio.run(use_case.run("o", "r")).saved == 0


def test_the_client_reads_the_pages_of_the_manual_links() -> None:
    def page(number: int, more: bool) -> dict:
        issue = {"number": 4, "repository": {"nameWithOwner": "o/r"}}
        node = {"number": number, "closingIssuesReferences": {"nodes": [issue]}}
        info = {"hasNextPage": more, "endCursor": "c1"}
        return {"data": {"repository": {"pullRequests": {"pageInfo": info, "nodes": [node]}}}}

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/graphql"
        after = json.loads(request.content)["variables"]["after"]
        return httpx2.Response(200, json=page(7, True) if after is None else page(8, False))

    client, _ = client_with(handler, token="t")

    async def run() -> list[tuple[int, list[tuple[str, int]]]]:
        return [item async for item in client.list_closing_links("o", "r")]

    assert asyncio.run(run()) == [(7, [("o/r", 4)]), (8, [("o/r", 4)])]


def test_the_client_reads_the_related_issues_with_the_new_api_version() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/repos/o/r/issues/4/relates_to"
        assert request.headers["x-github-api-version"] == "2026-03-10"
        item = {"number": 5, "repository_url": "https://api.github.test/repos/o/other"}
        return httpx2.Response(200, json=[item])

    client, _ = client_with(handler)

    assert asyncio.run(client.list_related_issues("o", "r", 4)) == [("o/other", 5)]


class RecordingStore:
    def __init__(self) -> None:
        self.saved: list[tuple[int, str]] = []

    async def save_with_job(self, delivery: Delivery, kind: str, key: int) -> None:
        payload = json.loads(delivery.body)
        self.saved.append((payload["number"], payload["type"]))


class NothingRecorded:
    async def apply(self, change: object, at: datetime) -> None: ...

    async def github_links(self, repository_id: int) -> dict:
        return {}


def backfill_with(github: FakeGitHubClient, store: RecordingStore, *, token: bool) -> None:
    use_case = BackfillLinks(github, store, NothingRecorded(), token=token)  # pyright: ignore[reportArgumentType]
    asyncio.run(use_case.run("o", "r"))


def test_without_a_token_the_related_issues_are_read_one_by_one() -> None:
    github = FakeGitHubClient(issues=[{"number": 4}], repository=REPO)
    github.related = {4: [(NAME, 5)]}
    store = RecordingStore()

    backfill_with(github, store, token=False)

    assert store.saved == [(4, "relates_to")]


def test_a_run_that_stops_keeps_the_links_that_it_has_read() -> None:
    class Stops(FakeGitHubClient):
        async def list_issue_relations(self, owner: str, repository: str):
            raise GitHubError("GitHub rate limit reached")
            yield

    github = Stops(repository=REPO)
    github.manual_links = {7: [(NAME, 4)]}
    store = RecordingStore()

    with pytest.raises(GitHubError):
        backfill_with(github, store, token=True)

    assert store.saved == [(7, "closes")]


def test_the_client_reads_the_relations_of_many_issues_with_one_request() -> None:
    def related(number: int, targets: list[int], more: bool = False) -> dict:
        nodes = [{"number": n, "repository": {"nameWithOwner": "o/r"}} for n in targets]
        return {"number": number, "relatesTo": {"pageInfo": {"hasNextPage": more}, "nodes": nodes}}

    paths: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.path)
        if request.url.path == "/graphql":
            nodes = [related(1, [2]), related(3, []), related(4, [5], more=True)]
            info = {"hasNextPage": False, "endCursor": None}
            issues = {"pageInfo": info, "nodes": nodes}
            return httpx2.Response(200, json={"data": {"repository": {"issues": issues}}})
        url = "https://api.github.test/repos/o/r"
        return httpx2.Response(200, json=[{"number": 5, "repository_url": url}] * 2)

    client, _ = client_with(handler, token="t")

    async def run() -> list[tuple[int, list[tuple[str, int]]]]:
        return [item async for item in client.list_issue_relations("o", "r")]

    assert asyncio.run(run()) == [
        (1, [("o/r", 2)]),
        (3, []),
        (4, [("o/r", 5), ("o/r", 5)]),
    ]
    assert paths == ["/graphql", "/repos/o/r/issues/4/relates_to"]


def test_the_client_waits_when_graphql_says_that_the_limit_is_reached() -> None:
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(time.time() + 60)}
    answers = [
        httpx2.Response(200, headers=headers, json={"errors": [{"type": "RATE_LIMITED"}]}),
        httpx2.Response(200, headers=headers, json={"data": {"ok": True}}),
    ]
    client, waits = client_with(lambda _: answers.pop(0), token="t")

    assert asyncio.run(client.graphql("query", {})) == {"ok": True}
    assert len(waits) == 1
    assert 55 < waits[0] <= 61
