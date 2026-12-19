"""The use case that indexes the pull requests that are new or changed."""

from collections.abc import Sequence

from indexer.ports.embedder import Embedder
from indexer.ports.pull_request_search_index import PullRequestSearchIndex


class PullRequestIndexer:
    """Embeds the pull requests that are not indexed, or that changed since."""

    def __init__(self, index: PullRequestSearchIndex, embedder: Embedder) -> None:
        self._index = index
        self._embedder = embedder

    async def run(self, batch_size: int = 16) -> int:
        """Index in batches until nothing is left. Give the number of pull requests indexed."""
        total = 0
        while items := await self._index.stale(batch_size):
            vectors = await self._embedder.embed_documents([item.text for item in items])
            await self._index.save(items, vectors)
            total += len(items)
        return total

    async def run_for(self, pull_request_ids: Sequence[int], batch_size: int = 16) -> int:
        """Index only these pull requests, in batches. Give the number of pull requests indexed.

        A pull request that is current is left alone, and so is an ID that has no pull request.
        """
        items = await self._index.stale_for(pull_request_ids)
        for start in range(0, len(items), batch_size):
            batch = items[start : start + batch_size]
            vectors = await self._embedder.embed_documents([item.text for item in batch])
            await self._index.save(batch, vectors)
        return len(items)
