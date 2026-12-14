"""What a `pull_request` webhook payload tells us about a pull request."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any


class InvalidPullRequestEventError(ValueError):
    """The payload of a `pull_request` event does not have the fields that we need."""


@dataclass(frozen=True)
class PullRequestSnapshot:
    """The pull request, its repository and the owner of the repository, as of one event.

    Each `pull_request` event has the whole pull request, not only what changed. So one event
    is enough to make the row of the pull request. `updated_at` tells which of two events for
    the same pull request is newer.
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


def _time(obj: dict[str, Any], key: str) -> datetime:
    text = _field(obj, key, str)
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise InvalidPullRequestEventError(f"{key} is not a time: {text!r}") from None
    if value.tzinfo is None:
        raise InvalidPullRequestEventError(f"{key} has no time zone: {text!r}")
    return value


def _visibility(repository: dict[str, Any]) -> str:
    """`public`, `private` or `internal`. Old payloads only have the flag `private`."""
    visibility = repository.get("visibility")
    if visibility is None:
        visibility = "private" if repository.get("private") is True else "public"
    if visibility not in ("public", "private", "internal"):
        raise InvalidPullRequestEventError(f"repository.visibility is {visibility!r}")
    return visibility
