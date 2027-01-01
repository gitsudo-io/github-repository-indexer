"""The use case that reads from GitHub the links that the events do not tell us."""

import logging
import time
from collections.abc import AsyncIterator

from indexer.domain.job import job_for
from indexer.domain.link_event import links_delivery
from indexer.domain.search import LinkType
from indexer.ports.delivery_store import DeliveryStoreWithJobs
from indexer.ports.github_client import GitHubClient
from indexer.ports.link_projection import LinkProjection
from indexer.services.backfill_pull_requests import BackfillResult

logger = logging.getLogger("indexer.backfill")


class BackfillLinks:
    """Reads the links of a repository and queues an event for each item whose links changed.

    With a token (`token=True`), it reads the links made by hand between a pull request and an
    issue, and the "relates to" links of the issues, many items with one request. Without a
    token, GitHub does not give the links made by hand, and the "relates to" links take one
    request for each issue. It compares the links with the
    recorded links. For an item with a change it saves a synthetic `links` event with all its
    links of that type, and a job. The events stay the source of truth (ADR 0002).

    It saves each change when it reads it, so a run that stops keeps what it has read.

    The GitHub client must not skip unchanged pages: the use case needs the whole list.
    """

    def __init__(
        self,
        github: GitHubClient,
        store: DeliveryStoreWithJobs,
        links: LinkProjection,
        *,
        token: bool = True,
    ) -> None:
        self._github = github
        self._store = store
        self._links = links
        self._token = token

    async def run(self, owner: str, repository: str) -> BackfillResult:
        data = await self._github.get_repository(owner, repository)
        repository_id, full_name = data["id"], data["full_name"]
        recorded = await self._links.github_links(repository_id)

        saved = 0
        version = time.time_ns()
        async for number, type_, found in self._links_on_github(owner, repository):
            targets = {(r.lower(), n) for r, n in found}
            if targets == recorded.get((number, type_), set()):
                continue
            delivery = links_delivery(
                repository_id, full_name, number, type_, targets, version=version
            )
            job = job_for(delivery)
            assert job is not None  # a `links` event has a repository ID
            await self._store.save_with_job(delivery, *job)
            saved += 1
        logger.info("%s/%s: queued %d link changes", owner, repository, saved)
        return BackfillResult(saved=saved, skipped=0)

    async def _links_on_github(
        self, owner: str, repository: str
    ) -> AsyncIterator[tuple[int, LinkType, list[tuple[str, int]]]]:
        """Give the links of each item: its number, the type, and the targets."""
        if self._token:
            async for number, targets in self._github.list_closing_links(
                owner, repository, manual_only=True
            ):
                yield number, LinkType.CLOSES, targets
            async for number, targets in self._github.list_issue_relations(owner, repository):
                yield number, LinkType.RELATES_TO, targets
            return
        async for issue in self._github.list_issues(owner, repository):
            number = issue["number"]
            related = await self._github.list_related_issues(owner, repository, number)
            yield number, LinkType.RELATES_TO, related
