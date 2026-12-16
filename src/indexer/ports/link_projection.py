"""The `LinkProjection` port: records the links that GitHub reports."""

from datetime import datetime
from typing import Protocol

from indexer.domain.link_event import LinkChange, Target
from indexer.domain.search import LinkType


class LinkProjection(Protocol):
    """Writes the links of origin `github`. An adapter matches this port by its shape."""

    async def apply(self, change: LinkChange, at: datetime) -> None:
        """Record a change that was received at `at`. A newer row does not change."""
        ...

    async def github_links(self, repository_id: int) -> dict[tuple[int, LinkType], set[Target]]:
        """Give the links of the repository that are recorded now, by (number, type)."""
        ...
