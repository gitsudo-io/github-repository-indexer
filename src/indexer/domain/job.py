"""A job: one unit of work for the worker."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Job:
    """A claimed job. It says which delivery to process, and for which key.

    `key` is the ID of the pull request. Jobs with the same key never run at the same time.
    `attempts` counts the claims of this job, including the current one.
    """

    id: int
    key: int
    delivery_id: str
    attempts: int
