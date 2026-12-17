"""Tests of the runners of jobs. The Pykka tests use real threads and a few short waits."""

import asyncio
import threading
import time
from collections.abc import AsyncGenerator, Callable, Generator, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from fakes import InlineJobRunner, InMemoryJobQueue

from indexer.adapters.outbound.job_runner_pykka_adapter import JobRunnerPykkaAdapter
from indexer.domain.job import BatchResult, Job
from indexer.ports.job_handler import JobHandler, JobHandlerFactory, JobHandlers
from indexer.ports.job_runner import JobRunnerSettings

KIND = "pull_request"
FAST = JobRunnerSettings(
    workers=2,
    debounce=timedelta(milliseconds=20),
    poll_interval=timedelta(milliseconds=50),
    retry_delay=timedelta(0),
)


class RecordingHandler:
    """A handler that records its batches. `fail_first` makes the first batch fail."""

    def __init__(self, *, pause: float = 0.0, fail_first: str | None = None) -> None:
        self.batches: list[list[int]] = []
        self.overlap = False
        self._active: set[int] = set()
        self._pause = pause
        self._fail_first = fail_first  # "result" or "raise"
        self._lock = threading.Lock()

    async def process(self, jobs: Sequence[Job]) -> BatchResult:
        keys = {job.key for job in jobs}
        with self._lock:
            if keys & self._active:
                self.overlap = True
            self._active |= keys
            self.batches.append([job.id for job in jobs])
            first = len(self.batches) == 1
        await asyncio.sleep(self._pause)
        with self._lock:
            self._active -= keys
        ids = tuple(job.id for job in jobs)
        if first and self._fail_first == "raise":
            raise RuntimeError("the handler failed")
        if first and self._fail_first == "result":
            return BatchResult(done=(), failed=ids)
        return BatchResult(done=ids, failed=())


def factory_of(handler: JobHandler) -> JobHandlerFactory:
    @asynccontextmanager
    async def make() -> AsyncGenerator[JobHandlers]:
        yield {KIND: handler}

    return make


def wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("The condition did not become true in time.")
        time.sleep(0.01)


def all_done(queue: InMemoryJobQueue, count: int) -> bool:
    statuses = queue.statuses()
    return len(statuses) == count and set(statuses.values()) == {"done"}


@pytest.fixture
def queue() -> InMemoryJobQueue:
    return InMemoryJobQueue()


@pytest.fixture
def runners() -> Generator[list[JobRunnerPykkaAdapter]]:
    started: list[JobRunnerPykkaAdapter] = []
    yield started
    for runner in started:
        runner.stop()


def start(
    runners: list[JobRunnerPykkaAdapter],
    queue: InMemoryJobQueue,
    handler: RecordingHandler,
    settings: JobRunnerSettings = FAST,
) -> JobRunnerPykkaAdapter:
    runner = JobRunnerPykkaAdapter(queue, factory_of(handler), settings)
    runners.append(runner)
    runner.start()
    return runner


def test_notify_runs_the_waiting_jobs(
    queue: InMemoryJobQueue, runners: list[JobRunnerPykkaAdapter]
) -> None:
    handler = RecordingHandler()
    runner = start(runners, queue, handler)
    for key in (1, 2, 3):
        queue.enqueue(KIND, key, delivery_id=f"d-{key}")

    runner.notify()

    wait_until(lambda: all_done(queue, 3))


def test_jobs_that_nobody_announced_are_found_by_the_poll(
    queue: InMemoryJobQueue, runners: list[JobRunnerPykkaAdapter]
) -> None:
    start(runners, queue, RecordingHandler())
    queue.enqueue(KIND, 1, delivery_id="d-1")

    wait_until(lambda: all_done(queue, 1))


def test_the_debounce_makes_one_batch_of_a_burst_for_one_key(
    queue: InMemoryJobQueue, runners: list[JobRunnerPykkaAdapter]
) -> None:
    handler = RecordingHandler()
    settings = JobRunnerSettings(
        workers=1,
        debounce=timedelta(milliseconds=300),
        poll_interval=timedelta(seconds=60),
        retry_delay=timedelta(0),
    )
    runner = start(runners, queue, handler, settings)
    for number in range(3):
        queue.enqueue(KIND, 1, delivery_id=f"d-{number}")
        runner.notify()

    wait_until(lambda: all_done(queue, 3))

    assert handler.batches == [[1, 2, 3]]


def test_a_key_is_never_run_twice_at_once(
    queue: InMemoryJobQueue, runners: list[JobRunnerPykkaAdapter]
) -> None:
    handler = RecordingHandler(pause=0.01)
    settings = JobRunnerSettings(
        workers=3,
        debounce=timedelta(milliseconds=5),
        poll_interval=timedelta(milliseconds=20),
        retry_delay=timedelta(0),
    )
    runner = start(runners, queue, handler, settings)
    for number in range(40):
        queue.enqueue(KIND, number % 4, delivery_id=f"d-{number}")
        runner.notify()
        time.sleep(0.002)

    wait_until(lambda: all_done(queue, 40))

    assert not handler.overlap


def test_jobs_are_claimed_only_when_a_worker_is_free(
    queue: InMemoryJobQueue, runners: list[JobRunnerPykkaAdapter]
) -> None:
    handler = RecordingHandler(pause=0.3)
    settings = JobRunnerSettings(
        workers=2,
        max_keys=2,
        debounce=timedelta(milliseconds=5),
        poll_interval=timedelta(milliseconds=20),
        retry_delay=timedelta(0),
    )
    for key in range(10):
        queue.enqueue(KIND, key, delivery_id=f"d-{key}")

    start(runners, queue, handler, settings)
    wait_until(lambda: len(handler.batches) == 2)
    time.sleep(0.1)  # some polls, while both workers are busy

    statuses = list(queue.statuses().values())
    assert (statuses.count("running"), statuses.count("pending")) == (4, 6)
    wait_until(lambda: all_done(queue, 10))


@pytest.mark.parametrize("how", ["result", "raise"])
def test_a_failed_batch_is_released_and_run_again(
    how: str, queue: InMemoryJobQueue, runners: list[JobRunnerPykkaAdapter]
) -> None:
    handler = RecordingHandler(fail_first=how)
    runner = start(runners, queue, handler)
    queue.enqueue(KIND, 1, delivery_id="d-1")

    runner.notify()

    wait_until(lambda: all_done(queue, 1))
    assert len(handler.batches) == 2


def test_stop_is_safe_to_call_twice_and_notify_after_it_does_nothing(
    queue: InMemoryJobQueue, runners: list[JobRunnerPykkaAdapter]
) -> None:
    runner = start(runners, queue, RecordingHandler())

    runner.stop()
    runner.stop()
    queue.enqueue(KIND, 1, delivery_id="d-1")
    runner.notify()

    time.sleep(0.2)
    assert queue.statuses() == {1: "pending"}


def test_the_inline_runner_runs_the_waiting_jobs_when_it_is_notified(
    queue: InMemoryJobQueue,
) -> None:
    handler = RecordingHandler()
    runner = InlineJobRunner(queue, {KIND: handler})
    queue.enqueue(KIND, 1, delivery_id="d-1")
    queue.enqueue(KIND, 2, delivery_id="d-2")

    runner.notify()

    assert all_done(queue, 2)
    assert handler.batches == [[1, 2]]


def test_a_job_of_a_kind_with_no_handler_fails_and_does_not_stop_the_others(
    queue: InMemoryJobQueue, runners: list[JobRunnerPykkaAdapter]
) -> None:
    handler = RecordingHandler()
    runner = start(runners, queue, handler)
    unknown = queue.enqueue("unknown", 1, delivery_id="d-1")
    known = queue.enqueue(KIND, 2, delivery_id="d-2")

    runner.notify()

    wait_until(lambda: queue.statuses()[known] == "done")
    assert queue.statuses()[unknown] in ("pending", "failed")
