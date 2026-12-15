"""What a `pull_request` webhook payload tells us about a pull request."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any


class InvalidPullRequestEventError(ValueError):
    """The payload of a `pull_request` event does not have the fields that we need."""


@dataclass(frozen=True)
class LabelSnapshot:
    """A label of a repository, as one `pull_request` event shows it."""

    id: int
    name: str
    color: str
    description: str | None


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


def parse_pull_request_event(payload: object) -> PullRequestSnapshot:
    """Read the payload of a `pull_request` event.

    Raises `InvalidPullRequestEventError` if a field is missing or has the wrong type.
    """
    pull_request = _object(payload, "pull_request")
    repository = _object(payload, "repository")
    owner = _object(repository, "owner")

    state = _field(pull_request, "state", str)
    if state not in ("open", "closed"):
        raise InvalidPullRequestEventError(f"pull_request.state is {state!r}")
    return PullRequestSnapshot(
        owner_id=_field(owner, "id", int),
        owner_name=_field(owner, "login", str),
        owner_type=_field(owner, "type", str),
        repository_id=_field(repository, "id", int),
        repository_name=_field(repository, "name", str),
        repository_description=_field(repository, "description", str, optional=True),
        repository_visibility=_visibility(repository),
        pull_request_id=_field(pull_request, "id", int),
        number=_field(pull_request, "number", int),
        title=_field(pull_request, "title", str),
        body=_field(pull_request, "body", str, optional=True),
        state=state,
        created_at=_time(pull_request, "created_at"),
        updated_at=_time(pull_request, "updated_at"),
        draft=_draft(pull_request),
        author_login=_author_login(pull_request),
        merged_at=_time(pull_request, "merged_at", optional=True),
        closed_at=_time(pull_request, "closed_at", optional=True),
        base_ref=_field(_object(pull_request, "base"), "ref", str),
        head_ref=_field(_object(pull_request, "head"), "ref", str),
        html_url=_field(pull_request, "html_url", str),
        labels=_labels(pull_request),
    )


def _object(parent: object, key: str) -> dict[str, Any]:
    value = parent.get(key) if isinstance(parent, dict) else None
    if not isinstance(value, dict):
        raise InvalidPullRequestEventError(f"{key} is missing or is not an object")
    return value


def _field[T](obj: dict[str, Any], key: str, kind: type[T], *, optional: bool = False) -> Any:
    value = obj.get(key)
    if value is None and optional:
        return None
    # `bool` is a kind of `int` in Python, but an ID is never a boolean.
    if not isinstance(value, kind) or isinstance(value, bool):
        raise InvalidPullRequestEventError(f"{key} is missing or is not a {kind.__name__}")
    return value


def _time(obj: dict[str, Any], key: str, *, optional: bool = False) -> Any:
    text = _field(obj, key, str, optional=optional)
    if text is None:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise InvalidPullRequestEventError(f"{key} is not a time: {text!r}") from None
    if value.tzinfo is None:
        raise InvalidPullRequestEventError(f"{key} has no time zone: {text!r}")
    return value


def _draft(pull_request: dict[str, Any]) -> bool:
    """`draft` is a boolean. Old payloads and some API answers do not have it."""
    value = pull_request.get("draft")
    if value is None:
        return False
    if not isinstance(value, bool):
        raise InvalidPullRequestEventError("pull_request.draft is not a boolean")
    return value


def _author_login(pull_request: dict[str, Any]) -> str | None:
    """The login of the author. GitHub sends `user: null` for some deleted accounts."""
    user = pull_request.get("user")
    if user is None:
        return None
    if not isinstance(user, dict):
        raise InvalidPullRequestEventError("pull_request.user is not an object")
    return _field(user, "login", str)


def _labels(pull_request: dict[str, Any]) -> tuple[LabelSnapshot, ...]:
    values = pull_request.get("labels")
    if values is None:
        return ()
    if not isinstance(values, list):
        raise InvalidPullRequestEventError("pull_request.labels is not a list")
    labels: dict[int, LabelSnapshot] = {}
    for value in values:
        if not isinstance(value, dict):
            raise InvalidPullRequestEventError("a label is not an object")
        label = LabelSnapshot(
            id=_field(value, "id", int),
            name=_field(value, "name", str),
            color=_field(value, "color", str),
            description=_field(value, "description", str, optional=True),
        )
        labels[label.id] = label  # a label that is listed twice counts once
    return tuple(labels.values())


def _visibility(repository: dict[str, Any]) -> str:
    """`public`, `private` or `internal`. Old payloads only have the flag `private`."""
    visibility = repository.get("visibility")
    if visibility is None:
        visibility = "private" if repository.get("private") is True else "public"
    if visibility not in ("public", "private", "internal"):
        raise InvalidPullRequestEventError(f"repository.visibility is {visibility!r}")
    return visibility
