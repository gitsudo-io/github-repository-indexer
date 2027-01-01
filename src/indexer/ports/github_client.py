"""The `GitHubClient` port: reads data from the GitHub REST API."""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Protocol

from indexer.domain.backfill_job import ListName as ListName


class GitHubError(RuntimeError):
    """GitHub did not give the data (for example: not found, no access, or no more requests).

    `permanent`: a later try would fail the same way (not found, or no access).
    """

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


class GitHubClient(Protocol):
    """Reads from GitHub. An adapter matches this port by its shape."""

    def list_pull_requests(
        self, owner: str, repository: str, *, since: datetime | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Give the pull requests of a repository, the most recently updated first.

        The items are the JSON objects of `GET /repos/{owner}/{repo}/pulls?state=all`. When
        `since` is set, the iterator stops at the first pull request that was updated before it.
        It raises `GitHubError` when GitHub refuses.
        """
        ...

    def list_issues(
        self, owner: str, repository: str, *, since: datetime | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Give the issues of a repository, the most recently updated first.

        The items are the JSON objects of `GET /repos/{owner}/{repo}/issues?state=all`. GitHub
        also puts the pull requests in that list: the iterator leaves them out. The rule for
        `since` and for `GitHubError` is the same as for `list_pull_requests`.
        """
        ...

    async def get_list_page(
        self,
        owner: str,
        repository: str,
        name: ListName,
        url: str | None = None,
        *,
        since: datetime | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Give one page of a list, and the URL of the next page (None after the last one).

        The list is in the order of creation, the newest first. Without `url`, it is the first
        page. The page of `issues` also has the pull requests. It raises `GitHubError` when
        GitHub refuses.

        With `since`, the list is in the order of the last update, and it ends before the first
        item that was updated before `since`. Give the same `since` for each page.
        """
        ...

    async def get_repository(self, owner: str, repository: str) -> dict[str, Any]:
        """Give the repository object of `GET /repos/{owner}/{repo}`.

        An item of the list of issues has no `repository` object, so the caller needs this one.
        It raises `GitHubError` when GitHub refuses.
        """
        ...

    def list_closing_links(
        self, owner: str, repository: str, *, manual_only: bool = False
    ) -> AsyncIterator[tuple[int, list[tuple[str, int]]]]:
        """Give each pull request: its number, and the issues that it closes.

        An issue is (`owner/name`, number). A pull request with no such link has an empty list.
        With `manual_only`, only the links that a person made by hand are given, and not those
        from closing keywords. GitHub needs a token for this.
        """
        ...

    def list_issue_relations(
        self, owner: str, repository: str
    ) -> AsyncIterator[tuple[int, list[tuple[str, int]]]]:
        """Give each issue: its number, and the issues that it "relates to".

        An issue with no such link has an empty list. It reads many issues with one request, and
        GitHub needs a token for it.
        """
        ...

    async def list_related_issues(
        self, owner: str, repository: str, number: int
    ) -> list[tuple[str, int]]:
        """Give the issues that the issue "relates to", as (`owner/name`, number)."""
        ...
