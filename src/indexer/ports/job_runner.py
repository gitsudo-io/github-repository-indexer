"""The `JobRunner` port: runs the jobs of a `JobQueue` in the background (see ADR 0009)."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol


@dataclass(frozen=True)
class JobRunnerSettings:
    """How a runner works. The defaults are for a small prototype."""

    workers: int = 2
    """The number of workers. A key always goes to the same worker."""
    max_keys: int = 16
    """The most keys (pull requests) that one claim takes, and so the most texts in one batch."""
    debounce: timedelta = timedelta(milliseconds=100)
    """The time to wait after a wake-up before a claim, so that a burst of events is one batch."""
    poll_interval: timedelta = timedelta(seconds=5)
    """The runner claims at least this often, also when nobody called `notify`."""
    lease: timedelta = timedelta(minutes=5)
    """The time that a worker has for a batch. After it, the jobs can be claimed again."""
    retry_delay: timedelta = timedelta(seconds=30)
    """The time that a failed job waits before it runs again."""


class JobRunner(Protocol):
    """Starts workers that claim the jobs of a queue and run them.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    def start(self) -> None:
        """Start the workers. Call it once."""
        ...

    def notify(self) -> None:
        """Say that a job may be waiting. It never waits for the work, and it is safe to call
        from any thread, also before `start` and after `stop` (then it does nothing)."""
        ...

    def stop(self) -> None:
        """Stop the workers. The batch that a worker is doing finishes first. Safe to call twice."""
        ...
