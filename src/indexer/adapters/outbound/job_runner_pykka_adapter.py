"""`JobRunner` adapter that uses Pykka actors. This is the only module that imports Pykka.

One `_Dispatcher` actor claims the jobs. It gives the jobs of each key (a kind and a key) to a
`_Worker` actor chosen by a stable hash of the key, so a key always goes to the same worker, and a
worker does its batches one after the other. The order and the exclusion between processes come
from the claim rules of the queue (ADR 0008), not from the actors.

An actor must not raise from `on_receive`: Pykka would stop it. So each handler here catches its
errors, writes them in the log, and goes on.
"""

import asyncio
import contextlib
import logging
import threading
import zlib
from collections import defaultdict
from collections.abc import Callable, Sequence

import pykka

from indexer.domain.job import BatchResult, Job
from indexer.ports.job_handler import JobHandlerFactory, JobHandlers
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
        self._handlers: JobHandlers | None = None

    def on_start(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._context = self._handler_factory()
        self._handlers = self._loop.run_until_complete(self._context.__aenter__())

    def on_stop(self) -> None:
        if self._loop is None:
            return
        try:
            if self._context is not None and self._handlers is not None:
                self._loop.run_until_complete(self._context.__aexit__(None, None, None))
        except Exception:
            logger.exception("A worker could not close its handler")
        finally:
            self._loop.close()

    def on_receive(self, message: Sequence[Job]) -> None:
        by_kind: dict[str, list[Job]] = defaultdict(list)
        for job in message:
            by_kind[job.kind].append(job)
        done: list[int] = []
        failed: list[int] = []
        for kind, jobs in by_kind.items():
            result = self._run(kind, jobs)
            done += result.done
            failed += result.failed
        try:
            if done:
                self._queue.complete(done)
            if failed:
                self._queue.release(failed, self._settings.retry_delay)
        except Exception:
            logger.exception("Could not save the result of a batch. The lease will end.")
        self._notify()

    def _run(self, kind: str, jobs: list[Job]) -> BatchResult:
        """Give the jobs of one kind to their handler. A failure fails all of them."""
        ids = tuple(job.id for job in jobs)
        handler = (self._handlers or {}).get(kind)
        if handler is None or self._loop is None:
            logger.error("There is no handler for jobs of the kind %r", kind)
            return BatchResult(done=(), failed=ids)
        try:
            return self._loop.run_until_complete(handler.process(jobs))
        except Exception:
            logger.exception("A batch of %s jobs of the kind %r failed", len(jobs), kind)
            return BatchResult(done=(), failed=ids)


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
        by_key: dict[tuple[str, int], list[Job]] = defaultdict(list)
        for job in jobs:
            by_key[(job.kind, job.key)].append(job)
        for (kind, key), key_jobs in by_key.items():
            # A stable number, so that a key always goes to the same worker.
            worker = zlib.crc32(f"{kind}:{key}".encode()) % len(self._workers)
            try:
                self._workers[worker].tell(key_jobs)
            except pykka.ActorDeadError:
                logger.error("The worker for %s %s is not running", kind, key)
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
