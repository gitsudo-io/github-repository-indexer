"""A job: one unit of work for the worker."""

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from indexer.domain.delivery import Delivery
from indexer.domain.search import ItemKind

MAX_ATTEMPTS = 8
"""A job that failed this many times stays in `failed` (see ADR 0020)."""

MAX_DELAY = timedelta(hours=1)
"""The longest wait before a failed job runs again."""

PULL_REQUEST_JOB = "pull_request"
"""The kind of a job that projects and indexes a pull request. Its key is the pull request ID."""

ISSUE_JOB = "issue"
"""The kind of a job that projects and indexes an issue. Its key is the issue ID."""

RELATED_JOB = "related"
"""The kind of a job that computes the related items of a pull request (its ID is the key)."""

ISSUE_RELATED_JOB = "issue_related"
"""The kind of a job that computes the related items of an issue (its ID is the key)."""

LINKS_JOB = "links"
"""The kind of a job that records links that GitHub reports. Its key is the repository ID, so
the link jobs of one repository never run at the same time."""

RELATED_JOBS = {ItemKind.PULL_REQUEST: RELATED_JOB, ItemKind.ISSUE: ISSUE_RELATED_JOB}
"""The related job of each kind of item. Such a job runs after the item was indexed, when its
title or body changed. It can also come from another item (a refresh job, see ADR 0014)."""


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
    error: str | None = None
    """Why jobs failed: the last error of the batch. It is kept with the failed jobs."""


def describe(error: BaseException) -> str:
    """The short text of an error, for `last_error`."""
    return f"{type(error).__name__}: {error}"[:500]


JOB_EVENTS = {
    "pull_request": ("pull_request", PULL_REQUEST_JOB),
    "issues": ("issue", ISSUE_JOB),
    "issue_relates_to": ("repository", LINKS_JOB),
    "links": ("repository", LINKS_JOB),
}
"""The events that get a job: the event name, then the key of its payload and the kind of job."""


def job_for(delivery: Delivery) -> tuple[str, int] | None:
    """The kind and the key of the job for a delivery: the ID of its pull request or issue.

    For a link event the ID is the one of the repository.

    Only an event in `JOB_EVENTS` gets a job. The result is None for any other event, and for an
    event whose body has no ID of the right type. The delivery is saved all the same.
    """
    entry = JOB_EVENTS.get(delivery.event or "")
    if entry is None:
        return None
    field, kind = entry
    try:
        payload = json.loads(delivery.body)
    except ValueError:
        return None
    item = payload.get(field) if isinstance(payload, dict) else None
    key = item.get("id") if isinstance(item, dict) else None
    if isinstance(key, int) and not isinstance(key, bool):
        return kind, key
    return None
