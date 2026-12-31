"""The contract of the `BackfillQueue` port, and the use case that does its jobs."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fakes import FakeGitHubClient, InMemoryBackfillQueue
from payloads import rest_issue, rest_pull_request, rest_repository
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.backfill_queue_postgres_adapter import BackfillQueuePostgresAdapter
from indexer.domain.backfill_job import BackfillProgress, BackfillRequest
from indexer.domain.delivery import Delivery
from indexer.ports.backfill_queue import BackfillQueue
from indexer.ports.github_client import GitHubError
from indexer.services.run_backfill_job import RunBackfillJob

LEASE = timedelta(minutes=5)
REQUEST = BackfillRequest("o", "r")


@pytest.fixture(
    params=[
        pytest.param("memory", id="memory"),
        pytest.param("postgres", id="postgres", marks=needs_postgres),
    ]
)
def with_queue(
    request: pytest.FixtureRequest,
) -> Callable[[Callable[[BackfillQueue], Awaitable[None]]], None]:
    """Run an async test body with a new queue of each adapter."""

    @asynccontextmanager
    async def make() -> AsyncGenerator[BackfillQueue]:
        if request.param == "memory":
            yield InMemoryBackfillQueue()
            return
        with fresh_database() as url:
            apply_migrations(url)
            connections: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
            async with connections as pool:
                await pool.open()
                yield BackfillQueuePostgresAdapter(pool)

    def run(body: Callable[[BackfillQueue], Awaitable[None]]) -> None:
        async def main() -> None:
            async with make() as queue:
                await body(queue)

        asyncio.run(main())

    return run


class Store:
    """Records the deliveries that have a job."""

    def __init__(self) -> None:
        self.jobs: list[tuple[str, int]] = []

    async def save(self, delivery: Delivery) -> list[str]:
        raise AssertionError("a backfill saves each event with its job")

    async def save_with_job(self, delivery: Delivery, kind: str, key: int) -> list[str]:
        self.jobs.append((kind, key))
        return []


def github() -> FakeGitHubClient:
    return FakeGitHubClient(
        pull_requests=[rest_pull_request(pr_id=n, number=n) for n in (6, 5, 4)],
        issues=[rest_issue(issue_id=n, number=n) for n in (3, 2, 1)],
        repository=rest_repository(),
    )


def test_the_same_open_request_is_added_once(with_queue: Any) -> None:
    async def body(queue: BackfillQueue) -> None:
        first, new = await queue.add(REQUEST)
        again, again_new = await queue.add(BackfillRequest("O", "R"))
        other, other_new = await queue.add(BackfillRequest("o", "r", pull_requests=False))

        assert (new, again, again_new, other_new) == (True, first, False, True)
        assert other != first

    with_queue(body)


def test_one_job_of_a_repository_runs_at_a_time(with_queue: Any) -> None:
    async def body(queue: BackfillQueue) -> None:
        await queue.add(REQUEST)
        await queue.add(BackfillRequest("o", "r", pull_requests=False))
        other, _ = await queue.add(BackfillRequest("o", "other"))

        first = await queue.claim(LEASE)
        second = await queue.claim(LEASE)

        assert first is not None and first.request == REQUEST
        assert second is not None and second.id == other
        assert await queue.claim(LEASE) is None

    with_queue(body)


def test_an_old_claim_cannot_save_progress(with_queue: Any) -> None:
    async def body(queue: BackfillQueue) -> None:
        await queue.add(REQUEST)
        old = await queue.claim(timedelta(0))
        new = await queue.claim(LEASE)
        assert old is not None and new is not None
        assert (new.claim, new.failures) == (2, 1)

        progress = BackfillProgress("pulls", "page-2", 7)
        assert not await queue.save_progress(old, progress, LEASE)
        assert await queue.save_progress(new, progress, timedelta(0))
        again = await queue.claim(LEASE)

        assert again is not None and again.progress == progress

    with_queue(body)


def test_a_released_job_waits_and_a_given_back_job_does_not(with_queue: Any) -> None:
    async def body(queue: BackfillQueue) -> None:
        await queue.add(REQUEST)
        job = await queue.claim(LEASE)
        assert job is not None
        await queue.give_back(job)
        job = await queue.claim(LEASE)
        assert job is not None and job.failures == 0

        await queue.release(job, "boom")

        assert await queue.claim(LEASE) is None

    with_queue(body)


def test_a_job_queues_each_item_and_is_then_removed(with_queue: Any) -> None:
    async def body(queue: BackfillQueue) -> None:
        store = Store()
        await queue.add(REQUEST)
        worker = RunBackfillJob(queue, github(), store)

        assert await worker.run_next()

        assert store.jobs == [
            ("issue", 3),
            ("issue", 2),
            ("issue", 1),
            ("pull_request", 6),
            ("pull_request", 5),
            ("pull_request", 4),
        ]
        assert not await worker.run_next()
        assert (await queue.add(REQUEST))[1]  # the done job is gone

    with_queue(body)


def test_the_limit_and_since_bound_each_list(with_queue: Any) -> None:
    async def body(queue: BackfillQueue) -> None:
        store = Store()
        client = github()
        old = "2000-01-01T00:00:00Z"
        client.issues[1]["updated_at"] = old
        since = datetime(2020, 1, 1, tzinfo=UTC)
        await queue.add(BackfillRequest("o", "r", since=since, item_limit=2))

        await RunBackfillJob(queue, client, store).run_next()

        assert store.jobs == [
            ("issue", 3),
            ("issue", 1),
            ("pull_request", 6),
            ("pull_request", 5),
        ]

    with_queue(body)


class FailingGitHub(FakeGitHubClient):
    """Fails on the second page of pull requests, one time."""

    def __init__(self, error: GitHubError) -> None:
        super().__init__(pull_requests=github().pull_requests)
        self.error: GitHubError | None = error
        self.pages: list[str | None] = []

    async def get_list_page(
        self,
        owner: str,
        repository: str,
        name: str,
        url: str | None = None,
        *,
        since: datetime | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        self.pages.append(url)
        if url is not None and self.error is not None:
            error, self.error = self.error, None
            raise error
        return await super().get_list_page(owner, repository, name, url, since=since)


def test_the_next_try_continues_at_the_page_that_failed() -> None:
    async def body() -> None:
        queue, store = InMemoryBackfillQueue(), Store()
        client = FailingGitHub(GitHubError("no more requests"))
        await queue.add(BackfillRequest("o", "r", issues=False))
        worker = RunBackfillJob(queue, client, store)

        await worker.run_next()
        [row] = queue.rows.values()
        assert (row.status, row.progress.cursor, row.progress.queued) == ("pending", "2", 2)
        assert row.last_error == "GitHubError: no more requests"
        row.run_after = datetime.now(UTC)
        await worker.run_next()

        assert client.pages == [None, "2", "2"]
        assert [key for _, key in store.jobs] == [6, 5, 4]
        assert not queue.rows

    asyncio.run(body())


def test_a_permanent_error_fails_the_job_at_once() -> None:
    async def body() -> None:
        queue = InMemoryBackfillQueue()
        client = FailingGitHub(GitHubError("not found", permanent=True))
        await queue.add(BackfillRequest("o", "r", issues=False))

        await RunBackfillJob(queue, client, Store()).run_next()

        assert [row.status for row in queue.rows.values()] == ["failed"]

    asyncio.run(body())
