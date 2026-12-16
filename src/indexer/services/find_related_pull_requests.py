"""The use case that finds the pull requests that are related to a given pull request."""

from dataclasses import replace

from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.domain.search import ItemKind, SearchFilters, SearchHit
from indexer.ports.related_pull_requests_store import RelatedPullRequestsStore
from indexer.ports.reranker import Reranker
from indexer.ports.search_backend import SearchBackend
from indexer.services.reranking_search_backend import hit_text

CANDIDATES = 50
"""The number of candidates that the search gives to the reranker."""

CACHED_CANDIDATES = 20
"""The number of candidates of the default request: the one that the stored lists answer."""

CACHED_LIMIT = 10
"""The number of results that a stored list has."""


def text_hash(source: SearchHit) -> str:
    """The hash of the title and the body of a pull request: the hash of its indexed text."""
    return IndexablePullRequest(source.id, source.title, source.body).content_hash


class FindRelatedPullRequests:
    """Finds candidates with `SearchBackend.similar`, and puts them in order with a `Reranker`.

    The `reranker` should have the task "judge whether this other pull request is related". Without
    a reranker, the order of the search stays. `score` is always the score of the search.
    `rerank_score` has the score of the reranker (None when there was no reranking).

    With a `store`, `cached` gives the list that a job computed before.
    """

    def __init__(
        self,
        backend: SearchBackend,
        reranker: Reranker | None = None,
        store: RelatedPullRequestsStore | None = None,
    ) -> None:
        self._backend = backend
        self._reranker = reranker
        self._store = store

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
        source = await self._get(repository, number)
        if source is None:
            return None
        return await self.related_to(
            source,
            filters=filters,
            any_repository=any_repository,
            limit=limit,
            candidates=candidates,
            rerank=rerank,
        )

    async def related_to(
        self,
        source: SearchHit,
        *,
        filters: SearchFilters = SearchFilters(),  # noqa: B008 (the value is frozen)
        any_repository: bool = False,
        limit: int = 10,
        candidates: int = CANDIDATES,
        rerank: bool = True,
    ) -> list[SearchHit]:
        """The same as `find`, for a source that the caller has already read."""
        if filters.repository is None and not any_repository:
            filters = replace(filters, repository=source.repository)
        filters = replace(filters, kind=ItemKind.PULL_REQUEST)
        hits = await self._backend.similar(
            source.kind, source.id, filters=filters, limit=max(limit, candidates)
        )
        if not rerank or self._reranker is None:
            return hits[:limit]
        scores = await self._reranker.score(hit_text(source), [hit_text(hit) for hit in hits])
        reranked = [
            replace(hit, rerank_score=score) for hit, score in zip(hits, scores, strict=True)
        ]
        reranked.sort(key=lambda hit: (-(hit.rerank_score or 0.0), hit.id))
        return reranked[:limit]

    async def _get(self, repository: str, number: int) -> SearchHit | None:
        source = await self._backend.get(repository, number)
        if source is None or source.kind != ItemKind.PULL_REQUEST:
            return None
        return source

    async def cached(self, repository: str, number: int, *, limit: int) -> list[SearchHit] | None:
        """Give the stored list of the default request (at most `limit` hits), or None.

        None means: there is no store, the pull request is unknown, no list was computed, or the
        list was computed from another title or body than the current one. The caller then
        computes the list with `find`.
        """
        if self._store is None:
            return None
        source = await self._get(repository, number)
        if source is None:
            return None
        stored = await self._store.get(source.id)
        if stored is None or stored.content_hash != text_hash(source):
            return None
        return stored.hits[:limit]
