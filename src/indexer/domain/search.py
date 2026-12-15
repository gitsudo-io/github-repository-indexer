"""What a search asks for, and what it finds."""

from dataclasses import dataclass
from enum import StrEnum


class SearchMode(StrEnum):
    HYBRID = "hybrid"  # lexical and dense results, fused with RRF
    LEXICAL = "lexical"  # words (full-text search)
    DENSE = "dense"  # meaning (the embedding of the query)


@dataclass(frozen=True)
class SearchFilters:
    """Only the pull requests that match all the filters that are set.

    `repository` is `owner/name`. `labels` are names: a pull request must have all of them.
    """

    repository: str | None = None
    state: str | None = None
    labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class SearchHit:
    """One pull request that a search found. A higher `score` is a better match.

    The scores of two modes, or of two searches, are not comparable.
    """

    pull_request_id: int
    number: int
    title: str
    state: str
    repository: str
    score: float
    snippet: str

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repository}/pull/{self.number}"
