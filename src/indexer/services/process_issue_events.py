"""The use case that a worker runs for a batch of issue jobs: project the events, then index."""

import asyncio
import json
import logging
from collections import defaultdict
from collections.abc import Sequence

from indexer.domain.issue_snapshot import (
    InvalidIssueEventError,
    IssueSnapshot,
    parse_issue_event,
)
from indexer.domain.job import ISSUE_RELATED_JOB, BatchResult, Job, describe
from indexer.ports.delivery_reader import DeliveryReader
from indexer.ports.embedder import Embedder
from indexer.ports.issue_projection import IssueProjection
from indexer.ports.issue_search_index import IssueSearchIndex
from indexer.ports.job_queue import JobQueue

logger = logging.getLogger("indexer.worker")


class ProcessIssueEvents:
    """Does the work of the jobs of a few issues (see ADR 0012).

    It follows the same steps and the same rules as `ProcessPullRequestEvents`. For each issue
    (the key of the jobs), it projects the newest event only: each event has the whole issue, and
    the older ones change nothing. Then it embeds, in one call, the texts that are new or changed.
    An issue whose text did not change is not embedded.

    A job whose event is missing or cannot be read is done: a new try would not help, and the
    delivery stays in the store. A job that fails because of an error (for example, the database
    is down) is in `failed`, so the worker can release it. If the embedding of the batch fails,
    each issue is tried alone, so one bad text does not stop the others.

    With a `queue`, an issue that was embedded gets a job `issue_related`, as a pull request gets a
    job `related`. If the job cannot be added, the error is logged, and
    `scripts/compute-related.py` makes the list.
    """

    def __init__(
        self,
        deliveries: DeliveryReader,
        projection: IssueProjection,
        index: IssueSearchIndex,
        embedder: Embedder,
        queue: JobQueue | None = None,
    ) -> None:
        self._deliveries = deliveries
        self._projection = projection
        self._index = index
        self._embedder = embedder
        self._queue = queue

    async def process(self, jobs: Sequence[Job]) -> BatchResult:
        by_key: dict[int, list[Job]] = defaultdict(list)
        for job in jobs:
            by_key[job.key].append(job)

        failed_keys: set[int] = set()
        error: str | None = None
        projected: list[int] = []
        for key, key_jobs in by_key.items():
            try:
                await self._project(key_jobs)
            except Exception as failure:
                logger.exception("Issue %s: the projection failed", key)
                error = describe(failure)
                failed_keys.add(key)
            else:
                projected.append(key)

        embedded: list[int] = []
        try:
            embedded = await self._embed(projected)
        except Exception:
            logger.exception("The embedding of the batch failed. Trying each issue alone.")
            for key in projected:
                try:
                    embedded.extend(await self._embed([key]))
                except Exception as failure:
                    logger.exception("Issue %s: the embedding failed", key)
                    error = describe(failure)
                    failed_keys.add(key)

        await self._enqueue_related(embedded)

        done = tuple(job.id for job in jobs if job.key not in failed_keys)
        failed = tuple(job.id for job in jobs if job.key in failed_keys)
        return BatchResult(done=done, failed=failed, error=error)

    async def _project(self, jobs: Sequence[Job]) -> None:
        """Apply the newest event of the jobs. The last job wins when the times are the same."""
        newest: IssueSnapshot | None = None
        for job in jobs:
            snapshot = await self._read(job)
            if snapshot is not None and (
                newest is None or snapshot.updated_at >= newest.updated_at
            ):
                newest = snapshot
        if newest is not None:
            await self._projection.apply(newest)

    async def _read(self, job: Job) -> IssueSnapshot | None:
        if job.delivery_id is None:
            logger.warning("Job %s: it has no delivery", job.id)
            return None
        delivery = await self._deliveries.get(job.delivery_id)
        if delivery is None:
            logger.warning("Job %s: delivery %s is not in the store", job.id, job.delivery_id)
            return None
        try:
            return parse_issue_event(json.loads(delivery.body))
        except (ValueError, InvalidIssueEventError) as error:
            logger.warning("Job %s: cannot read delivery %s: %s", job.id, job.delivery_id, error)
            return None

    async def _embed(self, issue_ids: Sequence[int]) -> list[int]:
        """Embed the issues whose text is new or changed. Give their IDs."""
        if not issue_ids:
            return []
        items = await self._index.stale_for(issue_ids)
        if not items:
            return []
        vectors = await self._embedder.embed_documents([item.text for item in items])
        await self._index.save(items, vectors)
        return [item.issue_id for item in items]

    async def _enqueue_related(self, issue_ids: Sequence[int]) -> None:
        queue = self._queue
        if queue is None:
            return
        for issue_id in issue_ids:
            try:
                # The queue is synchronous (it is made for the worker threads).
                await asyncio.to_thread(queue.enqueue, ISSUE_RELATED_JOB, issue_id)
            except Exception:
                logger.exception("Issue %s: cannot add the related job", issue_id)
