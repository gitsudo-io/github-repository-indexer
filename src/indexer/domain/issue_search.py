"""The text of an issue that is indexed for search."""

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class IndexableIssue:
    """The parts of an issue that the search uses.

    The text and the hash follow the same rule as for `IndexablePullRequest`.
    """

    issue_id: int
    title: str
    body: str | None

    @property
    def text(self) -> str:
        """The text that the embedder reads: the title, a blank line, and the body."""
        return f"{self.title}\n\n{self.body}" if self.body else self.title

    @property
    def content_hash(self) -> str:
        """The SHA-256 of the text. If it changes, the issue must be indexed again."""
        return hashlib.sha256(self.text.encode()).hexdigest()
