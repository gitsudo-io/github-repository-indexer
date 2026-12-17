"""The `BackfillState` port: where a backfill in batches stopped."""

from dataclasses import dataclass
from typing import Protocol

from indexer.ports.github_client import ListName


@dataclass(frozen=True)
class BackfillPosition:
    """Where to continue in one list of one repository."""

    page: str | None = None  # the URL of the page to read; None is the first page
    last: int | None = None  # the number of the last item that was saved
    done: bool = False  # the whole list was read


class BackfillState(Protocol):
    """Keeps the positions. An adapter matches this port by its shape."""

    def load(self, owner: str, repository: str, name: ListName) -> BackfillPosition:
        """Give the saved position, or the start of the list when there is none."""
        ...

    def save(
        self, owner: str, repository: str, name: ListName, position: BackfillPosition
    ) -> None: ...
