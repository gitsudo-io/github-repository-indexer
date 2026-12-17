"""The `SearchBackend` port: finds the issues and pull requests that match a query."""

from collections.abc import Sequence
from typing import Protocol

from indexer.domain.search import ItemKind, SearchFilters, SearchHit, SearchMode


class SearchBackend(Protocol):
    """Searches the indexed issues and pull requests. An adapter matches this port by its shape."""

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
        `hybrid` modes need it. The `lexical` mode does not. An item that has no
        embedding yet is found only by the lexical part of a search. A query that has no word
        that the lexical search can use (for example only stop words) finds nothing in that part.
        """
        ...

    async def get(self, repository: str, number: int) -> SearchHit | None:
        """Give the issue or pull request `owner/name#number` (its `score` is 0), or None.

        The hit has the `body`. The caller can use it as the source of `similar`.
        """
        ...

    async def get_by_id(self, kind: ItemKind, item_id: int) -> SearchHit | None:
        """The same as `get`, with the kind and the ID of the item."""
        ...

    async def similar(
        self, kind: ItemKind, item_id: int, *, filters: SearchFilters, limit: int
    ) -> list[SearchHit]:
        """Give at most `limit` items that are like the given one, the best first.

        `filters.kind` is the kind of the results, not of the source. The result never has the
        source itself. The search compares the stored embedding of the source (it does not embed
        again), and the score is the cosine similarity. For a source with no embedding, the search
        is by some of its words, and the score is not a similarity. An unknown source gives an
        empty list.
        """
        ...
