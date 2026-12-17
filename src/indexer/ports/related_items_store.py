"""The `RelatedItemsStore` port: the related issues and pull requests that were computed."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from indexer.domain.search import ItemKind, SearchHit


@dataclass(frozen=True)
class StoredRelated:
    """A list that was computed: for which text (`content_hash`), when, and the hits."""

    content_hash: str
    computed_at: datetime
    hits: list[SearchHit]
    """In rank order. They have the current title and state of each related item."""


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

    async def pending(self, limit: int) -> list[tuple[ItemKind, int]]:
        """Give up to `limit` indexed items that have no list, or whose list was computed from
        another text than the current title and body."""
        ...

    async def clear(self) -> None:
        """Delete all the lists. `pending` then gives every indexed item."""
        ...
