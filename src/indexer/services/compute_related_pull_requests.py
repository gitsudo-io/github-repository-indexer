"""The job `related`: compute and store the related pull requests of a pull request."""

import logging
from collections.abc import Sequence

from indexer.domain.job import BatchResult, Job
from indexer.domain.search import ItemKind
from indexer.ports.related_pull_requests_store import RelatedPullRequestsStore
from indexer.ports.search_backend import SearchBackend
from indexer.services.find_related_pull_requests import (
    CACHED_CANDIDATES,
    CACHED_LIMIT,
    FindRelatedPullRequests,
    text_hash,
)

logger = logging.getLogger("indexer.worker")


class ComputeRelatedPullRequests:
    """Does the `related` jobs. A job has the ID of a pull request (its key).

    The list is the answer of the default request: the repository of the pull request, the
    candidates of `CACHED_CANDIDATES`, reranked, the best `CACHED_LIMIT`. It is saved with the hash
    of the title and the body that it was computed from. If the stored hash is already the hash of
    the current text, the job does nothing: a second job, or a change of something else (a label, a
    state), costs nothing.

    A job for a pull request that does not exist is done. A job that fails (for example, the
    database is down, or the pull request has no search row yet) is in `failed`, so the worker
    can release it.
    """

    def __init__(
        self,
        backend: SearchBackend,
        store: RelatedPullRequestsStore,
        finder: FindRelatedPullRequests,
    ) -> None:
        self._backend = backend
        self._store = store
        self._finder = finder

    async def process(self, jobs: Sequence[Job]) -> BatchResult:
        failed_keys: set[int] = set()
        for key in dict.fromkeys(job.key for job in jobs):
            try:
                await self.compute(key)
            except Exception:
                logger.exception("Pull request %s: the related pull requests failed", key)
                failed_keys.add(key)
        return BatchResult(
            done=tuple(job.id for job in jobs if job.key not in failed_keys),
            failed=tuple(job.id for job in jobs if job.key in failed_keys),
        )

    async def compute(self, pull_request_id: int, *, force: bool = False) -> bool:
        """Compute and save the list. Give False when it did nothing (the list was current)."""
        source = await self._backend.get_by_id(ItemKind.PULL_REQUEST, pull_request_id)
        if source is None:
            logger.warning("Pull request %s: not found, no related pull requests", pull_request_id)
            return False
        current = text_hash(source)
        stored = await self._store.get(pull_request_id)
        if not force and stored is not None and stored.content_hash == current:
            return False
        hits = await self._finder.related_to(
            source, limit=CACHED_LIMIT, candidates=CACHED_CANDIDATES, rerank=True
        )
        await self._store.save(pull_request_id, current, hits)
        return True
