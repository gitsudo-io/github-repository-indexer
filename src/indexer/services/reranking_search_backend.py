"""A `SearchBackend` that reranks the results of another `SearchBackend`."""

from collections.abc import Sequence
from dataclasses import replace

from indexer.domain.search import SearchFilters, SearchHit, SearchMode
from indexer.ports.reranker import Reranker
from indexer.ports.search_backend import SearchBackend

CANDIDATES = 10
"""The least number of results that the inner backend gives to the reranker."""

MAX_BODY_CHARS = 800
"""The reranker reads the title and this many characters of the body. A longer text is slow."""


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
        scores = await self._reranker.score(query, [self._text(hit) for hit in hits])
        reranked = [
            replace(hit, rerank_score=score) for hit, score in zip(hits, scores, strict=True)
        ]
        reranked.sort(key=lambda hit: (-(hit.rerank_score or 0.0), hit.pull_request_id))
        return reranked[:limit]

    @staticmethod
    def _text(hit: SearchHit) -> str:
        return f"{hit.title}\n\n{hit.body[:MAX_BODY_CHARS]}".strip()
