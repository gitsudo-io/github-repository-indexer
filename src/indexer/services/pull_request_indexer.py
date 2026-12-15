"""The use case that indexes the pull requests that are new or changed."""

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
