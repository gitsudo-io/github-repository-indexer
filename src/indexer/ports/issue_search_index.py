"""The `IssueSearchIndex` port: the search data of the issues."""

from collections.abc import Sequence
from typing import Protocol

from indexer.domain.issue_search import IndexableIssue


class IssueSearchIndex(Protocol):
    """Keeps the search data (the text and the embedding) of the issues.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def stale(self, limit: int) -> list[IndexableIssue]:
        """Give up to `limit` issues that are not indexed, or that are out of date.

        An issue is out of date when the `content_hash` of its current text is not the hash that
        was saved. A change of state or labels does not make it out of date.
        """
        ...

    async def stale_for(self, issue_ids: Sequence[int]) -> list[IndexableIssue]:
        """Give those of the given issues that are not indexed, or that are out of date.

        The rule is the same as for `stale`. Other issues are not in the result.
        """
        ...

    async def save(
        self, items: Sequence[IndexableIssue], vectors: Sequence[Sequence[float]]
    ) -> None:
        """Save the text and the vector of each item, in the same order.

        An adapter replaces the row that an issue already has. It must save all or none.
        """
        ...
