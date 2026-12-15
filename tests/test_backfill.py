"""Tests of the backfill: the synthetic delivery, the GitHub client and the use case."""

import argparse
import asyncio
import json
from collections.abc import Callable, Generator
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import pytest
from fakes import (
    FakeGitHubClient,
    InMemoryDeliveryStore,
    InMemoryEtagStore,
    InMemoryPullRequestProjection,
)
from payloads import rest_pull_request
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryReaderPostgresAdapter,
    DeliveryStorePostgresAdapter,
)
from indexer.adapters.outbound.etag_store_csv_adapter import EtagStoreCsvAdapter
from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.domain.backfill import backfill_delivery
from indexer.domain.job import job_key
from indexer.domain.pull_request_snapshot import InvalidPullRequestEventError
from indexer.ports.etag_store import CachedPage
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


# ---- the ETags of the pages ----

PAGE_1 = (
    "https://api.github.test/repos/o/r/pulls?state=all&sort=updated&direction=desc&per_page=100"
)
PAGE_2 = "https://api.github.test/repos/o/r/pulls?page=2"


def etag_client(
    handler: Callable[[httpx2.Request], httpx2.Response], store: InMemoryEtagStore | None
) -> GitHubClientHttpxAdapter:
    http = httpx2.AsyncClient(
        base_url="https://api.github.test", transport=httpx2.MockTransport(handler)
    )
    return GitHubClientHttpxAdapter(client=http, etags=store)


def two_pages(
    request: httpx2.Request, *, changed: bool = False, seen: list[httpx2.Request] | None = None
) -> httpx2.Response:
    """Two pages. The ETag of page 1 is `"a"`. Page 2 has the ETag `"b"`, or `"c"` if changed."""
    if seen is not None:
        seen.append(request)
    if request.url.params.get("page") == "2":
        tag = '"c"' if changed else '"b"'
        if request.headers.get("if-none-match") == tag:
            return httpx2.Response(304)
        return httpx2.Response(200, json=[rest_pull_request(pr_id=3)], headers={"ETag": tag})
    if request.headers.get("if-none-match") == '"a"':
        return httpx2.Response(304)
    link = f'<{PAGE_2}>; rel="next"'
    items = [rest_pull_request(pr_id=1), rest_pull_request(pr_id=2)]
    return httpx2.Response(200, json=items, headers={"Link": link, "ETag": '"a"'})


def test_the_client_keeps_the_etag_of_each_page_with_its_next_link() -> None:
    store = InMemoryEtagStore()

    assert collect(etag_client(two_pages, store)) == [1, 2, 3]

    assert store.pages == {
        PAGE_1: CachedPage(etag='"a"', next_url=PAGE_2),
        PAGE_2: CachedPage(etag='"b"', next_url=None),
    }


def test_a_page_that_did_not_change_is_skipped_and_the_next_page_is_still_read() -> None:
    store = InMemoryEtagStore()
    collect(etag_client(two_pages, store))
    seen: list[httpx2.Request] = []
    client = etag_client(lambda request: two_pages(request, changed=True, seen=seen), store)

    assert collect(client) == [3]  # page 1 gave 304, so only page 2 gave items

    assert [r.headers.get("if-none-match") for r in seen] == ['"a"', '"b"']
    assert client.pages_not_modified == 1
    assert store.pages[PAGE_2].etag == '"c"'


def test_when_no_page_changed_no_item_comes_back() -> None:
    store = InMemoryEtagStore()
    collect(etag_client(two_pages, store))
    client = etag_client(two_pages, store)

    assert collect(client) == []

    assert client.pages_not_modified == 2


def test_a_page_is_not_remembered_until_the_caller_took_all_its_items() -> None:
    store = InMemoryEtagStore()
    client = etag_client(two_pages, store)

    async def take_one() -> None:
        async for _ in client.list_pull_requests("o", "r"):
            break  # a failure in the middle of the first page

    asyncio.run(take_one())

    assert store.pages == {}
    assert collect(etag_client(two_pages, store)) == [1, 2, 3]  # nothing was hidden


def test_a_page_that_stops_at_since_is_not_remembered() -> None:
    store = InMemoryEtagStore()
    items = [rest_pull_request(pr_id=1, updated_at="2026-12-01T12:00:00Z")]
    client = etag_client(
        lambda request: httpx2.Response(200, json=items, headers={"ETag": '"a"'}), store
    )

    assert collect(client, since=datetime(2026, 12, 5, tzinfo=UTC)) == []

    assert store.pages == {}


def test_the_client_sends_no_if_none_match_without_a_store() -> None:
    seen: list[httpx2.Request] = []

    collect(etag_client(lambda request: two_pages(request, seen=seen), None))

    assert all("if-none-match" not in r.headers for r in seen)


def test_an_answer_without_an_etag_is_not_remembered() -> None:
    store = InMemoryEtagStore()

    collect(etag_client(lambda request: httpx2.Response(200, json=[]), store))

    assert store.pages == {}


def test_the_csv_store_keeps_a_page_and_reads_it_again_in_a_new_process(tmp_path: Path) -> None:
    path = tmp_path / "tmp" / "etags.csv"  # the folder does not exist yet

    async def write() -> None:
        store = EtagStoreCsvAdapter(path)
        assert await store.get(PAGE_1) is None
        await store.put(PAGE_1, CachedPage(etag='"a"', next_url=PAGE_2))
        await store.put(PAGE_2, CachedPage(etag='"b, with comma"', next_url=None))
        await store.put(PAGE_1, CachedPage(etag='"z"', next_url=PAGE_2))  # replaces

    asyncio.run(write())
    again = EtagStoreCsvAdapter(path)

    assert asyncio.run(again.get(PAGE_1)) == CachedPage(etag='"z"', next_url=PAGE_2)
    assert asyncio.run(again.get(PAGE_2)) == CachedPage(etag='"b, with comma"', next_url=None)
    assert not path.with_name("etags.csv.tmp").exists()


def test_the_csv_store_ignores_rows_that_are_not_valid(tmp_path: Path) -> None:
    path = tmp_path / "etags.csv"
    path.write_text(f'url,etag,next_url\n{PAGE_1},,\n,"a",\n{PAGE_2},"b",\n')

    store = EtagStoreCsvAdapter(path)

    assert asyncio.run(store.get(PAGE_1)) is None
    assert asyncio.run(store.get(PAGE_2)) == CachedPage(etag="b", next_url=None)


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
