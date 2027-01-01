"""What an `issues` webhook payload tells us about an issue."""

from dataclasses import dataclass
from datetime import datetime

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
    "InvalidIssueEventError",
    "IssueSnapshot",
    "LabelSnapshot",
    "parse_issue_event",
]


class InvalidIssueEventError(InvalidEventError):
    """The payload of an `issues` event does not have the fields that we need."""


@dataclass(frozen=True)
class IssueSnapshot:
    """The issue, its repository and the owner of the repository, as of one event.

    Each `issues` event has the whole issue, not only what changed. So one event is enough to
    make the row of the issue. `updated_at` tells which of two events for the same issue is
    newer. `labels` is the full list of the labels that the issue has at that time (the list is
    empty when the payload has none).

    `issue_id` is the ID of the issue. It is not the ID of a pull request, even when the number
    is the same: an issue and a pull request share the number sequence of a repository, and
    nothing else.
    """

    owner_id: int
    owner_name: str
    owner_type: str
    repository_id: int
    repository_name: str
    repository_description: str | None
    repository_visibility: str
    issue_id: int
    number: int
    title: str
    body: str | None
    state: str
    created_at: datetime
    updated_at: datetime
    state_reason: str | None = None
    author_login: str | None = None
    closed_at: datetime | None = None
    html_url: str | None = None
    labels: tuple[LabelSnapshot, ...] = ()


def parse_issue_event(payload: object) -> IssueSnapshot:
    """Read the payload of an `issues` event.

    Raises `InvalidIssueEventError` if a field is missing or has the wrong type.
    """
    try:
        return _parse(payload)
    except InvalidIssueEventError:
        raise
    except InvalidEventError as error:
        raise InvalidIssueEventError(str(error)) from None


def _parse(payload: object) -> IssueSnapshot:
    issue = object_field(payload, "issue")
    repository = object_field(payload, "repository")
    owner = object_field(repository, "owner")

    state = field(issue, "state", str)
    if state not in ("open", "closed"):
        raise InvalidIssueEventError(f"issue.state is {state!r}")
    return IssueSnapshot(
        owner_id=field(owner, "id", int),
        owner_name=field(owner, "login", str),
        owner_type=field(owner, "type", str),
        repository_id=field(repository, "id", int),
        repository_name=field(repository, "name", str),
        repository_description=field(repository, "description", str, optional=True),
        repository_visibility=visibility(repository),
        issue_id=field(issue, "id", int),
        number=field(issue, "number", int),
        title=text_field(issue, "title"),
        body=text_field(issue, "body", optional=True),
        state=state,
        created_at=time_field(issue, "created_at"),
        updated_at=time_field(issue, "updated_at"),
        state_reason=field(issue, "state_reason", str, optional=True),
        author_login=author_login(issue, "issue"),
        closed_at=time_field(issue, "closed_at", optional=True),
        html_url=field(issue, "html_url", str, optional=True),
        labels=labels_field(issue, "issue"),
    )
