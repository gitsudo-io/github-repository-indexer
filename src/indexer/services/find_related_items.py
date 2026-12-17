"""The use case that finds the issues and pull requests that are related to one of them."""

from dataclasses import replace

from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.domain.search import ItemKind, SearchFilters, SearchHit
from indexer.ports.item_links import ItemLinks
from indexer.ports.related_items_store import RelatedItemsStore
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
    """The hash of the title and the body of an item: the hash of its indexed text.

    Issues and pull requests have the same rule.
    """
    return IndexablePullRequest(source.id, source.title, source.body).content_hash


class FindRelatedItems:
    """Finds candidates with `SearchBackend.similar`, and puts them in order with a `Reranker`.

    The `reranker` should have the task "judge whether this other item is related". Without
    a reranker, the order of the search stays. `score` is always the score of the search.
    `rerank_score` has the score of the reranker (None when there was no reranking).

    With a `store`, `cached` gives the list that a job computed before. With `links`, `find` and
    `cached` put the linked items first. `related_to` does not: it is the similarity only, which
    the jobs store.
    """

    def __init__(
        self,
        backend: SearchBackend,
        reranker: Reranker | None = None,
        store: RelatedItemsStore | None = None,
        links: ItemLinks | None = None,
    ) -> None:
        self._backend = backend
        self._reranker = reranker
        self._store = store
        self._links = links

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
        """Give the related items, the best first. None if `repository#number` is unknown.

        The source is an issue or a pull request. `filters.kind` is the kind of the results (None:
        both). The search is in the repository of the source, unless `filters.repository` is set
        or `any_repository` is true.
        """
        source = await self._backend.get(repository, number)
        if source is None:
            return None
        hits = await self.related_to(
            source,
            filters=filters,
            any_repository=any_repository,
            limit=limit,
            candidates=candidates,
            rerank=rerank,
        )
        return await self._with_links(source, hits, filters, limit)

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
        hits = await self._backend.similar(
            source.kind, source.id, filters=filters, limit=max(limit, candidates)
        )
        if not rerank or self._reranker is None:
            return hits[:limit]
        scores = await self._reranker.score(hit_text(source), [hit_text(hit) for hit in hits])
        reranked = [
            replace(hit, rerank_score=score) for hit, score in zip(hits, scores, strict=True)
        ]
        reranked.sort(key=lambda hit: (-(hit.rerank_score or 0.0), hit.kind, hit.id))
        return reranked[:limit]

    async def cached(self, repository: str, number: int, *, limit: int) -> list[SearchHit] | None:
        """Give the stored list of the default request (at most `limit` hits), or None.

        None means: there is no store, the item is unknown, no list was computed, or the
        list was computed from another title or body than the current one. The caller then
        computes the list with `find`.
        """
        if self._store is None:
            return None
        source = await self._backend.get(repository, number)
        if source is None:
            return None
        stored = await self._store.get(source.kind, source.id)
        if stored is None or stored.content_hash != text_hash(source):
            return None
        return await self._with_links(source, stored.hits, SearchFilters(), limit)

    async def _with_links(
        self, source: SearchHit, hits: list[SearchHit], filters: SearchFilters, limit: int
    ) -> list[SearchHit]:
        """Put the linked items first, then the similar ones, at most `limit`, each one once.

        `kind` and `state` of the filters apply to the linked items. The repository does not: a
        recorded link to another repository is shown.
        """
        if self._links is None:
            return hits[:limit]
        similar = {(hit.kind, hit.id): hit for hit in hits}
        linked: dict[tuple[ItemKind, int], SearchHit] = {}
        for hit in await self._links.linked(source.kind, source.id):
            if filters.kind not in (None, hit.kind) or filters.state not in (None, hit.state):
                continue
            key = (hit.kind, hit.id)
            found = similar.get(key, hit)  # keeps the scores of the search
            linked.setdefault(key, replace(found, link=hit.link))
        rest = [hit for key, hit in similar.items() if key not in linked]
        return [*linked.values(), *rest][:limit]
