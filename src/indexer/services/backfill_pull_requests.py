"""The use case that saves the old pull requests of a repository as synthetic events."""

import logging
from dataclasses import dataclass
from datetime import datetime

from indexer.domain.backfill import backfill_delivery
from indexer.domain.job import job_for
from indexer.domain.pull_request_snapshot import InvalidPullRequestEventError
from indexer.ports.delivery_store import DeliveryStoreWithJobs
from indexer.ports.github_client import GitHubClient

logger = logging.getLogger("indexer.backfill")


@dataclass(frozen=True)
class BackfillResult:
    saved: int  # pull requests that got a synthetic event and a job
    skipped: int  # items that we could not read


class BackfillPullRequests:
    """Reads the pull requests of a repository from GitHub and queues them for the jobs.

    Each pull request becomes a synthetic `pull_request` event and a job, saved in one
    transaction. Then the job runner does the same as for a real event: it projects the
    pull request and indexes it. The events stay the source of truth (ADR 0002), so a
    rebuild of the tables keeps the backfilled pull requests.
    """

    def __init__(self, github: GitHubClient, store: DeliveryStoreWithJobs) -> None:
        self._github = github
        self._store = store

    async def run(
        self, owner: str, repository: str, *, since: datetime | None = None
    ) -> BackfillResult:
        saved = skipped = 0
        async for item in self._github.list_pull_requests(owner, repository, since=since):
            try:
                delivery = backfill_delivery(item)
            except InvalidPullRequestEventError as error:
                logger.warning("%s/%s: skipping a pull request: %s", owner, repository, error)
                skipped += 1
                continue
            job = job_for(delivery)
            if job is None:  # cannot happen: `backfill_delivery` checked the item
                skipped += 1
                continue
            await self._store.save_with_job(delivery, *job)
            saved += 1
        logger.info("%s/%s: queued %d pull requests, skipped %d", owner, repository, saved, skipped)
        return BackfillResult(saved=saved, skipped=skipped)
