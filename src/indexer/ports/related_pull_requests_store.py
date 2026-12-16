"""The `RelatedPullRequestsStore` port: the related pull requests that were computed."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from indexer.domain.search import SearchHit


@dataclass(frozen=True)
class StoredRelated:
    """A list that was computed: for which text (`content_hash`), when, and the hits."""

    content_hash: str
    computed_at: datetime
    hits: list[SearchHit]
    """In rank order. They have the current title and state of each related pull request."""


class RelatedPullRequestsStore(Protocol):
    """Keeps the related pull requests of each pull request, for the text that they came from.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def get(self, pull_request_id: int) -> StoredRelated | None:
        """Give the stored list, or None if none was computed (an empty list is not None)."""
        ...

    async def save(
        self, pull_request_id: int, content_hash: str, hits: Sequence[SearchHit]
    ) -> None:
        """Replace the list of the pull request. All or none.

        `content_hash` is the hash of the text that the list was computed from. The pull request
        must be indexed (it has a search row): the adapter raises `LookupError` if it is not.
        """
        ...

    async def pending(self, limit: int) -> list[int]:
        """Give up to `limit` IDs of the indexed pull requests that have no list, or whose list
        was computed from another text than the current title and body."""
        ...

    async def clear(self) -> None:
        """Delete all the lists. `pending` then gives every indexed pull request."""
        ...
