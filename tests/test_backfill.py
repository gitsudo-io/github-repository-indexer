"""Tests of the backfill: the synthetic delivery, the GitHub client and the use case."""

import argparse
import asyncio
import json
from collections.abc import Callable, Generator
from datetime import UTC, datetime

import httpx2
import pytest
from fakes import FakeGitHubClient, InMemoryDeliveryStore, InMemoryPullRequestProjection
from payloads import rest_pull_request
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryReaderPostgresAdapter,
    DeliveryStorePostgresAdapter,
)
from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.domain.backfill import backfill_delivery
from indexer.domain.job import job_key
from indexer.domain.pull_request_snapshot import InvalidPullRequestEventError
from indexer.ports.github_client import GitHubError
from indexer.services.backfill_pull_requests import BackfillPullRequests
from indexer.services.delivery_projector import DeliveryProjector, Outcome

# ---- the synthetic delivery ----


def test_a_rest_item_becomes_a_delivery_that_the_projector_reads() -> None:
    store = InMemoryPullRequestProjection()
    delivery = backfill_delivery(rest_pull_request(pr_id=7, number=3, title="Fix it"))

    outcome = asyncio.run(DeliveryProjector(store).project(delivery))

    assert outcome is Outcome.APPLIED
    assert store.pull_requests[7].title == "Fix it"
    assert store.pull_requests[7].repository_id == 10
    assert (delivery.event, delivery.action) == ("pull_request", "backfill")
    assert delivery.target_id == "10"
    assert job_key(delivery) == 7


def test_the_delivery_id_changes_with_the_version_of_the_pull_request() -> None:
    first = backfill_delivery(rest_pull_request(updated_at="2026-12-14T10:00:00Z"))
    same = backfill_delivery(rest_pull_request(updated_at="2026-12-14T10:00:00Z"))
    newer = backfill_delivery(rest_pull_request(updated_at="2026-12-14T11:00:00Z"))

    assert first.delivery_id == same.delivery_id
    assert first.delivery_id != newer.delivery_id


def test_an_item_without_base_repo_is_not_valid() -> None:
    item = rest_pull_request()
    del item["base"]

    with pytest.raises(InvalidPullRequestEventError):
        backfill_delivery(item)
    with pytest.raises(InvalidPullRequestEventError):
        backfill_delivery("not an object")


# ---- the GitHub client ----


def client_with(
    handler: Callable[[httpx2.Request], httpx2.Response], *, token: str | None = None
) -> tuple[GitHubClientHttpxAdapter, list[float]]:
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    http = httpx2.AsyncClient(
        base_url="https://api.github.test", transport=httpx2.MockTransport(handler)
    )
    return GitHubClientHttpxAdapter(token, client=http, sleep=sleep), sleeps


def collect(client: GitHubClientHttpxAdapter, since: datetime | None = None) -> list[int]:
    async def run() -> list[int]:
        return [i["id"] async for i in client.list_pull_requests("o", "r", since=since)]

    return asyncio.run(run())


def test_the_client_follows_the_next_links_and_sends_the_headers() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if request.url.params.get("page") == "2":
            return httpx2.Response(200, json=[rest_pull_request(pr_id=3)])
        link = '<https://api.github.test/repos/o/r/pulls?page=2>; rel="next"'
        items = [rest_pull_request(pr_id=1), rest_pull_request(pr_id=2)]
        return httpx2.Response(200, json=items, headers={"Link": link})

    client, _ = client_with(handler, token="a-test-token")

    assert collect(client) == [1, 2, 3]
    assert len(requests) == 2
    first = requests[0]
    assert first.url.params["state"] == "all"
    assert first.url.params["sort"] == "updated"
    assert first.headers["authorization"] == "Bearer a-test-token"


def test_the_client_sends_no_authorization_without_a_token() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json=[])

    collect(client_with(handler)[0])

    assert "authorization" not in requests[0].headers


def test_the_client_stops_at_the_first_pull_request_older_than_since() -> None:
    items = [
        rest_pull_request(pr_id=1, updated_at="2026-12-14T12:00:00Z"),
        rest_pull_request(pr_id=2, updated_at="2026-12-10T12:00:00Z"),
        rest_pull_request(pr_id=3, updated_at="2026-12-01T12:00:00Z"),
    ]
    client, _ = client_with(lambda request: httpx2.Response(200, json=items))

    assert collect(client, since=datetime(2026, 12, 5, tzinfo=UTC)) == [1, 2]


def test_the_client_waits_for_the_rate_limit_and_tries_again() -> None:
    answers = [
        httpx2.Response(403, headers={"retry-after": "7"}),
        httpx2.Response(200, json=[rest_pull_request(pr_id=1)]),
    ]
    client, sleeps = client_with(lambda request: answers.pop(0))

    assert collect(client) == [1]
    assert sleeps == [7.0]


def test_the_client_does_not_wait_for_a_very_long_rate_limit() -> None:
    client, sleeps = client_with(
        lambda request: httpx2.Response(429, headers={"retry-after": "9999"})
    )

    with pytest.raises(GitHubError, match="rate limit"):
        collect(client)
    assert sleeps == []


def test_the_client_says_why_it_failed() -> None:
    client, _ = client_with(lambda request: httpx2.Response(404, json={"message": "Not Found"}))

    with pytest.raises(GitHubError, match="404"):
        collect(client)


def test_a_forbidden_answer_that_is_not_a_rate_limit_is_an_error() -> None:
    client, sleeps = client_with(lambda request: httpx2.Response(403, json={"message": "no"}))

    with pytest.raises(GitHubError, match="403"):
        collect(client)
    assert sleeps == []


# ---- the use case ----


def test_each_pull_request_gets_an_event_and_a_job() -> None:
    github = FakeGitHubClient(
        [rest_pull_request(pr_id=1, number=1), rest_pull_request(pr_id=2, number=2)]
    )
    store = InMemoryDeliveryStore()

    result = asyncio.run(BackfillPullRequests(github, store).run("o", "r"))

    assert (result.saved, result.skipped) == (2, 0)
    assert store.job_keys == [1, 2]
    assert {d.action for d in store.deliveries} == {"backfill"}
    assert github.calls == [("o", "r", None)]


def test_an_item_that_cannot_be_read_is_skipped_and_the_others_are_saved() -> None:
    broken = rest_pull_request(pr_id=1)
    del broken["base"]
    github = FakeGitHubClient([broken, rest_pull_request(pr_id=2)])
    store = InMemoryDeliveryStore()

    result = asyncio.run(BackfillPullRequests(github, store).run("o", "r"))

    assert (result.saved, result.skipped) == (1, 1)
    assert store.job_keys == [2]


@pytest.fixture
def url() -> Generator[str]:
    with fresh_database() as database_url:
        apply_migrations(database_url)
        yield database_url


@needs_postgres
def test_in_postgres_a_rerun_keeps_one_event_and_the_job_reads_it(url: str) -> None:
    items = [rest_pull_request(pr_id=1, title="Old one")]

    async def run() -> tuple[list[tuple[str, str | None]], int, str | None]:
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
        async with pool:
            await pool.open()
            store = DeliveryStorePostgresAdapter(pool)
            use_case = BackfillPullRequests(FakeGitHubClient(items), store)
            await use_case.run("o", "r")
            await use_case.run("o", "r")
            async with pool.connection() as connection:
                cursor = await connection.execute(
                    "SELECT delivery_id, action FROM webhook_events ORDER BY delivery_id"
                )
                events = await cursor.fetchall()
                cursor = await connection.execute("SELECT count(*) FROM jobs WHERE key = 1")
                row = await cursor.fetchone()
            delivery = await DeliveryReaderPostgresAdapter(pool).get(events[0][0])
            title = json.loads(delivery.body)["pull_request"]["title"] if delivery else None
            return events, row[0] if row else 0, title

    events, jobs, title = asyncio.run(run())

    assert [action for _, action in events] == ["backfill"]  # one event, not two
    assert jobs == 2  # a rerun adds a job. The job does not embed it again: the hash is the same.
    assert title == "Old one"


# ---- the repository argument of the script ----

backfill_script = load_script("backfill-pull-requests.py")


@pytest.mark.parametrize(
    "value",
    [
        "yaml-schema/yaml-schema",
        "github.com/yaml-schema/yaml-schema",
        "https://github.com/yaml-schema/yaml-schema",
        "http://github.com/yaml-schema/yaml-schema",
        "HTTPS://GitHub.com/yaml-schema/yaml-schema",
        "https://www.github.com/yaml-schema/yaml-schema",
        "https://github.com/yaml-schema/yaml-schema/",
        "https://github.com/yaml-schema/yaml-schema.git",
    ],
)
def test_the_script_reads_a_repository_or_a_github_url(value: str) -> None:
    assert backfill_script.repository_name(value) == ("yaml-schema", "yaml-schema")


@pytest.mark.parametrize(
    "value",
    [
        "yaml-schema",
        "",
        "https://github.com/yaml-schema",
        "https://github.com/yaml-schema/yaml-schema/pull/3",
        "a/b/c",
        "https://gitlab.com/yaml-schema/yaml-schema",
        "gitlab.com/yaml-schema/yaml-schema",
        "example.com/yaml-schema",
    ],
)
def test_the_script_rejects_what_is_not_a_github_repository(value: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        backfill_script.repository_name(value)
