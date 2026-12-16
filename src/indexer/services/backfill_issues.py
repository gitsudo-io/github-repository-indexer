"""The use case that saves the old issues of a repository as synthetic events."""

import logging
from datetime import datetime

from indexer.domain.backfill import backfill_issue_delivery
from indexer.domain.issue_snapshot import InvalidIssueEventError
from indexer.domain.job import job_for
from indexer.ports.delivery_store import DeliveryStoreWithJobs
from indexer.ports.github_client import GitHubClient
from indexer.services.backfill_pull_requests import BackfillResult

logger = logging.getLogger("indexer.backfill")


class BackfillIssues:
    """Reads the issues of a repository from GitHub and queues them for the jobs.

    It is the same as `BackfillPullRequests`, for issues. Each issue becomes a synthetic `issues`
    event and a job, saved in one transaction. Then the job runner projects and indexes the issue,
    as for a real event. The events stay the source of truth (ADR 0002).

    An issue item has no `repository` object, so the use case asks GitHub for it once.
    """

    def __init__(self, github: GitHubClient, store: DeliveryStoreWithJobs) -> None:
        self._github = github
        self._store = store

    async def run(
        self, owner: str, repository: str, *, since: datetime | None = None
    ) -> BackfillResult:
        repository_object = await self._github.get_repository(owner, repository)
        saved = skipped = 0
        async for item in self._github.list_issues(owner, repository, since=since):
            try:
                delivery = backfill_issue_delivery(item, repository_object)
            except InvalidIssueEventError as error:
                logger.warning("%s/%s: skipping an issue: %s", owner, repository, error)
                skipped += 1
                continue
            job = job_for(delivery)
            if job is None:  # cannot happen: `backfill_issue_delivery` checked the item
                skipped += 1
                continue
            await self._store.save_with_job(delivery, *job)
            saved += 1
        logger.info("%s/%s: queued %d issues, skipped %d", owner, repository, saved, skipped)
        return BackfillResult(saved=saved, skipped=skipped)
