"""The contract of the `JobQueue` port, run against each adapter."""

import time
from collections.abc import Callable, Generator
from datetime import timedelta

import pytest
from fakes import InMemoryJobQueue
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg_pool import ConnectionPool

from indexer.adapters.outbound.job_queue_postgres_adapter import JobQueuePostgresAdapter
from indexer.ports.job_queue import JobQueue

KIND = "pull_request"
LEASE = timedelta(minutes=5)
NOW = timedelta(0)

QueueFactory = Callable[[int], JobQueue]


@pytest.fixture(
    params=[
        pytest.param("memory", id="memory"),
        pytest.param("postgres", id="postgres", marks=needs_postgres),
    ]
)
def make_queue(request: pytest.FixtureRequest) -> Generator[QueueFactory]:
    if request.param == "memory":
        yield lambda max_attempts: InMemoryJobQueue(max_attempts=max_attempts)
        return
    with fresh_database() as url:
        apply_migrations(url)
        pool: ConnectionPool = ConnectionPool(url, open=True)
        with pool:
            yield lambda max_attempts: JobQueuePostgresAdapter(pool, max_attempts=max_attempts)


@pytest.fixture
def queue(make_queue: QueueFactory) -> JobQueue:
    return make_queue(3)


def ids(jobs: list) -> list[int]:
    return [job.id for job in jobs]


def test_an_empty_queue_gives_no_jobs(queue: JobQueue) -> None:
    assert queue.claim(max_keys=10, lease=LEASE) == []


def test_a_claim_takes_all_the_jobs_of_a_key_in_order(queue: JobQueue) -> None:
    first = queue.enqueue(KIND, key=1, delivery_id="d-1")
    other = queue.enqueue(KIND, key=2, delivery_id="d-2")
    second = queue.enqueue(KIND, key=1, delivery_id="d-3")

    jobs = queue.claim(max_keys=1, lease=LEASE)

    assert ids(jobs) == [first, second]
    assert {job.key for job in jobs} == {1}
    assert [job.delivery_id for job in jobs] == ["d-1", "d-3"]
    assert [job.attempts for job in jobs] == [1, 1]
    assert ids(queue.claim(max_keys=1, lease=LEASE)) == [other]


def test_a_claim_takes_up_to_max_keys_keys_with_the_oldest_jobs_first(queue: JobQueue) -> None:
    for key in (3, 1, 2):
        queue.enqueue(KIND, key=key, delivery_id=f"d-{key}")

    jobs = queue.claim(max_keys=2, lease=LEASE)

    assert [job.key for job in jobs] == [3, 1]
    assert [job.key for job in queue.claim(max_keys=2, lease=LEASE)] == [2]


def test_a_running_key_is_not_given_again(queue: JobQueue) -> None:
    queue.enqueue(KIND, key=1, delivery_id="d-1")
    queue.claim(max_keys=1, lease=LEASE)
    queue.enqueue(KIND, key=1, delivery_id="d-2")

    assert queue.claim(max_keys=1, lease=LEASE) == []


def test_a_job_that_arrives_while_its_key_runs_waits_for_the_next_claim(queue: JobQueue) -> None:
    queue.enqueue(KIND, key=1, delivery_id="d-1")
    first = queue.claim(max_keys=1, lease=LEASE)
    late = queue.enqueue(KIND, key=1, delivery_id="d-2")

    queue.complete(first)

    assert ids(queue.claim(max_keys=1, lease=LEASE)) == [late]


def test_a_completed_job_does_not_come_back(queue: JobQueue) -> None:
    queue.enqueue(KIND, key=1, delivery_id="d-1")

    queue.complete(queue.claim(max_keys=1, lease=LEASE))

    assert queue.claim(max_keys=1, lease=LEASE) == []


def test_a_released_job_runs_again_with_one_more_attempt(queue: JobQueue) -> None:
    job_id = queue.enqueue(KIND, key=1, delivery_id="d-1")
    queue.release(queue.claim(max_keys=1, lease=LEASE), delay=NOW)

    jobs = queue.claim(max_keys=1, lease=LEASE)
    assert [(job.id, job.attempts) for job in jobs] == [(job_id, 2)]


def test_a_released_job_waits_for_its_delay(queue: JobQueue) -> None:
    queue.enqueue(KIND, key=1, delivery_id="d-1")

    queue.release(queue.claim(max_keys=1, lease=LEASE), delay=timedelta(hours=1))

    assert queue.claim(max_keys=1, lease=LEASE) == []


def test_a_job_fails_after_its_last_attempt(make_queue: QueueFactory) -> None:
    queue = make_queue(2)
    job_id = queue.enqueue(KIND, key=1, delivery_id="d-1")
    for _ in range(2):
        jobs = queue.claim(max_keys=1, lease=LEASE)
        assert ids(jobs) == [job_id]
        queue.release(jobs, delay=NOW)

    assert queue.claim(max_keys=1, lease=LEASE) == []


def test_a_failed_job_does_not_block_later_jobs_of_its_key(make_queue: QueueFactory) -> None:
    queue = make_queue(1)
    queue.enqueue(KIND, key=1, delivery_id="d-1")
    queue.release(queue.claim(max_keys=1, lease=LEASE), delay=NOW)

    later = queue.enqueue(KIND, key=1, delivery_id="d-2")

    assert ids(queue.claim(max_keys=1, lease=LEASE)) == [later]


def test_a_job_whose_lease_ended_is_given_again(queue: JobQueue) -> None:
    job_id = queue.enqueue(KIND, key=1, delivery_id="d-1")
    queue.claim(max_keys=1, lease=NOW)

    jobs = queue.claim(max_keys=1, lease=LEASE)

    assert [(job.id, job.attempts) for job in jobs] == [(job_id, 2)]


def test_a_job_whose_lease_ended_after_its_last_attempt_fails(make_queue: QueueFactory) -> None:
    queue = make_queue(1)
    queue.enqueue(KIND, key=1, delivery_id="d-1")
    queue.claim(max_keys=1, lease=NOW)

    assert queue.claim(max_keys=1, lease=LEASE) == []


def test_the_same_number_in_two_kinds_is_two_keys(queue: JobQueue) -> None:
    pull_request = queue.enqueue("pull_request", key=1, delivery_id="d-1")
    queue.claim(max_keys=1, lease=LEASE)
    repository = queue.enqueue("repository", key=1, delivery_id="d-2")

    assert ids(queue.claim(max_keys=10, lease=LEASE)) == [repository]
    assert pull_request not in ids(queue.claim(max_keys=10, lease=LEASE))


def test_a_job_keeps_its_kind_its_delivery_and_its_payload(queue: JobQueue) -> None:
    queue.enqueue("pull_request", key=1, delivery_id="d-1")
    queue.enqueue("backfill", key=2, payload={"repository": "o/r", "page": 3})

    first, second = queue.claim(max_keys=10, lease=LEASE)

    assert (first.kind, first.key, first.delivery_id, first.payload) == (
        "pull_request",
        1,
        "d-1",
        None,
    )
    assert (second.kind, second.key, second.delivery_id, second.payload) == (
        "backfill",
        2,
        None,
        {"repository": "o/r", "page": 3},
    )


def test_an_identical_pending_job_is_added_once(queue: JobQueue) -> None:
    first = queue.enqueue(KIND, key=1, delivery_id="d-1")
    again = queue.enqueue(KIND, key=1, delivery_id="d-1")
    other = queue.enqueue(KIND, key=1, delivery_id="d-2")
    refresh = queue.enqueue("related", key=1, payload={"refresh": True})
    queue.enqueue("related", key=1, payload={"refresh": True})
    own = queue.enqueue("related", key=1)

    assert again == first
    assert ids(queue.claim(max_keys=10, lease=LEASE)) == [first, other, refresh, own]


def test_an_identical_job_lets_a_waiting_retry_run_at_once(queue: JobQueue) -> None:
    job_id = queue.enqueue(KIND, key=1, delivery_id="d-1")
    queue.release(queue.claim(max_keys=1, lease=LEASE), delay=timedelta(hours=1))

    queue.enqueue(KIND, key=1, delivery_id="d-1")

    assert ids(queue.claim(max_keys=1, lease=LEASE)) == [job_id]


def test_a_released_job_is_dropped_when_an_identical_job_is_pending(queue: JobQueue) -> None:
    queue.enqueue(KIND, key=1, delivery_id="d-1")
    running = queue.claim(max_keys=1, lease=LEASE)
    pending = queue.enqueue(KIND, key=1, delivery_id="d-1")

    queue.release(running, delay=NOW, error="boom")

    assert ids(queue.claim(max_keys=1, lease=LEASE)) == [pending]


def test_an_old_claim_cannot_change_a_job_that_was_claimed_again(queue: JobQueue) -> None:
    queue.enqueue(KIND, key=1, delivery_id="d-1")
    old = queue.claim(max_keys=1, lease=NOW)
    new = queue.claim(max_keys=1, lease=LEASE)

    queue.complete(old)
    queue.release(old, delay=NOW)

    assert queue.claim(max_keys=1, lease=LEASE) == []
    queue.release(new, delay=NOW)
    assert [job.attempts for job in queue.claim(max_keys=1, lease=LEASE)] == [3]


def test_the_delay_doubles_with_each_attempt(queue: JobQueue) -> None:
    queue.enqueue(KIND, key=1, delivery_id="d-1")
    queue.release(queue.claim(max_keys=1, lease=LEASE), delay=NOW)
    second = queue.claim(max_keys=1, lease=LEASE)

    queue.release(second, delay=timedelta(milliseconds=300))

    time.sleep(0.4)  # longer than the base delay, shorter than the double
    assert queue.claim(max_keys=1, lease=LEASE) == []
    time.sleep(0.4)
    assert [job.attempts for job in queue.claim(max_keys=1, lease=LEASE)] == [3]
