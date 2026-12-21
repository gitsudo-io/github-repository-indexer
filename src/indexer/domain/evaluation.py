"""The measures of a search: a labelled query set, recall, MRR and latency."""

import math
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from indexer.domain.search import SearchHit

PULL_REQUEST_KEY = re.compile(r"^[^/\s#]+/[^/\s#]+#\d+$")


class InvalidQuerySetError(ValueError):
    """The labelled query set is not valid."""


@dataclass(frozen=True)
class LabelledQuery:
    """A query and the pull requests that a person judged relevant to it.

    A pull request is named `owner/name#number`, as in `SearchHit.key`.
    """

    query: str
    relevant: frozenset[str]


def hit_key(hit: SearchHit) -> str:
    return f"{hit.repository}#{hit.number}"


def parse_query_set(data: object) -> list[LabelledQuery]:
    """Read a query set. `data` is the content of a YAML file:

    ```yaml
    repository: gitsudo-io/github-repository-indexer   # for the plain numbers below
    queries:
      - query: how are jobs processed?
        relevant: [18, "yaml-schema/yaml-schema#12"]             # a number, or owner/name#number
    ```
    """
    if not isinstance(data, Mapping):
        raise InvalidQuerySetError("the query set must be a mapping with a `queries` list")
    default = data.get("repository")
    queries = data.get("queries")
    if not isinstance(queries, list) or not queries:
        raise InvalidQuerySetError("`queries` must be a list with at least one query")
    result = []
    for index, entry in enumerate(queries, start=1):
        text = entry.get("query") if isinstance(entry, Mapping) else None
        relevant = entry.get("relevant") if isinstance(entry, Mapping) else None
        if not isinstance(text, str) or not text.strip():
            raise InvalidQuerySetError(f"query {index}: `query` must be a text")
        if not isinstance(relevant, list) or not relevant:
            raise InvalidQuerySetError(f"query {index}: `relevant` must be a list")
        result.append(
            LabelledQuery(text, frozenset(_key(item, default, index) for item in relevant))
        )
    return result


def _key(item: Any, default: object, index: int) -> str:
    if isinstance(item, int) and not isinstance(item, bool):
        if not isinstance(default, str):
            raise InvalidQuerySetError(
                f"query {index}: {item} is a plain number, and there is no `repository`"
            )
        item = f"{default}#{item}"
    if not isinstance(item, str) or not PULL_REQUEST_KEY.match(item):
        raise InvalidQuerySetError(f"query {index}: {item!r} is not a number or owner/name#number")
    return item


def recall_at_k(ranked: Sequence[str], relevant: frozenset[str], k: int) -> float:
    """The share of the relevant pull requests that are in the first `k` results."""
    return len(relevant.intersection(ranked[:k])) / len(relevant)


def reciprocal_rank(ranked: Sequence[str], relevant: frozenset[str]) -> float:
    """1 divided by the rank of the first relevant result, or 0 if there is none."""
    for rank, key in enumerate(ranked, start=1):
        if key in relevant:
            return 1.0 / rank
    return 0.0


def sample_queries(
    queries: Sequence[LabelledQuery], count: int, seed: int | None = None
) -> list[LabelledQuery]:
    """`count` queries picked at random, in their original order. The same seed, the same ones."""
    if count < 1:
        raise ValueError("count must be 1 or more")
    if count >= len(queries):
        return list(queries)
    picked = sorted(random.Random(seed).sample(range(len(queries)), count))
    return [queries[index] for index in picked]


def percentile(values: Sequence[float], share: float) -> float:
    """The nearest-rank percentile: `share` is 0.5 for the median, and 0.95 for p95."""
    if not values:
        raise ValueError("There are no values")
    ordered = sorted(values)
    return ordered[max(math.ceil(share * len(ordered)), 1) - 1]


@dataclass(frozen=True)
class QueryResult:
    query: LabelledQuery
    ranked: tuple[str, ...]
    milliseconds: float

    def recall(self, k: int) -> float:
        return recall_at_k(self.ranked, self.query.relevant, k)

    @property
    def reciprocal_rank(self) -> float:
        return reciprocal_rank(self.ranked, self.query.relevant)


@dataclass(frozen=True)
class VariantReport:
    """The measures of one variant (a way to search) over a query set."""

    name: str
    k: int
    results: tuple[QueryResult, ...]

    @property
    def recall(self) -> float:
        return sum(r.recall(self.k) for r in self.results) / len(self.results)

    @property
    def mrr(self) -> float:
        return sum(r.reciprocal_rank for r in self.results) / len(self.results)

    @property
    def p50_ms(self) -> float:
        return percentile([r.milliseconds for r in self.results], 0.5)

    @property
    def p95_ms(self) -> float:
        return percentile([r.milliseconds for r in self.results], 0.95)


def format_table(reports: Sequence[VariantReport]) -> str:
    """The reports as a Markdown table, one row for each variant."""
    if not reports:
        return ""
    k = reports[0].k
    lines = [
        f"| Variant | Queries | Recall@{k} | MRR | p50 ms | p95 ms |",
        "| :-- | --: | --: | --: | --: | --: |",
    ]
    lines += [
        f"| {r.name} | {len(r.results)} | {r.recall:.3f} | {r.mrr:.3f} "
        f"| {r.p50_ms:.1f} | {r.p95_ms:.1f} |"
        for r in reports
    ]
    return "\n".join(lines)
