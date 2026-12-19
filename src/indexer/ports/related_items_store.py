"""The `RelatedItemsStore` port: the related issues and pull requests that were computed."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from indexer.domain.search import ItemKind, SearchHit


@dataclass(frozen=True)
class StoredRelated:
    """A list that was computed: for which text (`content_hash`), when, and the hits."""

    content_hash: str
    computed_at: datetime
    hits: list[SearchHit]
    """In rank order. They have the current title and state of each related item."""


@dataclass(frozen=True)
class PendingSelection:
    """Which pending items `pending` gives. With no field set, it gives all of them.

    `repository` is `owner/name`. `items` is a list of (`kind`, `id`): only these items can be in
    the result (an item that has a current list is still left out). `after` and `before` limit the
    time when the item was created (the two bounds are not included). `first` and `last` keep the
    oldest or the newest items of
    those that are left. You can set only one of them. `direction` is the order of the result:
    `forward` is from the oldest item to the newest, and `backward` is from the newest to the
    oldest. It does not choose which items are in the result.
    """

    repository: str | None = None
    items: tuple[tuple[ItemKind, int], ...] = ()
    after: datetime | None = None
    before: datetime | None = None
    first: int | None = None
    last: int | None = None
    direction: Literal["forward", "backward"] = "forward"
    force: bool = False
    """Also give the items that have a current list (all the other limits still apply)."""

    def __post_init__(self) -> None:
        if self.direction not in ("forward", "backward"):
            raise ValueError(f"direction must be forward or backward, not {self.direction!r}")
        for name in ("first", "last"):
            value = getattr(self, name)
            if value is not None and value < 1:
                raise ValueError(f"{name} must be 1 or more, not {value}")
        if len(set(self.items)) != len(self.items):
            raise ValueError("an item is in the list of items more than once")
        if self.first is not None and self.last is not None:
            raise ValueError("first and last cannot be used together")
        if self.after is not None and self.before is not None and self.after >= self.before:
            raise ValueError("after must be earlier than before")


class RelatedItemsStore(Protocol):
    """Keeps the related items of each issue and pull request, for the text that they came from.

    A source is (`kind`, `id`). An adapter matches this port by its shape: it does not need to
    inherit from it.
    """

    async def get(self, kind: ItemKind, item_id: int) -> StoredRelated | None:
        """Give the stored list, or None if none was computed (an empty list is not None)."""
        ...

    async def save(
        self, kind: ItemKind, item_id: int, content_hash: str, hits: Sequence[SearchHit]
    ) -> None:
        """Replace the list of the item. All or none.

        `content_hash` is the hash of the text that the list was computed from. The item must be
        indexed (it has a search row): the adapter raises `LookupError` if it is not.
        """
        ...

    async def pending(
        self, limit: int, selection: PendingSelection | None = None
    ) -> list[tuple[ItemKind, int]]:
        """Give up to `limit` indexed items that have no list, or whose list was computed from
        another text than the current title and body. With `force` in the `selection`, give the
        indexed items that have a current list too.

        The items are in the order of their creation time (then kind and ID), the oldest first, or
        the newest first if the `selection` has the direction `backward`. With `first` or `last`,
        there are at most that many items. Raises `LookupError` if the repository of the
        selection is not known.
        """
        ...

    async def clear(self) -> None:
        """Delete all the lists. `pending` then gives every indexed item."""
        ...
