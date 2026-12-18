"""Measure how well the ways of searching find the pull requests that people labelled.

Usage: uv run --extra embedding scripts/evaluate-search.py eval/queries/NAME.yaml [...]
       uv run --extra embedding scripts/evaluate-search.py QUERIES.yaml --variant hybrid --k 5

The query set is a YAML file (see `eval/queries/` and `indexer.domain.evaluation`). For each
variant, the script runs every query and prints a Markdown table: recall@k, MRR (mean
reciprocal rank), and the p50 and p95 latency of the search in milliseconds. It also prints the
size of the two search indexes. It saves the same text to `tmp/eval-DATE.md`, or to `--output`.

A variant is a way to search, built from a name (see `VARIANTS`). Today they are the three modes
of the Postgres backend: `lexical`, `dense` and `hybrid`, and the same three with a reranker
(`lexical-rerank`, `dense-rerank` and `hybrid-rerank`). A new approach (for example another
index setting, or another engine) is one more entry in `VARIANTS`. The latency does not include
the embedding of the query, which all variants share. The latency of a `-rerank` variant does
include the reranker.

The script reads the database URL from INDEXER_DATABASE_URL, and it uses the real embedding model
(the first run loads it).

Exit code: 0 when it finished, 1 on an error, 2 when the arguments or the settings are not valid.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path

import psycopg
import yaml
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.embedder_qwen3_adapter import EmbedderQwen3Adapter
from indexer.adapters.outbound.reranker_qwen3_adapter import SEARCH_TASK, RerankerQwen3Adapter
from indexer.adapters.outbound.search_backend_postgres_adapter import SearchBackendPostgresAdapter
from indexer.domain.evaluation import (
    InvalidQuerySetError,
    LabelledQuery,
    format_table,
    parse_query_set,
)
from indexer.domain.search import ItemKind, SearchFilters, SearchMode
from indexer.services.evaluate_search import EvaluateSearch, Variant
from indexer.services.reranking_search_backend import RerankingSearchBackend

# One reranker for all the variants: its model loads once, on the first use.
RERANKER = RerankerQwen3Adapter(task=SEARCH_TASK)

MODES = (
    ("lexical", SearchMode.LEXICAL),
    ("dense", SearchMode.DENSE),
    ("hybrid", SearchMode.HYBRID),
)


def make_variant(
    name: str,
    mode: SearchMode,
    rerank: bool,
    pool: AsyncConnectionPool,
    filters: SearchFilters = SearchFilters(),  # noqa: B008 (the value is frozen)
) -> Variant:
    backend = SearchBackendPostgresAdapter(pool)
    if rerank:
        return Variant(f"{name}-rerank", RerankingSearchBackend(backend, RERANKER), mode, filters)
    return Variant(name, backend, mode, filters)


VARIANTS: dict[str, Callable[..., Variant]] = {
    f"{name}{suffix}": partial(make_variant, name, mode, rerank)
    for suffix, rerank in (("", False), ("-rerank", True))
    for name, mode in MODES
}

INDEX_SIZES = """
SELECT indexrelname, pg_size_pretty(pg_relation_size(indexrelid))
FROM pg_stat_user_indexes
WHERE indexrelname IN (
    'pull_requests_tsv_idx', 'issues_tsv_idx', 'item_embeddings_embedding_idx',
    'pull_request_search_embedding_idx', 'issue_search_embedding_idx'
)
ORDER BY indexrelname
"""


def load_queries(paths: list[Path]) -> list[LabelledQuery]:
    queries: list[LabelledQuery] = []
    for path in paths:
        queries += parse_query_set(yaml.safe_load(path.read_text()))
    return queries


async def evaluate(
    url: str, names: list[str], queries: list[LabelledQuery], k: int, kind: ItemKind | None
) -> str:
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        variants = [VARIANTS[name](pool, filters=SearchFilters(kind=kind)) for name in names]
        reports = await EvaluateSearch(EmbedderQwen3Adapter()).run(variants, queries, k=k)
        async with pool.connection() as connection:
            cursor = await connection.execute(INDEX_SIZES)
            sizes = await cursor.fetchall()
    lines = [format_table(reports), "", "Index sizes:"]
    lines += [f"- {name}: {size}" for name, size in sizes]
    missed = [
        f"- [{r.name}] {q.query.query!r}: {sorted(q.query.relevant - set(q.ranked))}"
        for r in reports
        for q in r.results
        if q.query.relevant - set(q.ranked[:k])
    ]
    if missed:
        lines += ["", f"Relevant items that are not in the first {k} results:", *missed]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("queries", nargs="+", type=Path, metavar="QUERIES.yaml")
    parser.add_argument("--variant", action="append", choices=sorted(VARIANTS), default=[])
    parser.add_argument(
        "--kind", choices=("all", *ItemKind), default="all", help="what to search (default: all)"
    )
    parser.add_argument("--k", type=int, default=10, help="recall@k (default 10)")
    parser.add_argument("--output", type=Path, help="default: tmp/eval-DATE.md")
    args = parser.parse_args(argv)
    if args.k < 1:
        parser.error("--k must be 1 or more")

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        queries = load_queries(args.queries)
    except (OSError, yaml.YAMLError, InvalidQuerySetError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    try:
        kind = None if args.kind == "all" else ItemKind(args.kind)
        names = args.variant or list(VARIANTS)
        text = asyncio.run(evaluate(url, names, queries, args.k, kind))
    except (psycopg.Error, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    output = args.output or Path("tmp") / f"eval-{datetime.now():%Y%m%d-%H%M%S}.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text + "\n")
    print(text)
    print(f"\nsaved to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
