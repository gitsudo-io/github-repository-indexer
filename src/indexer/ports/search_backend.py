"""The `SearchBackend` port: finds the pull requests that match a query."""

from collections.abc import Sequence
from typing import Protocol

from indexer.domain.search import SearchFilters, SearchHit, SearchMode


class SearchBackend(Protocol):
    """Searches the indexed pull requests. An adapter matches this port by its shape."""

    async def search(
        self,
        query: str,
        vector: Sequence[float] | None,
        *,
        mode: SearchMode,
        filters: SearchFilters,
        limit: int,
    ) -> list[SearchHit]:
        """Give at most `limit` hits, the best first.

        `vector` is the embedding of the query (from `Embedder.embed_queries`). The `dense` and
        `hybrid` modes need it. The `lexical` mode does not. A pull request that has no
        embedding yet is found only by the lexical part of a search. A query that has no word
        that the lexical search can use (for example only stop words) finds nothing in that part.
        """
        ...

    async def get(self, repository: str, number: int) -> SearchHit | None:
        """Give the pull request `owner/name` and `number` (its `score` is 0), or None.

        The hit has the `body`. The caller can use it as the source of `similar`.
        """
        ...

    async def get_by_id(self, pull_request_id: int) -> SearchHit | None:
        """The same as `get`, with the ID of the pull request."""
        ...

    async def similar(
        self, pull_request_id: int, *, filters: SearchFilters, limit: int
    ) -> list[SearchHit]:
        """Give at most `limit` pull requests that are like the given one, the best first.

        The result never has the pull request itself. The search uses the stored embedding (it
        does not embed again) and the words of the pull request, fused as in a hybrid search. A
        pull request with no embedding finds only by words. An unknown ID gives an empty list.
        """
        ...
