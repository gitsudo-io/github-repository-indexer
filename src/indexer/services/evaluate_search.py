"""The use case that measures how well a way of searching finds the labelled pull requests."""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from indexer.domain.evaluation import (
    LabelledQuery,
    QueryResult,
    VariantReport,
    hit_key,
)
from indexer.domain.search import SearchFilters, SearchHit, SearchMode
from indexer.ports.embedder import Embedder


class Searches(Protocol):
    """What a variant needs from a backend: the `search` of the `SearchBackend` port.

    A `SearchBackend` matches it. So does a service that can only search, for example the
    semantic search of GitHub.
    """

    async def search(
        self,
        query: str,
        vector: Sequence[float] | None,
        *,
        mode: SearchMode,
        filters: SearchFilters,
        limit: int,
    ) -> list[SearchHit]: ...


@dataclass(frozen=True)
class Variant:
    """A way to search that we want to measure: a backend (or one setting of it) and a mode."""

    name: str
    backend: Searches
    mode: SearchMode = SearchMode.HYBRID
    filters: SearchFilters = field(default_factory=SearchFilters)


class EvaluateSearch:
    """Runs each labelled query on each variant, and measures the answers.

    The latency is the time of `SearchBackend.search`. It does not include the embedding of the
    query: the embedder runs once for each query, and all the variants share the vector.
    """

    def __init__(self, embedder: Embedder, clock: Callable[[], float] = time.perf_counter) -> None:
        self._embedder = embedder
        self._clock = clock

    async def run(
        self, variants: Sequence[Variant], queries: Sequence[LabelledQuery], *, k: int = 10
    ) -> list[VariantReport]:
        vectors = await self._embedder.embed_queries([q.query for q in queries])
        reports = []
        for variant in variants:
            results = []
            for query, vector in zip(queries, vectors, strict=True):
                started = self._clock()
                hits = await variant.backend.search(
                    query.query, vector, mode=variant.mode, filters=variant.filters, limit=k
                )
                milliseconds = (self._clock() - started) * 1000
                results.append(QueryResult(query, tuple(hit_key(h) for h in hits), milliseconds))
            reports.append(VariantReport(variant.name, k, tuple(results)))
        return reports
