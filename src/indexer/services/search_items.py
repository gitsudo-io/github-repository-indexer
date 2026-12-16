"""The use case that searches the issues and pull requests."""

from indexer.domain.search import SearchFilters, SearchHit, SearchMode
from indexer.ports.embedder import Embedder
from indexer.ports.search_backend import SearchBackend


class SearchItems:
    """Embeds the query when the mode needs it, and asks the backend.

    With `rerank` (off by default), it asks `reranked_backend` instead: the same search, and then a
    reranker puts the best candidates in a better order. Without a `reranked_backend`, a search
    is never reranked.
    """

    def __init__(
        self,
        backend: SearchBackend,
        embedder: Embedder,
        reranked_backend: SearchBackend | None = None,
    ) -> None:
        self._backend = backend
        self._embedder = embedder
        self._reranked_backend = reranked_backend

    async def search(
        self,
        query: str,
        *,
        mode: SearchMode = SearchMode.HYBRID,
        filters: SearchFilters = SearchFilters(),  # noqa: B008 (the value is frozen)
        limit: int = 10,
        rerank: bool = False,
    ) -> list[SearchHit]:
        vector = None
        if mode is not SearchMode.LEXICAL:
            [vector] = await self._embedder.embed_queries([query])
        backend = self._reranked_backend if rerank and self._reranked_backend else self._backend
        return await backend.search(query, vector, mode=mode, filters=filters, limit=limit)
