"""What a `pull_request` webhook payload tells us about a pull request."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from indexer.domain.closing_keywords import closing_references
from indexer.domain.event_fields import (
    InvalidEventError,
    LabelSnapshot,
    author_login,
    field,
    labels_field,
    object_field,
    text_field,
    time_field,
    visibility,
)

__all__ = [
    "InvalidPullRequestEventError",
    "LabelSnapshot",
    "PullRequestSnapshot",
    "parse_pull_request_event",
]


class InvalidPullRequestEventError(InvalidEventError):
    """The payload of a `pull_request` event does not have the fields that we need."""


@dataclass(frozen=True)
class PullRequestSnapshot:
    """The pull request, its repository and the owner of the repository, as of one event.

    Each `pull_request` event has the whole pull request, not only what changed. So one event
    is enough to make the row of the pull request. `updated_at` tells which of two events for
    the same pull request is newer. `labels` is the full list of the labels that the pull request
    has at that time (the list is empty when the payload has none).
    """

    owner_id: int
    owner_name: str
    owner_type: str
    repository_id: int
    repository_name: str
    repository_description: str | None
    repository_visibility: str
    pull_request_id: int
    number: int
    title: str
    body: str | None
    state: str
    created_at: datetime
    updated_at: datetime
    draft: bool = False
    author_login: str | None = None
    merged_at: datetime | None = None
    closed_at: datetime | None = None
    base_ref: str | None = None
    head_ref: str | None = None
    html_url: str | None = None
    labels: tuple[LabelSnapshot, ...] = ()
    default_branch: str | None = None

    @property
    def closes(self) -> tuple[tuple[str, int], ...]:
        """The issues that the body closes, as (`owner/name`, number).

        GitHub reads the keywords only when the pull request targets the default branch.
        """
        if self.default_branch and self.base_ref != self.default_branch:
            return ()
        return closing_references(self.body, f"{self.owner_name}/{self.repository_name}")


def parse_pull_request_event(payload: object) -> PullRequestSnapshot:
    """Read the payload of a `pull_request` event.

    Raises `InvalidPullRequestEventError` if a field is missing or has the wrong type.
    """
    try:
        return _parse(payload)
    except InvalidPullRequestEventError:
        raise
    except InvalidEventError as error:
        raise InvalidPullRequestEventError(str(error)) from None


def _parse(payload: object) -> PullRequestSnapshot:
    pull_request = object_field(payload, "pull_request")
    repository = object_field(payload, "repository")
    owner = object_field(repository, "owner")

    state = field(pull_request, "state", str)
    if state not in ("open", "closed"):
        raise InvalidPullRequestEventError(f"pull_request.state is {state!r}")
    return PullRequestSnapshot(
        owner_id=field(owner, "id", int),
        owner_name=field(owner, "login", str),
        owner_type=field(owner, "type", str),
        repository_id=field(repository, "id", int),
        repository_name=field(repository, "name", str),
        repository_description=field(repository, "description", str, optional=True),
        repository_visibility=visibility(repository),
        pull_request_id=field(pull_request, "id", int),
        number=field(pull_request, "number", int),
        title=text_field(pull_request, "title"),
        body=text_field(pull_request, "body", optional=True),
        state=state,
        created_at=time_field(pull_request, "created_at"),
        updated_at=time_field(pull_request, "updated_at"),
        draft=_draft(pull_request),
        author_login=author_login(pull_request, "pull_request"),
        merged_at=time_field(pull_request, "merged_at", optional=True),
        closed_at=time_field(pull_request, "closed_at", optional=True),
        base_ref=field(object_field(pull_request, "base"), "ref", str),
        head_ref=field(object_field(pull_request, "head"), "ref", str),
        html_url=field(pull_request, "html_url", str),
        labels=labels_field(pull_request, "pull_request"),
        default_branch=field(repository, "default_branch", str, optional=True),
    )


def _draft(pull_request: dict[str, Any]) -> bool:
    """`draft` is a boolean. Old payloads and some API answers do not have it."""
    value = pull_request.get("draft")
    if value is None:
        return False
    if not isinstance(value, bool):
        raise InvalidPullRequestEventError("pull_request.draft is not a boolean")
    return value
