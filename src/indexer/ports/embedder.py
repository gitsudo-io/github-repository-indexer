"""The `Embedder` port: turns text into vectors for semantic search."""

from collections.abc import Sequence
from typing import Protocol


class Embedder(Protocol):
    """Turns texts into vectors.

    An adapter matches this port by its shape: it does not need to inherit from it.

    Documents and queries are embedded in different ways, so the port has one method for each.
    The vectors that come from the same embedder are comparable. Vectors from two different
    embedders are not.
    """

    @property
    def dimensions(self) -> int:
        """The length of each vector."""
        ...

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed texts that are to be searched (for example, the text of a pull request).

        An adapter must:

        - return one vector for each text, in the same order. An empty sequence gives an
          empty list.
        - return vectors that have `dimensions` numbers and a length of 1 (they are normalized),
          so that the dot product of two vectors is their cosine similarity.
        - give the same vector for the same text, no matter which other texts are in the batch.
        """
        ...

    async def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed the texts that a person types to search.

        The same rules apply as for `embed_documents`. A query vector can be different from the
        vector of the same text as a document, because a model can add an instruction to a query.
        """
        ...
