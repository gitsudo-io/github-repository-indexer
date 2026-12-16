"""A job: one unit of work for the worker."""

import json
from dataclasses import dataclass
from typing import Any

from indexer.domain.delivery import Delivery

PULL_REQUEST_JOB = "pull_request"
"""The kind of a job that projects and indexes a pull request. Its key is the pull request ID."""

RELATED_JOB = "related"
"""The kind of a job that computes the related pull requests of a pull request (its ID is the key).
It runs after the pull request was indexed, and only when its title or body changed."""


@dataclass(frozen=True, slots=True)
class Job:
    """A claimed job: what to do (`kind`), to what (`key`), and the data it needs.

    Jobs with the same `kind` and `key` never run at the same time. A job has the `delivery_id`
    of its event, or a `payload`, or both. `attempts` counts the claims of this job, including
    the current one.
    """

    id: int
    kind: str
    key: int
    delivery_id: str | None
    payload: dict[str, Any] | None
    attempts: int


@dataclass(frozen=True)
class BatchResult:
    """The IDs of the jobs of a batch that are done, and of those that failed (try them again)."""

    done: tuple[int, ...]
    failed: tuple[int, ...]


def job_key(delivery: Delivery) -> int | None:
    """The key of the job for a delivery: the ID of its pull request.

    Only a `pull_request` event gets a job. The result is None for any other event, and for a
    `pull_request` event whose body has no pull request ID. The delivery is saved all the same.
    """
    if delivery.event != "pull_request":
        return None
    try:
        payload = json.loads(delivery.body)
    except ValueError:
        return None
    pull_request = payload.get("pull_request") if isinstance(payload, dict) else None
    key = pull_request.get("id") if isinstance(pull_request, dict) else None
    return key if isinstance(key, int) and not isinstance(key, bool) else None
