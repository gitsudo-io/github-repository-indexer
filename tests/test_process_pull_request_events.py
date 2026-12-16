"""Tests of `ProcessPullRequestEvents`, with the fakes of the ports. No database, no model."""

import asyncio
import json
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any

from fakes import (
    HashEmbedder,
    InMemoryDeliveryStore,
    InMemoryJobQueue,
    InMemoryPullRequestProjection,
    InMemoryPullRequestSearchIndex,
)
from payloads import pr_payload

from indexer.domain.delivery import Delivery
from indexer.domain.job import PULL_REQUEST_JOB, RELATED_JOB, Job
from indexer.domain.pull_request_snapshot import PullRequestSnapshot
from indexer.services.process_pull_request_events import ProcessPullRequestEvents


class SpyEmbedder(HashEmbedder):
    """A `HashEmbedder` that records its calls, and fails for a text that has `BAD`."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[list[str]] = []

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        if any("BAD" in text for text in texts):
            raise RuntimeError("the model failed")
        return await super().embed_documents(texts)


class FailingProjection(InMemoryPullRequestProjection):
    """A projection that fails for one pull request."""

    async def apply(self, snapshot: PullRequestSnapshot) -> bool:
        if snapshot.pull_request_id == 99:
            raise RuntimeError("the database is down")
        return await super().apply(snapshot)


class Setup:
    def __init__(self, projection: InMemoryPullRequestProjection | None = None) -> None:
        self.store = InMemoryDeliveryStore()
        self.projection = projection or InMemoryPullRequestProjection()
        self.index = InMemoryPullRequestSearchIndex(self.projection)
        self.embedder = SpyEmbedder()
        self.queue = InMemoryJobQueue()
        self.use_case = ProcessPullRequestEvents(
            self.store, self.projection, self.index, self.embedder, self.queue
        )
        self._next_job = 0

    def job(self, payload: object, delivery_id: str, key: int | None = None) -> Job:
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        headers = {
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": delivery_id,
            "X-GitHub-Hook-Installation-Target-ID": "10",
        }
        asyncio.run(self.store.save(Delivery(headers=headers, body=body)))
        self._next_job += 1
        if key is None:
            key = payload["pull_request"]["id"] if isinstance(payload, dict) else 1
        return Job(self._next_job, PULL_REQUEST_JOB, key, delivery_id, None, 1)

    def process(self, *jobs: Job):
        return asyncio.run(self.use_case.process(jobs))

    def related_jobs(self) -> list[int]:
        """The keys of the `related` jobs that the use case added (and takes them out)."""
        claimed = self.queue.claim(100, timedelta(minutes=1))
        assert all(job.kind == RELATED_JOB for job in claimed)
        self.queue.complete([job.id for job in claimed])
        return sorted(job.key for job in claimed)


def test_an_event_is_projected_and_embedded() -> None:
    setup = Setup()

    result = setup.process(setup.job(pr_payload(pr_id=5, title="New"), "d-1"))

    assert result.done == (1,)
    assert result.failed == ()
    assert setup.projection.pull_requests[5].title == "New"
    assert setup.index.indexed[5][0].title == "New"


def test_two_events_of_one_pull_request_make_one_embedding_of_the_newest() -> None:
    setup = Setup()
    older = setup.job(pr_payload(pr_id=5, title="Old", updated_at="2026-12-14T10:00:00Z"), "d-1")
    newer = setup.job(pr_payload(pr_id=5, title="New", updated_at="2026-12-14T11:00:00Z"), "d-2")

    result = setup.process(newer, older)  # the order of the jobs is not the order of the events

    assert set(result.done) == {older.id, newer.id}
    assert setup.projection.pull_requests[5].title == "New"
    [call] = setup.embedder.calls  # the fixture has a body, so the text is longer than the title
    assert len(call) == 1
    assert call[0].startswith("New\n\n")


def test_the_texts_of_many_pull_requests_are_embedded_in_one_call() -> None:
    setup = Setup()
    jobs = [
        setup.job(pr_payload(pr_id=n, number=n, title=f"Title {n}"), f"d-{n}") for n in (1, 2, 3)
    ]

    setup.process(*jobs)

    [call] = setup.embedder.calls
    assert [text.split("\n")[0] for text in call] == ["Title 1", "Title 2", "Title 3"]


def test_an_event_that_does_not_change_the_text_makes_no_embedding() -> None:
    setup = Setup()
    setup.process(setup.job(pr_payload(pr_id=5, title="Same"), "d-1"))
    setup.embedder.calls.clear()

    result = setup.process(
        setup.job(pr_payload(pr_id=5, title="Same", updated_at="2026-12-14T11:00:00Z"), "d-2")
    )

    assert result.failed == ()
    assert setup.embedder.calls == []


def test_a_failing_batch_is_tried_again_one_pull_request_at_a_time() -> None:
    setup = Setup()
    good = setup.job(pr_payload(pr_id=1, number=1, title="Good"), "d-1")
    bad = setup.job(pr_payload(pr_id=2, number=2, title="BAD text"), "d-2")

    result = setup.process(good, bad)

    assert result.done == (good.id,)
    assert result.failed == (bad.id,)
    assert 1 in setup.index.indexed
    assert 2 not in setup.index.indexed


def test_a_failing_projection_fails_only_its_pull_request() -> None:
    setup = Setup(FailingProjection())
    good = setup.job(pr_payload(pr_id=1, number=1, title="Good"), "d-1")
    bad = setup.job(pr_payload(pr_id=99, number=2, title="Other"), "d-2")

    result = setup.process(good, bad)

    assert result.done == (good.id,)
    assert result.failed == (bad.id,)
    assert 1 in setup.index.indexed


def test_a_missing_or_unreadable_event_is_done_because_a_new_try_would_not_help() -> None:
    setup = Setup()
    unreadable = setup.job(b"not json", "d-1", key=1)
    missing = Job(50, PULL_REQUEST_JOB, 2, "not-saved", None, 1)

    result = setup.process(unreadable, missing)

    assert set(result.done) == {unreadable.id, 50}
    assert result.failed == ()
    assert setup.embedder.calls == []


def test_a_new_pull_request_gets_a_related_job() -> None:
    setup = Setup()

    setup.process(setup.job(pr_payload(pr_id=5, title="New"), "d-1"))

    assert setup.related_jobs() == [5]


def test_a_new_title_or_body_gets_a_related_job() -> None:
    setup = Setup()
    setup.process(setup.job(pr_payload(pr_id=5, title="Old"), "d-1"))
    setup.related_jobs()

    setup.process(
        setup.job(pr_payload(pr_id=5, title="New", updated_at="2026-12-14T11:00:00Z"), "d-2")
    )

    assert setup.related_jobs() == [5]


def test_an_event_that_does_not_change_the_text_gets_no_related_job() -> None:
    setup = Setup()
    setup.process(setup.job(pr_payload(pr_id=5, title="Same"), "d-1"))
    setup.related_jobs()

    # A later event with the same title and body: a label, a state, or a second delivery.
    setup.process(
        setup.job(pr_payload(pr_id=5, title="Same", updated_at="2026-12-14T11:00:00Z"), "d-2")
    )
    setup.process(setup.job(pr_payload(pr_id=5, title="Same"), "d-1"))

    assert setup.related_jobs() == []


def test_two_events_of_one_pull_request_get_one_related_job() -> None:
    setup = Setup()
    older = setup.job(pr_payload(pr_id=5, title="Old", updated_at="2026-12-14T10:00:00Z"), "d-1")
    newer = setup.job(pr_payload(pr_id=5, title="New", updated_at="2026-12-14T11:00:00Z"), "d-2")

    setup.process(newer, older)

    assert setup.related_jobs() == [5]


def test_a_pull_request_that_was_not_embedded_gets_no_related_job() -> None:
    setup = Setup()
    good = setup.job(pr_payload(pr_id=1, number=1, title="Good"), "d-1")
    bad = setup.job(pr_payload(pr_id=2, number=2, title="BAD text"), "d-2")

    setup.process(good, bad)

    assert setup.related_jobs() == [1]


class BrokenQueue(InMemoryJobQueue):
    def enqueue(
        self,
        kind: str,
        key: int,
        *,
        delivery_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> int:
        raise RuntimeError("the database is down")


def test_a_failed_related_job_does_not_fail_the_job_of_the_pull_request() -> None:
    setup = Setup()
    setup.use_case = ProcessPullRequestEvents(
        setup.store, setup.projection, setup.index, setup.embedder, BrokenQueue()
    )

    result = setup.process(setup.job(pr_payload(pr_id=5, title="New"), "d-1"))

    assert result.failed == ()
    assert 5 in setup.index.indexed
