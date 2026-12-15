"""The `JobQueue` port: the jobs that the worker must run (see ADR 0007 and ADR 0008)."""

from collections.abc import Sequence
from datetime import timedelta
from typing import Protocol

from indexer.domain.job import Job


class JobQueue(Protocol):
    """A queue of jobs that gives its jobs out by key.

    The methods are synchronous: the worker runs in threads (see ADR 0009). The webhook must
    save its job in the same transaction as the event, so it does not use `enqueue`. A later
    change gives it a store that writes both.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    def enqueue(self, key: int, delivery_id: str) -> int:
        """Add a pending job and return its ID. The job can run at once."""
        ...

    def claim(self, max_keys: int, lease: timedelta) -> list[Job]:
        """Take the pending jobs of up to `max_keys` different keys, and mark them as running.

        - A key is taken only if none of its jobs is running. Two callers never get the same key,
          also when they run in different processes.
        - For each key that is taken, all its jobs that can run now are returned.
        - The keys with the oldest jobs come first. The jobs are in the order they were added.
        - Each job gets one more attempt. A running job whose `lease` has ended counts as pending
          again (its worker crashed). If it has used all its attempts, it becomes `failed`
          and is not returned.
        - The result is empty when there is nothing to do.
        """
        ...

    def complete(self, job_ids: Sequence[int]) -> None:
        """Mark the given running jobs as done. Other jobs of the same key are not changed."""
        ...

    def release(self, job_ids: Sequence[int], delay: timedelta) -> None:
        """Give the given running jobs back, to run again after `delay`.

        A job that has used all its attempts becomes `failed` and does not run again.
        """
        ...
