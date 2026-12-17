"""The use case that reads from GitHub the links that the events do not tell us."""

import logging
import time

from indexer.domain.job import job_for
from indexer.domain.link_event import Target, links_delivery
from indexer.domain.search import LinkType
from indexer.ports.delivery_store import DeliveryStoreWithJobs
from indexer.ports.github_client import GitHubClient
from indexer.ports.link_projection import LinkProjection
from indexer.services.backfill_pull_requests import BackfillResult

logger = logging.getLogger("indexer.backfill")


class BackfillLinks:
    """Reads the links of a repository and queues an event for each item whose links changed.

    It reads the links made by hand between a pull request and an issue (`manual=True`, GitHub
    needs a token for this), and the "relates to" links of each issue. It compares them with the
    recorded links. For an item with a change it saves a synthetic `links` event with all its
    links of that type, and a job. The events stay the source of truth (ADR 0002).

    The GitHub client must not skip unchanged pages: the use case needs the whole list.
    """

    def __init__(
        self,
        github: GitHubClient,
        store: DeliveryStoreWithJobs,
        links: LinkProjection,
        *,
        manual: bool = True,
    ) -> None:
        self._github = github
        self._store = store
        self._links = links
        self._manual = manual

    async def run(self, owner: str, repository: str) -> BackfillResult:
        data = await self._github.get_repository(owner, repository)
        repository_id, full_name = data["id"], data["full_name"]
        recorded = await self._links.github_links(repository_id)

        found: dict[tuple[int, LinkType], set[Target]] = {}
        if self._manual:
            async for number, targets in self._github.list_closing_links(
                owner, repository, manual_only=True
            ):
                found[number, LinkType.CLOSES] = {(r.lower(), n) for r, n in targets}
        async for issue in self._github.list_issues(owner, repository):
            number = issue["number"]
            related = await self._github.list_related_issues(owner, repository, number)
            found[number, LinkType.RELATES_TO] = {(r.lower(), n) for r, n in related}

        saved = 0
        version = time.time_ns()
        for (number, type_), targets in found.items():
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
