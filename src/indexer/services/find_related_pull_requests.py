"""The use case that finds the pull requests that are related to a given pull request."""

from dataclasses import replace

from indexer.domain.search import SearchFilters, SearchHit
from indexer.ports.reranker import Reranker
from indexer.ports.search_backend import SearchBackend
from indexer.services.reranking_search_backend import hit_text

CANDIDATES = 50
"""The number of candidates that the search gives to the reranker."""


class FindRelatedPullRequests:
    """Finds candidates with `SearchBackend.similar`, and puts them in order with a `Reranker`.

    The `reranker` should have the task "judge whether this other pull request is related". Without
    a reranker, the order of the search stays. `score` is always the score of the search.
    `rerank_score` has the score of the reranker (None when there was no reranking).
    """

    def __init__(self, backend: SearchBackend, reranker: Reranker | None = None) -> None:
        self._backend = backend
        self._reranker = reranker

    async def find(
        self,
        repository: str,
        number: int,
        *,
        filters: SearchFilters = SearchFilters(),  # noqa: B008 (the value is frozen)
        any_repository: bool = False,
        limit: int = 10,
        candidates: int = CANDIDATES,
        rerank: bool = True,
    ) -> list[SearchHit] | None:
        """Give the related pull requests, the best first. None if the pull request is unknown.

        The search is in the repository of the pull request, unless `filters.repository` is set
        or `any_repository` is true.
        """
        source = await self._backend.get(repository, number)
        if source is None:
            return None
        if filters.repository is None and not any_repository:
            filters = replace(filters, repository=source.repository)
        hits = await self._backend.similar(
            source.pull_request_id, filters=filters, limit=max(limit, candidates)
        )
        if not rerank or self._reranker is None:
            return hits[:limit]
        scores = await self._reranker.score(hit_text(source), [hit_text(hit) for hit in hits])
        reranked = [
            replace(hit, rerank_score=score) for hit, score in zip(hits, scores, strict=True)
        ]
        reranked.sort(key=lambda hit: (-(hit.rerank_score or 0.0), hit.pull_request_id))
        return reranked[:limit]
