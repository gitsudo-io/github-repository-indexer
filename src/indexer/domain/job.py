"""A job: one unit of work for the worker."""

import json
from dataclasses import dataclass

from indexer.domain.delivery import Delivery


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
