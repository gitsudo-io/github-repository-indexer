"""The `PullRequestSearchIndex` port: the search data of the pull requests."""

from collections.abc import Sequence
from typing import Protocol

from indexer.domain.pull_request_search import IndexablePullRequest


class PullRequestSearchIndex(Protocol):
    """Keeps the search data (the text and the embedding) of the pull requests.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def stale(self, limit: int) -> list[IndexablePullRequest]:
        """Give up to `limit` pull requests that are not indexed, or that are out of date.

        A pull request is out of date when the `content_hash` of its current text is not the
        hash that was saved. A change of state or labels does not make it out of date.
        """
        ...

    async def stale_for(self, pull_request_ids: Sequence[int]) -> list[IndexablePullRequest]:
        """Give those of the given pull requests that are not indexed, or that are out of date.

        The rule is the same as for `stale`. Other pull requests are not in the result.
        """
        ...

    async def save(
        self, items: Sequence[IndexablePullRequest], vectors: Sequence[Sequence[float]]
    ) -> None:
        """Save the text and the vector of each item, in the same order.

        An adapter replaces the row that a pull request already has. It must save all or none.
        """
        ...
