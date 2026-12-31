"""The use case that does one backfill job: read the pages, and queue each item."""

import asyncio
import logging
from datetime import timedelta
from typing import Any

from indexer.domain.backfill import backfill_delivery, backfill_issue_delivery
from indexer.domain.backfill_job import BackfillJob, BackfillProgress
from indexer.domain.issue_snapshot import InvalidIssueEventError
from indexer.domain.job import describe, job_for
from indexer.domain.pull_request_snapshot import InvalidPullRequestEventError
from indexer.ports.backfill_queue import BackfillQueue
from indexer.ports.delivery_store import DeliveryStoreWithJobs
from indexer.ports.github_client import GitHubClient, GitHubError, ListName

logger = logging.getLogger("indexer.backfill")

LEASE = timedelta(minutes=5)
"""The time for one page. Each saved page renews it."""


class RunBackfillJob:
    """Claims a backfill job and does it (see ADR 0020).

    It reads one page at a time, and queues each item as a synthetic event and a job, as
    `scripts/backfill.py` does (ADR 0002). Then it saves the progress. After a stop or a crash,
    the next claim reads the page that was not saved, again. That is safe: the same version of
    an item is saved once.
    """

    def __init__(
        self,
        queue: BackfillQueue,
        github: GitHubClient,
        store: DeliveryStoreWithJobs,
        *,
        lease: timedelta = LEASE,
    ) -> None:
        self._queue = queue
        self._github = github
        self._store = store
        self._lease = lease

    async def run_next(self) -> bool:
        """Claim one job and do it. Give False when no job can run."""
        job = await self._queue.claim(self._lease)
        if job is None:
            return False
        repository = f"{job.request.owner}/{job.request.name}"
        try:
            await self._run(job)
        except asyncio.CancelledError:
            await self._queue.give_back(job)
            raise
        except GitHubError as error:
            logger.warning("%s: the backfill failed: %s", repository, error)
            await self._queue.release(job, describe(error), permanent=error.permanent)
        except Exception as error:
            logger.exception("%s: the backfill failed", repository)
            await self._queue.release(job, describe(error))
        return True

    async def _run(self, job: BackfillJob) -> None:
        request = job.request
        lists = request.lists
        progress = job.progress
        if progress.name in lists:
            lists = lists[lists.index(progress.name) :]
        repository_object: dict[str, Any] = {}
        if "issues" in lists:
            repository_object = await self._github.get_repository(request.owner, request.name)
        for position, name in enumerate(lists):
            if progress.name != name:
                progress = BackfillProgress(name)
            cursor, queued = progress.cursor, progress.queued
            while True:
                items, cursor = await self._github.get_list_page(
                    request.owner, request.name, name, cursor, since=request.since
                )
                queued += await self._queue_items(job, name, items, repository_object, queued)
                full = request.item_limit is not None and queued >= request.item_limit
                if cursor is None or full:
                    break
                progress = BackfillProgress(name, cursor, queued)
                if not await self._queue.save_progress(job, progress, self._lease):
                    return  # another worker has the job now
            logger.info("%s/%s: queued %d %s", request.owner, request.name, queued, name)
            if position + 1 < len(lists):
                progress = BackfillProgress(lists[position + 1])
                if not await self._queue.save_progress(job, progress, self._lease):
                    return
        await self._queue.complete(job)

    async def _queue_items(
        self,
        job: BackfillJob,
        name: ListName,
        items: list[dict[str, Any]],
        repository_object: dict[str, Any],
        queued: int,
    ) -> int:
        """Queue the items of a page, up to the limit. Give the number that was queued."""
        limit = job.request.item_limit
        saved = 0
        for item in items:
            if name == "issues" and "pull_request" in item:
                continue  # GitHub puts the pull requests in the list of issues too
            if limit is not None and queued + saved >= limit:
                break
            try:
                delivery = (
                    backfill_delivery(item)
                    if name == "pulls"
                    else backfill_issue_delivery(item, repository_object)
                )
            except (InvalidPullRequestEventError, InvalidIssueEventError) as error:
                logger.warning("Backfill job %s: skipping an item: %s", job.id, error)
                continue
            entry = job_for(delivery)
            assert entry is not None  # the delivery was checked
            await self._store.save_with_job(delivery, *entry)
            saved += 1
        return saved
