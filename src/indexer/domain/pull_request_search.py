"""The text of a pull request that is indexed for search."""

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class IndexablePullRequest:
    """The parts of a pull request that the search uses."""

    pull_request_id: int
    title: str
    body: str | None

    @property
    def text(self) -> str:
        """The text that the embedder reads: the title, a blank line, and the body."""
        return f"{self.title}\n\n{self.body}" if self.body else self.title

    @property
    def content_hash(self) -> str:
        """The SHA-256 of the text. If it changes, the pull request must be indexed again."""
        return hashlib.sha256(self.text.encode()).hexdigest()
