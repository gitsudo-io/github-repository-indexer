"""`JobRunner` adapter that uses Pykka actors. This is the only module that imports Pykka.

One `_Dispatcher` actor claims the jobs, only when a `_Worker` actor is free, and gives it the
whole claim as one batch (ADR 0016). So no job waits in a mailbox while its lease runs out. The
order and the exclusion come from the claim rules of the queue (ADR 0008), not from the actors.

An actor must not raise from `on_receive`: Pykka would stop it. So each handler here catches its
errors, writes them in the log, and goes on.
"""

import asyncio
import contextlib
import logging
import threading
from collections import defaultdict, deque
from collections.abc import Callable, Sequence

import pykka

from indexer.domain.job import BatchResult, Job, describe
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
        free: Callable[[pykka.ActorRef], None],
    ) -> None:
        super().__init__()
        self._queue = queue
        self._handler_factory = handler_factory
        self._settings = settings
        self._free = free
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
        claimed = {job.id: job for job in message}
        try:
            for kind, jobs in by_kind.items():
                result = self._run(kind, jobs)
                if result.done:
                    self._queue.complete([claimed[job_id] for job_id in result.done])
                if result.failed:
                    failed = [claimed[job_id] for job_id in result.failed]
                    self._queue.release(failed, self._settings.retry_delay, result.error)
        except Exception:
            logger.exception("Could not save the result of a batch. The lease will end.")
        self._free(self.actor_ref)

    def _run(self, kind: str, jobs: list[Job]) -> BatchResult:
        """Give the jobs of one kind to their handler. A failure fails all of them."""
        ids = tuple(job.id for job in jobs)
        handler = (self._handlers or {}).get(kind)
        if handler is None or self._loop is None:
            logger.error("There is no handler for jobs of the kind %r", kind)
            return BatchResult(done=(), failed=ids, error=f"no handler for the kind {kind}")
        try:
            return self._loop.run_until_complete(handler.process(jobs))
        except Exception as error:
            logger.exception("A batch of %s jobs of the kind %r failed", len(jobs), kind)
            return BatchResult(done=(), failed=ids, error=describe(error))


class _Dispatcher(pykka.ThreadingActor):
    """Claims the jobs for the workers that are free."""

    def __init__(
        self,
        queue: JobQueue,
        workers: Sequence[pykka.ActorRef],
        settings: JobRunnerSettings,
    ) -> None:
        super().__init__()
        self._queue = queue
        self._idle = deque(workers)
        self._settings = settings
        self._claim_pending = False
        self._timers: set[threading.Timer] = set()

    def on_start(self) -> None:
        self._arm(self._settings.poll_interval.total_seconds(), POLL)

    def on_stop(self) -> None:
        for timer in list(self._timers):
            timer.cancel()

    def on_receive(self, message: str | pykka.ActorRef) -> None:
        try:
            if isinstance(message, pykka.ActorRef):  # this worker finished its batch
                self._idle.append(message)
                self._wake()
            elif message == POLL:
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
        """Claim one batch for each free worker, while there are jobs."""
        self._claim_pending = False
        while self._idle:
            jobs = self._queue.claim(self._settings.max_keys, self._settings.lease)
            if not jobs:
                return
            worker = self._idle.popleft()
            try:
                worker.tell(jobs)
            except pykka.ActorDeadError:
                logger.error("A worker is not running")
                self._queue.release(jobs, self._settings.retry_delay, "a worker is not running")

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
            _Worker.start(self._queue, self._handler_factory, self._settings, self._free)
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

    def _free(self, worker: pykka.ActorRef) -> None:
        dispatcher = self._dispatcher
        if dispatcher is None:
            return
        with contextlib.suppress(pykka.ActorDeadError):
            dispatcher.tell(worker)

    def stop(self) -> None:
        dispatcher, self._dispatcher = self._dispatcher, None
        if dispatcher is not None:
            dispatcher.stop()
        for worker in self._workers:
            worker.stop()
        self._workers = []
