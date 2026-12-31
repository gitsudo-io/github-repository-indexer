"""A backfill job: read the issues and pull requests of one repository (see ADR 0020)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

ListName = Literal["pulls", "issues"]
"""A list of GitHub."""


@dataclass(frozen=True)
class BackfillRequest:
    """What to read from one repository."""

    owner: str
    name: str
    issues: bool = True
    pull_requests: bool = True
    since: datetime | None = None  # only the items that were updated on or after this
    item_limit: int | None = None  # at most this many of each kind

    @property
    def lists(self) -> list[ListName]:
        """The lists to read, in order."""
        lists: list[ListName] = []
        if self.issues:
            lists.append("issues")
        if self.pull_requests:
            lists.append("pulls")
        return lists


@dataclass(frozen=True)
class BackfillProgress:
    """Where a job continues."""

    name: ListName | None = None  # the list in progress; None: nothing was read
    cursor: str | None = None  # the URL of the next page; None is the first page
    queued: int = 0  # the items of this list that are queued


@dataclass(frozen=True)
class BackfillJob:
    """A claimed backfill job. `claim` counts the claims, and `failures` the failed tries since
    the last saved page."""

    id: int
    request: BackfillRequest
    progress: BackfillProgress
    claim: int
    failures: int
