"""The use case that backfills a part of a list, and continues from there the next time."""

import logging
from typing import Any

from indexer.domain.backfill import backfill_delivery, backfill_issue_delivery
from indexer.domain.issue_snapshot import InvalidIssueEventError
from indexer.domain.job import job_for
from indexer.domain.pull_request_snapshot import InvalidPullRequestEventError
from indexer.ports.backfill_state import BackfillPosition, BackfillState
from indexer.ports.delivery_store import DeliveryStoreWithJobs
from indexer.ports.github_client import GitHubClient, ListName
from indexer.services.backfill_pull_requests import BackfillResult

logger = logging.getLogger("indexer.backfill")


class BackfillBatch:
    """Queues at most `limit` pull requests or issues, the most recently created first.

    It saves the position after each page and when it reaches the limit. The next run continues
    from there. The events are the same as those of `BackfillPullRequests` and `BackfillIssues`,
    so an item that is read two times is saved once.

    The order is that of creation, because an update does not move an item in it. An item that
    was made after the first run is not read: a backfill with `since` reads it.
    """

    def __init__(
        self, github: GitHubClient, store: DeliveryStoreWithJobs, state: BackfillState
    ) -> None:
        self._github = github
        self._store = store
        self._state = state

    async def run(
        self, owner: str, repository: str, name: ListName, *, limit: int, restart: bool = False
    ) -> tuple[BackfillResult, bool]:
        """Give the result, and True when the whole list was read."""
        position = BackfillPosition() if restart else self._state.load(owner, repository, name)
        saved = skipped = 0
        repository_object: dict[str, Any] = {}
        if name == "issues" and not position.done:
            repository_object = await self._github.get_repository(owner, repository)
        while not position.done and saved < limit:
            items, next_page = await self._github.get_list_page(
                owner, repository, name, position.page
            )
            last = position.last
            for item in items:
                if name == "issues" and "pull_request" in item:
                    continue
                number = item.get("number")
                if last is not None and isinstance(number, int) and number >= last:
                    continue  # an earlier run saved it
                if saved >= limit:
                    position = BackfillPosition(position.page, position.last)
                    break
                try:
                    delivery = (
                        backfill_delivery(item)
                        if name == "pulls"
                        else backfill_issue_delivery(item, repository_object)
                    )
                except (InvalidPullRequestEventError, InvalidIssueEventError) as error:
                    logger.warning("%s/%s: skipping an item: %s", owner, repository, error)
                    skipped += 1
                    continue
                job = job_for(delivery)
                if job is None:  # cannot happen: the delivery was checked
                    skipped += 1
                    continue
                await self._store.save_with_job(delivery, *job)
                saved += 1
                position = BackfillPosition(position.page, number)
            else:
                position = BackfillPosition(next_page, position.last, done=next_page is None)
            self._state.save(owner, repository, name, position)
        return BackfillResult(saved=saved, skipped=skipped), position.done
