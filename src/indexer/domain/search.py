"""What a search asks for, and what it finds."""

from dataclasses import dataclass
from enum import StrEnum


class SearchMode(StrEnum):
    HYBRID = "hybrid"  # lexical and dense results, fused with RRF
    LEXICAL = "lexical"  # words (full-text search)
    DENSE = "dense"  # meaning (the embedding of the query)


class ItemKind(StrEnum):
    """What an item is. The two kinds have separate ID spaces: an item is (`kind`, `id`).

    The `number` is unique in a repository across the two kinds.
    """

    PULL_REQUEST = "pull_request"
    ISSUE = "issue"


class LinkType(StrEnum):
    """A recorded link from one item to another, seen from the first."""

    CLOSES = "closes"  # the pull request closes the issue
    CLOSED_BY = "closed_by"  # the issue is closed by the pull request
    RELATES_TO = "relates_to"


@dataclass(frozen=True)
class SearchFilters:
    """Only the issues and pull requests that match all the filters that are set.

    `repository` is `owner/name`. `labels` are names: an item must have all of them. A `kind` of
    None means both kinds.
    """

    repository: str | None = None
    state: str | None = None
    labels: tuple[str, ...] = ()
    kind: ItemKind | None = None


@dataclass(frozen=True)
class SearchHit:
    """One issue or pull request that a search found. A higher `score` is a better match.

    The scores of two modes, or of two searches, are not comparable.
    """

    id: int
    kind: ItemKind
    number: int
    title: str
    state: str
    repository: str
    score: float
    snippet: str
    body: str = ""
    """The text of the item. A reranker reads it. The API does not show it."""
    rerank_score: float | None = None
    """The score of the reranker (0 to 1). None when the hit was not reranked."""
    link: LinkType | None = None
    """The recorded link to the source of `/find-related`, if there is one."""

    @property
    def url(self) -> str:
        path = "issues" if self.kind == ItemKind.ISSUE else "pull"
        return f"https://github.com/{self.repository}/{path}/{self.number}"
