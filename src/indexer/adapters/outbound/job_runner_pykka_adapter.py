"""`JobRunner` adapter that uses Pykka actors. This is the only module that imports Pykka.

One `_Dispatcher` actor claims the jobs. It gives the jobs of each key to the `_Worker` actor
`key % workers`, so a key always goes to the same worker, and a worker does its batches one after
the other. The order and the exclusion between processes come from the claim rules of the queue
(ADR 0008), not from the actors.

An actor must not raise from `on_receive`: Pykka would stop it. So each handler here catches its
errors, writes them in the log, and goes on.
"""

import asyncio
import contextlib
import logging
import threading
from collections import defaultdict
from collections.abc import Callable, Sequence

import pykka

from indexer.domain.job import BatchResult, Job
from indexer.ports.job_handler import JobHandler, JobHandlerFactory
from indexer.ports.job_queue import JobQueue
from indexer.ports.job_runner import JobRunnerSettings

logger = logging.getLogger("indexer.worker")

WAKE = "wake"
CLAIM = "claim"
POLL = "poll"


class _Worker(pykka.ThreadingActor):
    """Runs the batches that it gets, in its own event loop."""

    def __init__(
        self,
        queue: JobQueue,
        handler_factory: JobHandlerFactory,
        settings: JobRunnerSettings,
        notify: Callable[[], None],
    ) -> None:
        super().__init__()
        self._queue = queue
        self._handler_factory = handler_factory
        self._settings = settings
        self._notify = notify
        self._loop: asyncio.AbstractEventLoop | None = None
        self._context = None
        self._handler: JobHandler | None = None

    def on_start(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._context = self._handler_factory()
        self._handler = self._loop.run_until_complete(self._context.__aenter__())

    def on_stop(self) -> None:
        if self._loop is None:
            return
        try:
            if self._context is not None and self._handler is not None:
                self._loop.run_until_complete(self._context.__aexit__(None, None, None))
        except Exception:
            logger.exception("A worker could not close its handler")
        finally:
            self._loop.close()

    def on_receive(self, message: Sequence[Job]) -> None:
        jobs = list(message)
        try:
            assert self._loop is not None and self._handler is not None
            result = self._loop.run_until_complete(self._handler.process(jobs))
        except Exception:
            logger.exception("A batch of %s jobs failed", len(jobs))
            result = BatchResult(done=(), failed=tuple(job.id for job in jobs))
        try:
            if result.done:
                self._queue.complete(result.done)
            if result.failed:
                self._queue.release(result.failed, self._settings.retry_delay)
        except Exception:
            logger.exception("Could not save the result of a batch. The lease will end.")
        self._notify()


class _Dispatcher(pykka.ThreadingActor):
    """Claims the jobs and gives each key to its worker."""

    def __init__(
        self,
        queue: JobQueue,
        workers: Sequence[pykka.ActorRef],
        settings: JobRunnerSettings,
    ) -> None:
        super().__init__()
        self._queue = queue
        self._workers = list(workers)
        self._settings = settings
        self._claim_pending = False
        self._timers: set[threading.Timer] = set()

    def on_start(self) -> None:
        self._arm(self._settings.poll_interval.total_seconds(), POLL)

    def on_stop(self) -> None:
        for timer in list(self._timers):
            timer.cancel()

    def on_receive(self, message: str) -> None:
        try:
            if message == POLL:
                self._arm(self._settings.poll_interval.total_seconds(), POLL)
                self._wake()
            elif message == WAKE:
                self._wake()
            elif message == CLAIM:
                self._claim()
        except Exception:
            logger.exception("The dispatcher failed on %r", message)

    def _wake(self) -> None:
        """Claim after the debounce time, so that a burst of events is one batch."""
        if not self._claim_pending:
            self._claim_pending = True
            self._arm(self._settings.debounce.total_seconds(), CLAIM)

    def _claim(self) -> None:
        self._claim_pending = False
        jobs = self._queue.claim(self._settings.max_keys, self._settings.lease)
        if not jobs:
            return
        by_key: dict[int, list[Job]] = defaultdict(list)
        for job in jobs:
            by_key[job.key].append(job)
        for key, key_jobs in by_key.items():
            try:
                self._workers[key % len(self._workers)].tell(key_jobs)
            except pykka.ActorDeadError:
                logger.error("The worker for key %s is not running", key)
                self._queue.release([job.id for job in key_jobs], self._settings.retry_delay)
        # More keys can be waiting: look again at once. Keys that run now are not given twice.
        self.actor_ref.tell(CLAIM)

    def _arm(self, seconds: float, message: str) -> None:
        def send() -> None:
            self._timers.discard(timer)
            with contextlib.suppress(pykka.ActorDeadError):
                self.actor_ref.tell(message)

        timer = threading.Timer(seconds, send)
        timer.daemon = True
        self._timers.add(timer)
        timer.start()


class JobRunnerPykkaAdapter:
    """Runs the jobs of a queue with a dispatcher actor and `settings.workers` worker actors."""

    def __init__(
        self,
        queue: JobQueue,
        handler_factory: JobHandlerFactory,
        settings: JobRunnerSettings | None = None,
    ) -> None:
        self._queue = queue
        self._handler_factory = handler_factory
        self._settings = settings or JobRunnerSettings()
        self._dispatcher: pykka.ActorRef | None = None
        self._workers: list[pykka.ActorRef] = []

    def start(self) -> None:
        if self._dispatcher is not None:
            raise RuntimeError("The runner is already started.")
        self._workers = [
            _Worker.start(self._queue, self._handler_factory, self._settings, self.notify)
            for _ in range(self._settings.workers)
        ]
        self._dispatcher = _Dispatcher.start(self._queue, self._workers, self._settings)
        self.notify()  # jobs may be waiting from an earlier run

    def notify(self) -> None:
        dispatcher = self._dispatcher
        if dispatcher is None:
            return
        with contextlib.suppress(pykka.ActorDeadError):
            dispatcher.tell(WAKE)

    def stop(self) -> None:
        dispatcher, self._dispatcher = self._dispatcher, None
        if dispatcher is not None:
            dispatcher.stop()
        for worker in self._workers:
            worker.stop()
        self._workers = []
