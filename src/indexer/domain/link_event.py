"""The events that change the links that GitHub records.

There are two: the webhook event `issue_relates_to` (GitHub adds or removes one "relates to" pair),
and our synthetic event `links` (the backfill read all the links of one type that an item has).
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from indexer.domain.delivery import Delivery
from indexer.domain.event_fields import InvalidEventError, field, object_field
from indexer.domain.search import LinkType

RELATES_TO_EVENT = "issue_relates_to"
LINKS_EVENT = "links"
"""The name of our synthetic event. GitHub has no such event."""

Target = tuple[str, int]
"""An item that a link points to: `owner/name` in lower case, and the number."""


@dataclass(frozen=True)
class LinkReplacement:
    """All the links of one type that GitHub records for one item, at one time."""

    repository_id: int
    number: int
    type: LinkType
    targets: tuple[Target, ...]


@dataclass(frozen=True)
class LinkPair:
    """A "relates to" link between two issues of one repository was added or removed."""

    repository_id: int
    repository: str
    number: int
    related_number: int
    removed: bool


LinkChange = LinkReplacement | LinkPair


def parse_link_event(event: str, payload: object) -> LinkChange | None:
    """Read the payload of an `issue_relates_to` or a `links` event.

    The result is None for a delivery that we do not use: GitHub sends only one of the two
    issues when they are in two repositories. The backfill records those links.

    Raises `InvalidEventError` if a field is missing or has the wrong type.
    """
    if not isinstance(payload, dict):
        raise InvalidEventError("the payload is not an object")
    repository = object_field(payload, "repository")
    repository_id = field(repository, "id", int)
    if event == LINKS_EVENT:
        return _replacement(payload, repository_id)
    action = field(payload, "action", str)
    if action not in ("relates_to_added", "relates_to_removed"):
        raise InvalidEventError(f"action is {action!r}")
    assert isinstance(payload, dict)
    if not payload.get("related_issue") or not payload.get("issue"):
        return None
    return LinkPair(
        repository_id=repository_id,
        repository=field(repository, "full_name", str).lower(),
        number=field(object_field(payload, "issue"), "number", int),
        related_number=field(object_field(payload, "related_issue"), "number", int),
        removed=action == "relates_to_removed",
    )


def _replacement(payload: dict[str, Any], repository_id: int) -> LinkReplacement:
    targets = field(payload, "targets", list)
    try:
        type_ = LinkType(field(payload, "type", str))
    except ValueError:
        raise InvalidEventError("type is not a link type") from None
    return LinkReplacement(
        repository_id=repository_id,
        number=field(payload, "number", int),
        type=type_,
        targets=tuple(
            (field(t, "repository", str).lower(), field(t, "number", int)) for t in targets
        ),
    )


def links_delivery(
    repository_id: int,
    repository: str,
    number: int,
    type_: LinkType,
    targets: Iterable[Target],
    *,
    version: int,
) -> Delivery:
    """Make a synthetic `links` delivery. `version` makes its ID different from earlier ones."""
    payload = {
        "action": "backfill",
        "repository": {"id": repository_id, "full_name": repository},
        "number": number,
        "type": type_.value,
        "targets": [{"repository": r, "number": n} for r, n in sorted(targets)],
    }
    delivery_id = f"backfill-links-{repository_id}-{number}-{type_.value}-{version}"
    return Delivery(
        headers={
            "x-github-event": LINKS_EVENT,
            "x-github-delivery": delivery_id,
            "x-github-hook-installation-target-id": str(repository_id),
        },
        body=json.dumps(payload, separators=(",", ":")).encode(),
    )
