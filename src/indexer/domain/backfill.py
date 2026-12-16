"""Make a synthetic webhook delivery from a pull request of the GitHub REST API."""

import json
from typing import Any

from indexer.domain.delivery import Delivery
from indexer.domain.issue_snapshot import InvalidIssueEventError, parse_issue_event
from indexer.domain.pull_request_snapshot import (
    InvalidPullRequestEventError,
    parse_pull_request_event,
)

BACKFILL_ACTION = "backfill"
"""The `action` of a synthetic event. GitHub has no such action."""


def backfill_delivery(item: object) -> Delivery:
    """Make a `pull_request` delivery from one item of `GET /repos/{owner}/{repo}/pulls`.

    The item has the same fields as `pull_request` in a webhook payload, but it has no
    `repository` object. The repository is in `base.repo`. So the delivery has the same shape as
    a real one, and the projector reads it with the same parser (see ADR 0002).

    The delivery ID is made from the repository ID, the number and the `updated_at` of the pull
    request. So the same version of a pull request is saved once, and a rerun changes nothing.

    Raises `InvalidPullRequestEventError` if the item does not have the fields that we need.
    """
    if not isinstance(item, dict):
        raise InvalidPullRequestEventError("a pull request is not an object")
    base = item.get("base")
    repository = base.get("repo") if isinstance(base, dict) else None
    if not isinstance(repository, dict):
        raise InvalidPullRequestEventError("base.repo is missing or is not an object")
    payload: dict[str, Any] = {
        "action": BACKFILL_ACTION,
        "pull_request": item,
        "repository": repository,
    }
    snapshot = parse_pull_request_event(payload)  # check the fields now, not in the job
    version = int(snapshot.updated_at.timestamp())
    delivery_id = f"backfill-{snapshot.repository_id}-{snapshot.number}-{version}"
    return Delivery(
        headers={
            "x-github-event": "pull_request",
            "x-github-delivery": delivery_id,
            "x-github-hook-installation-target-id": str(snapshot.repository_id),
        },
        body=json.dumps(payload, separators=(",", ":")).encode(),
    )


def backfill_issue_delivery(item: object, repository: object) -> Delivery:
    """Make an `issues` delivery from one item of `GET /repos/{owner}/{repo}/issues`.

    The item has the same fields as `issue` in a webhook payload, but it has no `repository`
    object. The caller gives the repository object of `GET /repos/{owner}/{repo}`. So the delivery
    has the same shape as a real one, and the projector reads it with the same parser.

    The delivery ID is made from the repository ID, the number and the `updated_at` of the issue,
    with `issue` in it. So the same version of an issue is saved once, and an issue and a pull
    request of the same number do not have the same ID.

    Raises `InvalidIssueEventError` if the item does not have the fields that we need.
    """
    if not isinstance(item, dict):
        raise InvalidIssueEventError("an issue is not an object")
    if not isinstance(repository, dict):
        raise InvalidIssueEventError("the repository is not an object")
    payload: dict[str, Any] = {
        "action": BACKFILL_ACTION,
        "issue": item,
        "repository": repository,
    }
    snapshot = parse_issue_event(payload)  # check the fields now, not in the job
    version = int(snapshot.updated_at.timestamp())
    delivery_id = f"backfill-issue-{snapshot.repository_id}-{snapshot.number}-{version}"
    return Delivery(
        headers={
            "x-github-event": "issues",
            "x-github-delivery": delivery_id,
            "x-github-hook-installation-target-id": str(snapshot.repository_id),
        },
        body=json.dumps(payload, separators=(",", ":")).encode(),
    )
