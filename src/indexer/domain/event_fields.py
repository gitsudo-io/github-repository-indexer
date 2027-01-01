"""Readers for the parts of a webhook payload that all the event types share.

An event type (`pull_request`, `issues`) has its own snapshot type and its own parser. The
parsers use these functions for the owner, the repository, the labels, the author and the times.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any


class InvalidEventError(ValueError):
    """The payload of an event does not have the fields that we need."""


@dataclass(frozen=True)
class LabelSnapshot:
    """A label of a repository, as one event shows it."""

    id: int
    name: str
    color: str
    description: str | None


def object_field(parent: object, key: str) -> dict[str, Any]:
    value = parent.get(key) if isinstance(parent, dict) else None
    if not isinstance(value, dict):
        raise InvalidEventError(f"{key} is missing or is not an object")
    return value


def field[T](obj: dict[str, Any], key: str, kind: type[T], *, optional: bool = False) -> Any:
    value = obj.get(key)
    if value is None and optional:
        return None
    # `bool` is a kind of `int` in Python, but an ID is never a boolean.
    if not isinstance(value, kind) or isinstance(value, bool):
        raise InvalidEventError(f"{key} is missing or is not a {kind.__name__}")
    return value


def text_field(obj: dict[str, Any], key: str, *, optional: bool = False) -> Any:
    """A title or a body. Postgres `text` cannot hold U+0000, so each one is written as `\\x00`.

    The exact text stays in the saved event.
    """
    value = field(obj, key, str, optional=optional)
    return None if value is None else value.replace("\x00", "\\x00")


def time_field(obj: dict[str, Any], key: str, *, optional: bool = False) -> Any:
    text = field(obj, key, str, optional=optional)
    if text is None:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise InvalidEventError(f"{key} is not a time: {text!r}") from None
    if value.tzinfo is None:
        raise InvalidEventError(f"{key} has no time zone: {text!r}")
    return value


def author_login(item: dict[str, Any], name: str) -> str | None:
    """The login of the author. GitHub sends `user: null` for some deleted accounts.

    `name` is the name of the item (`pull_request`, `issue`), for the message of an error.
    """
    user = item.get("user")
    if user is None:
        return None
    if not isinstance(user, dict):
        raise InvalidEventError(f"{name}.user is not an object")
    return field(user, "login", str)


def labels_field(item: dict[str, Any], name: str) -> tuple[LabelSnapshot, ...]:
    """The full list of the labels of the item. The list is empty when the payload has none."""
    values = item.get("labels")
    if values is None:
        return ()
    if not isinstance(values, list):
        raise InvalidEventError(f"{name}.labels is not a list")
    labels: dict[int, LabelSnapshot] = {}
    for value in values:
        if not isinstance(value, dict):
            raise InvalidEventError("a label is not an object")
        label = LabelSnapshot(
            id=field(value, "id", int),
            name=field(value, "name", str),
            color=field(value, "color", str),
            description=field(value, "description", str, optional=True),
        )
        labels[label.id] = label  # a label that is listed twice counts once
    return tuple(labels.values())


def visibility(repository: dict[str, Any]) -> str:
    """`public`, `private` or `internal`. Old payloads only have the flag `private`."""
    value = repository.get("visibility")
    if value is None:
        value = "private" if repository.get("private") is True else "public"
    if value not in ("public", "private", "internal"):
        raise InvalidEventError(f"repository.visibility is {value!r}")
    return value
