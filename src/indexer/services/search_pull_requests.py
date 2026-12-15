"""The use case that searches the pull requests."""

from indexer.domain.search import SearchFilters, SearchHit, SearchMode
from indexer.ports.embedder import Embedder
from indexer.ports.search_backend import SearchBackend


class SearchPullRequests:
    """Embeds the query when the mode needs it, and asks the backend."""

    def __init__(self, backend: SearchBackend, embedder: Embedder) -> None:
        self._backend = backend
        self._embedder = embedder

    async def search(
        self,
        query: str,
        *,
        mode: SearchMode = SearchMode.HYBRID,
        filters: SearchFilters = SearchFilters(),  # noqa: B008 (the value is frozen)
        limit: int = 10,
    ) -> list[SearchHit]:
        vector = None
        if mode is not SearchMode.LEXICAL:
            [vector] = await self._embedder.embed_queries([query])
        return await self._backend.search(query, vector, mode=mode, filters=filters, limit=limit)
