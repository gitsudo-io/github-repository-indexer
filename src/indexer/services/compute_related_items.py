"""The jobs `related` and `issue_related`: compute and store the related items of one item."""

import asyncio
import logging
from collections.abc import Sequence

from indexer.domain.job import RELATED_JOBS, BatchResult, Job, describe
from indexer.domain.search import ItemKind, SearchHit
from indexer.ports.job_queue import JobQueue
from indexer.ports.related_items_store import RelatedItemsStore
from indexer.ports.search_backend import SearchBackend
from indexer.services.find_related_items import (
    CACHED_CANDIDATES,
    CACHED_LIMIT,
    FindRelatedItems,
    text_hash,
)

logger = logging.getLogger("indexer.worker")

REFRESH = "refresh"
"""The key in the payload of a job that asks to compute a current list again."""


class ComputeRelatedItems:
    """Does the related jobs of one kind of item. A job has the ID of the item (its key).

    The list is the answer of the default request: the repository of the item, both kinds, the
    candidates of `CACHED_CANDIDATES`, reranked, the best `CACHED_LIMIT`. It is saved with the hash
    of the title and the body that it was computed from.

    There are two kinds of job (see ADR 0014):

    - **The job of the item** (no payload) is added when the item was embedded. It computes the
      list if the text is new or changed. Then, with a `queue`, it adds a refresh job for each
      item in the old and the new list: the change of this item can change their lists. This is
      how a new pull request reaches the list of the issue that it fixes.
    - **A refresh job** computes a current list again. It adds no more jobs, so there is no loop.
      An item with no current list is left alone: it has its own job, or
      `scripts/compute-related.py` makes its list.

    A job for an item that does not exist is done. A job that fails (for example, the database is
    down) is in `failed`, so the worker can release it. If a refresh job cannot be added, the error
    is logged.
    """

    def __init__(
        self,
        kind: ItemKind,
        backend: SearchBackend,
        store: RelatedItemsStore,
        finder: FindRelatedItems,
        queue: JobQueue | None = None,
    ) -> None:
        self._kind = kind
        self._backend = backend
        self._store = store
        self._finder = finder
        self._queue = queue

    async def process(self, jobs: Sequence[Job]) -> BatchResult:
        failed_keys: set[int] = set()
        error: str | None = None
        for key in dict.fromkeys(job.key for job in jobs):
            refreshes = [
                bool(job.payload and job.payload.get(REFRESH)) for job in jobs if job.key == key
            ]
            try:
                await self.compute(key, own=not all(refreshes), refresh=any(refreshes))
            except Exception as failure:
                logger.exception("The %s %s: the related items failed", self._kind, key)
                error = describe(failure)
                failed_keys.add(key)
        return BatchResult(
            done=tuple(job.id for job in jobs if job.key not in failed_keys),
            failed=tuple(job.id for job in jobs if job.key in failed_keys),
            error=error,
        )

    async def compute(self, item_id: int, *, own: bool = True, refresh: bool = False) -> bool:
        """Compute and save the list. Give False when it did nothing.

        `own`: the item itself asks (its text can be new). `refresh`: another item asks.
        """
        source = await self._backend.get_by_id(self._kind, item_id)
        if source is None:
            logger.warning("The %s %s: not found, no related items", self._kind, item_id)
            return False
        current = text_hash(source)
        stored = await self._store.get(self._kind, item_id)
        changed = stored is None or stored.content_hash != current
        if changed and not own:
            return False
        if not changed and not refresh:
            return False
        hits = await self._finder.related_to(
            source, limit=CACHED_LIMIT, candidates=CACHED_CANDIDATES, rerank=True
        )
        await self._store.save(self._kind, item_id, current, hits)
        if changed:
            await self._refresh([*(stored.hits if stored else []), *hits])
        return True

    async def _refresh(self, neighbours: Sequence[SearchHit]) -> None:
        queue = self._queue
        if queue is None:
            return
        for kind, item_id in dict.fromkeys((hit.kind, hit.id) for hit in neighbours):
            try:
                # The queue is synchronous (it is made for the worker threads).
                await asyncio.to_thread(
                    queue.enqueue, RELATED_JOBS[kind], item_id, payload={REFRESH: True}
                )
            except Exception:
                logger.exception("The %s %s: cannot add the refresh job", kind, item_id)
