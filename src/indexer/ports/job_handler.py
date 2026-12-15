"""The `JobHandler` port: the work that a runner does for a batch of jobs."""

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Protocol

from indexer.domain.job import BatchResult, Job


class JobHandler(Protocol):
    """Does the work of the jobs of one claim.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def process(self, jobs: Sequence[Job]) -> BatchResult:
        """Do the jobs, and say which are done and which failed. It must not raise for a job that
        failed: it puts the job in `failed`. A runner treats an exception as a failure of all
        the jobs."""
        ...


JobHandlers = Mapping[str, JobHandler]
"""The handler of each kind of job. A batch has the jobs of one kind at a time."""

JobHandlerFactory = Callable[[], AbstractAsyncContextManager[JobHandlers]]
"""Makes the handlers inside the event loop of the worker thread that will use them.

A handler can hold things that belong to one event loop (for example, a connection pool). So each
worker thread makes its own handlers: it enters the context when the worker starts, and leaves
it when the worker stops.
"""
