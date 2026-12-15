"""Fakes of the ports, for tests. They keep everything in memory."""

import hashlib
import math
from collections.abc import Sequence

from indexer.domain.delivery import Delivery
from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.domain.pull_request_snapshot import PullRequestSnapshot


class InMemoryDeliveryStore:
    """A `DeliveryStore` that keeps the deliveries in a list."""

    def __init__(self) -> None:
        self.deliveries: list[Delivery] = []

    async def save(self, delivery: Delivery) -> list[str]:
        self.deliveries.append(delivery)
        return [f"memory:{delivery.target_id}/{len(self.deliveries)}"]


class InMemoryPullRequestProjection:
    """A `PullRequestProjection` that keeps the newest snapshot of each pull request."""

    def __init__(self) -> None:
        self.pull_requests: dict[int, PullRequestSnapshot] = {}

    async def apply(self, snapshot: PullRequestSnapshot) -> bool:
        current = self.pull_requests.get(snapshot.pull_request_id)
        if current is not None and current.updated_at > snapshot.updated_at:
            return False
        self.pull_requests[snapshot.pull_request_id] = snapshot
        return True


class HashEmbedder:
    """An `Embedder` that makes a vector from the words of a text, with no model.

    Each word adds to one place of the vector, chosen by a hash of the word. So texts that share
    words have vectors that are close, and the same text always gives the same vector. A query
    has a prefix, as with a real model, so its vector is not the vector of the same document.
    """

    def __init__(self, dimensions: int = 64) -> None:
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    async def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(f"query {text}") for text in texts]

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self._dimensions
        for word in text.lower().split() or [""]:
            digest = hashlib.sha256(word.encode()).digest()
            vector[int.from_bytes(digest[:4]) % self._dimensions] += 1.0
        length = math.sqrt(sum(value * value for value in vector))
        return [value / length for value in vector]


class InMemoryPullRequestSearchIndex:
    """A `PullRequestSearchIndex` over a dict of pull requests, with no database.

    Change `pull_requests` to act like an edit of a pull request. `indexed` keeps the last
    text and vector of each pull request that `save` got.
    """

    def __init__(self) -> None:
        self.pull_requests: dict[int, IndexablePullRequest] = {}
        self.indexed: dict[int, tuple[IndexablePullRequest, list[float]]] = {}

    async def stale(self, limit: int) -> list[IndexablePullRequest]:
        stale = [
            item
            for id_, item in sorted(self.pull_requests.items())
            if id_ not in self.indexed or self.indexed[id_][0] != item
        ]
        return stale[:limit]

    async def save(
        self, items: Sequence[IndexablePullRequest], vectors: Sequence[Sequence[float]]
    ) -> None:
        for item, vector in zip(items, vectors, strict=True):
            self.indexed[item.pull_request_id] = (item, list(vector))
