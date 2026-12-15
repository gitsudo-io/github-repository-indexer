"""The `GitHubClient` port: reads data from the GitHub REST API."""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Protocol


class GitHubError(RuntimeError):
    """GitHub did not give the data (for example: not found, no access, or no more requests)."""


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
