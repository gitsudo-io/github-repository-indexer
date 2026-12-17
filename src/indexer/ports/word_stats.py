"""The `WordStats` port: how common each word is in a repository."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RefreshedRepository:
    repository: str  # `owner/name`
    documents: int  # the issues and pull requests that were counted
    words: int  # the distinct words


class WordStats(Protocol):
    """Counts the words. An adapter matches this port by its shape."""

    def refresh(self, repository: str | None = None) -> list[RefreshedRepository]:
        """Count again, for one repository (`owner/name`) or for all of them.

        It gives an empty list when the repository is not known.
        """
        ...
