"""The `BackfillQueue` port: the backfill jobs that wait, run or failed (see ADR 0020)."""

from datetime import timedelta
from typing import Protocol

from indexer.domain.backfill_job import BackfillJob, BackfillProgress, BackfillRequest


class BackfillQueue(Protocol):
    """A queue of backfill jobs. An adapter matches this port by its shape.

    A method that takes a claimed job changes nothing when the job was claimed again since, so
    a worker with an old claim cannot change it.
    """

    async def add(self, request: BackfillRequest) -> tuple[int, bool]:
        """Add a job. Give its ID, and True when it is new.

        A job with the same request that is pending or running is not added again.
        """
        ...

    async def claim(self, lease: timedelta) -> BackfillJob | None:
        """Take the oldest job that can run, or give None.

        At most one job of a repository runs at a time. A running job whose lease ended can be
        claimed again, and that counts as a failure.
        """
        ...

    async def save_progress(
        self, job: BackfillJob, progress: BackfillProgress, lease: timedelta
    ) -> bool:
        """Save the progress, set the failures to 0 and renew the lease.

        Give False when the claim is old: the caller must stop.
        """
        ...

    async def complete(self, job: BackfillJob) -> None:
        """Remove the job: it is done."""
        ...

    async def release(self, job: BackfillJob, error: str, *, permanent: bool = False) -> None:
        """Count a failure, and keep its error.

        The job waits (1 minute, doubled for each failure, at most `MAX_DELAY`). After
        `MAX_ATTEMPTS` failures, or with `permanent`, it becomes `failed`.
        """
        ...

    async def give_back(self, job: BackfillJob) -> None:
        """Make the job pending again at once, with no failure (the worker stops)."""
        ...
