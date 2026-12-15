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
