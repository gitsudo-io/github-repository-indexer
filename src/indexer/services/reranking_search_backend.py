"""A `SearchBackend` that reranks the results of another `SearchBackend`."""

from collections.abc import Sequence
from dataclasses import replace

from indexer.domain.search import ItemKind, SearchFilters, SearchHit, SearchMode
from indexer.ports.reranker import Reranker
from indexer.ports.search_backend import SearchBackend

CANDIDATES = 10
"""The least number of results that the inner backend gives to the reranker."""

MAX_BODY_CHARS = 800
"""The reranker reads the title and this many characters of the body. A longer text is slow."""


def hit_text(hit: SearchHit) -> str:
    """The text that a reranker reads for a hit: the title and the start of the body."""
    return f"{hit.title}\n\n{hit.body[:MAX_BODY_CHARS]}".strip()


class RerankingSearchBackend:
    """Asks the inner backend for candidates, and sorts them with a `Reranker`.

    It is a `SearchBackend`, so the evaluation harness can measure it like any other variant.
    The `score` of a hit stays the score of the search. The `rerank_score` has the score of the
    reranker, and the hits are in the order of that score.
    """

    def __init__(
        self, backend: SearchBackend, reranker: Reranker, *, candidates: int = CANDIDATES
    ) -> None:
        self._backend = backend
        self._reranker = reranker
        self._candidates = candidates

    async def search(
        self,
        query: str,
        vector: Sequence[float] | None,
        *,
        mode: SearchMode,
        filters: SearchFilters,
        limit: int,
    ) -> list[SearchHit]:
        hits = await self._backend.search(
            query, vector, mode=mode, filters=filters, limit=max(limit, self._candidates)
        )
        scores = await self._reranker.score(query, [hit_text(hit) for hit in hits])
        reranked = [
            replace(hit, rerank_score=score) for hit, score in zip(hits, scores, strict=True)
        ]
        reranked.sort(key=lambda hit: (-(hit.rerank_score or 0.0), hit.kind, hit.id))
        return reranked[:limit]

    async def get(self, repository: str, number: int) -> SearchHit | None:
        return await self._backend.get(repository, number)

    async def get_by_id(self, kind: ItemKind, item_id: int) -> SearchHit | None:
        return await self._backend.get_by_id(kind, item_id)

    async def similar(
        self, kind: ItemKind, item_id: int, *, filters: SearchFilters, limit: int
    ) -> list[SearchHit]:
        return await self._backend.similar(kind, item_id, filters=filters, limit=limit)
