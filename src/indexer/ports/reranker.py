"""The `Reranker` port: scores how well documents answer a query."""

from collections.abc import Sequence
from typing import Protocol


class Reranker(Protocol):
    """Reads a query and a document together, and says how relevant the document is.

    A reranker is slower than an embedder but more exact. Use it on a short list of candidates
    that a fast search found, not on the whole corpus.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def score(self, query: str, documents: Sequence[str]) -> list[float]:
        """Score each document for the query.

        An adapter must:

        - return one score for each document, in the same order. An empty sequence gives an
          empty list.
        - return scores from 0 to 1. A higher score means that the document is more relevant.
        - give the same score to the same query and document, no matter which other documents
          are in the batch.

        The adapter does not sort. The caller sorts the documents with the scores.
        """
        ...
