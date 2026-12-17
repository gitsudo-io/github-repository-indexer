"""Tests of `ProcessIssueEvents`, with the fakes of the ports. No database, no model."""

import asyncio
import json
from collections.abc import Sequence
from datetime import timedelta

from fakes import (
    HashEmbedder,
    InMemoryDeliveryStore,
    InMemoryIssueProjection,
    InMemoryIssueSearchIndex,
    InMemoryJobQueue,
)
from payloads import issue_payload

from indexer.domain.delivery import Delivery
from indexer.domain.issue_snapshot import IssueSnapshot
from indexer.domain.job import ISSUE_JOB, ISSUE_RELATED_JOB, Job
from indexer.services.process_issue_events import ProcessIssueEvents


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


class FailingProjection(InMemoryIssueProjection):
    """A projection that fails for one issue."""

    async def apply(self, snapshot: IssueSnapshot) -> bool:
        if snapshot.issue_id == 99:
            raise RuntimeError("the database is down")
        return await super().apply(snapshot)


class Setup:
    def __init__(self, projection: InMemoryIssueProjection | None = None) -> None:
        self.store = InMemoryDeliveryStore()
        self.projection = projection or InMemoryIssueProjection()
        self.index = InMemoryIssueSearchIndex(self.projection)
        self.embedder = SpyEmbedder()
        self.queue = InMemoryJobQueue()
        self.use_case = ProcessIssueEvents(
            self.store, self.projection, self.index, self.embedder, self.queue
        )
        self._next_job = 0

    def job(self, payload: object, delivery_id: str, key: int | None = None) -> Job:
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        headers = {
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": delivery_id,
            "X-GitHub-Hook-Installation-Target-ID": "10",
        }
        asyncio.run(self.store.save(Delivery(headers=headers, body=body)))
        self._next_job += 1
        if key is None:
            key = payload["issue"]["id"] if isinstance(payload, dict) else 1
        return Job(self._next_job, ISSUE_JOB, key, delivery_id, None, 1)

    def process(self, *jobs: Job):
        return asyncio.run(self.use_case.process(jobs))


def test_an_event_is_projected_and_embedded() -> None:
    setup = Setup()

    result = setup.process(setup.job(issue_payload(issue_id=5, title="New"), "d-1"))

    assert result.done == (1,)
    assert result.failed == ()
    assert setup.projection.issues[5].title == "New"
    assert setup.index.indexed[5][0].title == "New"


def test_two_events_of_one_issue_make_one_embedding_of_the_newest() -> None:
    setup = Setup()
    older = setup.job(
        issue_payload(issue_id=5, title="Old", updated_at="2026-12-14T10:00:00Z"), "d-1"
    )
    newer = setup.job(
        issue_payload(issue_id=5, title="New", updated_at="2026-12-14T11:00:00Z"), "d-2"
    )

    result = setup.process(newer, older)  # the order of the jobs is not the order of the events

    assert set(result.done) == {older.id, newer.id}
    assert setup.projection.issues[5].title == "New"
    [call] = setup.embedder.calls
    assert len(call) == 1
    assert call[0].startswith("New")


def test_the_texts_of_many_issues_are_embedded_in_one_call() -> None:
    setup = Setup()
    jobs = [
        setup.job(issue_payload(issue_id=n, number=n, title=f"Title {n}"), f"d-{n}")
        for n in (1, 2, 3)
    ]

    setup.process(*jobs)

    [call] = setup.embedder.calls
    assert [text.split("\n")[0] for text in call] == ["Title 1", "Title 2", "Title 3"]


def test_an_event_that_does_not_change_the_text_makes_no_embedding() -> None:
    setup = Setup()
    setup.process(setup.job(issue_payload(issue_id=5, title="Same"), "d-1"))
    setup.embedder.calls.clear()

    # A later event with the same title and body: a label, a state, or a second delivery.
    result = setup.process(
        setup.job(
            issue_payload(
                issue_id=5, title="Same", state="closed", updated_at="2026-12-14T11:00:00Z"
            ),
            "d-2",
        )
    )

    assert result.failed == ()
    assert setup.embedder.calls == []
    assert setup.projection.issues[5].state == "closed"


def test_an_edited_title_is_embedded_again() -> None:
    setup = Setup()
    setup.process(setup.job(issue_payload(issue_id=5, title="Old"), "d-1"))
    setup.embedder.calls.clear()

    setup.process(
        setup.job(issue_payload(issue_id=5, title="New", updated_at="2026-12-14T11:00:00Z"), "d-2")
    )

    [call] = setup.embedder.calls
    assert call[0].startswith("New")
    assert setup.index.indexed[5][0].title == "New"


def test_a_failing_batch_is_tried_again_one_issue_at_a_time() -> None:
    setup = Setup()
    good = setup.job(issue_payload(issue_id=1, number=1, title="Good"), "d-1")
    bad = setup.job(issue_payload(issue_id=2, number=2, title="BAD text"), "d-2")

    result = setup.process(good, bad)

    assert result.done == (good.id,)
    assert result.failed == (bad.id,)
    assert 1 in setup.index.indexed
    assert 2 not in setup.index.indexed


def test_a_failing_projection_fails_only_its_issue() -> None:
    setup = Setup(FailingProjection())
    good = setup.job(issue_payload(issue_id=1, number=1, title="Good"), "d-1")
    bad = setup.job(issue_payload(issue_id=99, number=2, title="Other"), "d-2")

    result = setup.process(good, bad)

    assert result.done == (good.id,)
    assert result.failed == (bad.id,)
    assert 1 in setup.index.indexed


def test_a_missing_or_unreadable_event_is_done_because_a_new_try_would_not_help() -> None:
    setup = Setup()
    unreadable = setup.job(b"not json", "d-1", key=1)
    missing = Job(50, ISSUE_JOB, 2, "not-saved", None, 1)
    no_delivery = Job(51, ISSUE_JOB, 3, None, None, 1)

    result = setup.process(unreadable, missing, no_delivery)

    assert set(result.done) == {unreadable.id, 50, 51}
    assert result.failed == ()
    assert setup.embedder.calls == []


def test_a_pull_request_event_is_not_an_issue_event() -> None:
    from payloads import pr_payload

    setup = Setup()

    result = setup.process(setup.job(pr_payload(pr_id=5), "d-1", key=5))

    assert result.done == (1,)  # a job that cannot be read is done
    assert setup.projection.issues == {}


def test_only_a_new_or_changed_text_adds_an_issue_related_job() -> None:
    setup = Setup()

    def added() -> list[tuple[str, int]]:
        jobs = setup.queue.claim(100, timedelta(minutes=1))
        setup.queue.complete([job.id for job in jobs])
        return [(job.kind, job.key) for job in jobs]

    setup.process(setup.job(issue_payload(issue_id=5, title="New"), "d-1"))
    assert added() == [(ISSUE_RELATED_JOB, 5)]

    setup.process(setup.job(issue_payload(issue_id=5, title="New", labels=["bug"]), "d-2"))
    assert added() == []
