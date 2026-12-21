"""Measure how well the ways of searching find the pull requests that people labelled.

Usage: uv run --extra embedding scripts/evaluate-search.py eval/queries/NAME.yaml [...]
       uv run --extra embedding scripts/evaluate-search.py QUERIES.yaml --variant hybrid --k 5
       uv run --extra embedding scripts/evaluate-search.py eval/queries/yaml-schema-issues.yaml \\
           --kind issue --variant hybrid-rerank --variant github-semantic --sample 5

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

The variants `github-semantic` and `github-hybrid` ask the semantic search of GitHub, to compare
it with ours. They are not in the default list, because GitHub gives only 10 of these requests a
minute (the script waits between two requests). They find issues of one repository, so they need
`--kind issue` and a repository (`--repository`, or the `repository` of the query set). GitHub
answers are kept in `tmp/github-search-cache.json`: a query that is in the file costs no request
(`--refresh-github` asks again). `--sample N` runs N random queries of the set (`--seed` gives the
same N again), to spend fewer requests. These variants need INDEXER_GITHUB_TOKEN.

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

from indexer.adapters.outbound.models import make_embedder, make_reranker
from indexer.adapters.outbound.reranker_qwen3_adapter import SEARCH_TASK
from indexer.adapters.outbound.search_backend_github_adapter import SearchBackendGithubAdapter
from indexer.adapters.outbound.search_backend_postgres_adapter import SearchBackendPostgresAdapter
from indexer.domain.evaluation import (
    InvalidQuerySetError,
    LabelledQuery,
    format_table,
    parse_query_set,
    sample_queries,
)
from indexer.domain.search import ItemKind, SearchFilters, SearchMode
from indexer.services.evaluate_search import EvaluateSearch, Variant
from indexer.services.reranking_search_backend import RerankingSearchBackend

# One reranker for all the variants: its model loads once, on the first use.
RERANKER = make_reranker(task=SEARCH_TASK)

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

GITHUB_SEARCH_TYPES = {"github-semantic": "semantic", "github-hybrid": "hybrid"}
"""The variants that ask GitHub. They are not in `VARIANTS`, so a run without `--variant` never
uses the (small) limit of GitHub."""
GITHUB_CACHE = Path("tmp") / "github-search-cache.json"

INDEX_SIZES = """
SELECT indexrelname, pg_size_pretty(pg_relation_size(indexrelid))
FROM pg_stat_user_indexes
WHERE indexrelname IN (
    'pull_requests_tsv_idx', 'issues_tsv_idx', 'item_embeddings_embedding_idx',
    'pull_request_search_embedding_idx', 'issue_search_embedding_idx'
)
ORDER BY indexrelname
"""


def load_queries(paths: list[Path]) -> tuple[list[LabelledQuery], set[str]]:
    """The queries of the files, and the `repository` that the files name."""
    queries: list[LabelledQuery] = []
    repositories: set[str] = set()
    for path in paths:
        data = yaml.safe_load(path.read_text())
        queries += parse_query_set(data)
        if isinstance(data.get("repository"), str):
            repositories.add(data["repository"])
    return queries, repositories


async def evaluate(
    url: str,
    names: list[str],
    queries: list[LabelledQuery],
    k: int,
    kind: ItemKind | None,
    repository: str | None = None,
    *,
    refresh_github: bool = False,
) -> str:
    filters = SearchFilters(kind=kind, repository=repository)
    github: dict[str, SearchBackendGithubAdapter] = {}
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    try:
        async with pool:
            await pool.open()
            variants = []
            for name in names:
                if name in GITHUB_SEARCH_TYPES:
                    github[name] = SearchBackendGithubAdapter(
                        os.environ.get("INDEXER_GITHUB_TOKEN"),
                        search_type=GITHUB_SEARCH_TYPES[name],
                        cache_file=GITHUB_CACHE,
                        refresh=refresh_github,
                    )
                    variants.append(Variant(name, github[name], SearchMode.HYBRID, filters))
                else:
                    variants.append(VARIANTS[name](pool, filters=filters))
            reports = await EvaluateSearch(make_embedder()).run(variants, queries, k=k)
            async with pool.connection() as connection:
                cursor = await connection.execute(INDEX_SIZES)
                sizes = await cursor.fetchall()
    finally:
        for adapter in github.values():
            await adapter.aclose()
    lines = [format_table(reports), "", "Index sizes:"]
    lines += [f"- {name}: {size}" for name, size in sizes]
    lines += [
        f"- [{name}] {adapter.requests_made} requests to GitHub, {adapter.cache_hits} answers"
        " from the cache"
        for name, adapter in github.items()
    ]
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
    parser.add_argument(
        "--variant",
        action="append",
        choices=sorted([*VARIANTS, *GITHUB_SEARCH_TYPES]),
        default=[],
    )
    parser.add_argument(
        "--kind", choices=("all", *ItemKind), default="all", help="what to search (default: all)"
    )
    parser.add_argument("--k", type=int, default=10, help="recall@k (default 10)")
    parser.add_argument("--repository", metavar="OWNER/NAME", help="only this repository")
    parser.add_argument("--sample", type=int, metavar="N", help="run only N random queries")
    parser.add_argument("--seed", type=int, help="the seed of --sample (the same N queries again)")
    parser.add_argument(
        "--refresh-github", action="store_true", help="ask GitHub again, not the cache file"
    )
    parser.add_argument("--output", type=Path, help="default: tmp/eval-DATE.md")
    args = parser.parse_args(argv)
    if args.k < 1:
        parser.error("--k must be 1 or more")
    if args.sample is not None and args.sample < 1:
        parser.error("--sample must be 1 or more")

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        queries, repositories = load_queries(args.queries)
    except (OSError, yaml.YAMLError, InvalidQuerySetError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    names = args.variant or list(VARIANTS)
    repository: str | None = args.repository
    if GITHUB_SEARCH_TYPES.keys() & set(names):
        # GitHub searches one repository, and all the variants search the same one.
        repository = repository or (next(iter(repositories)) if len(repositories) == 1 else None)
        if args.kind != ItemKind.ISSUE or repository is None:
            print(
                "error: the GitHub variants need --kind issue and one repository"
                " (--repository, or one `repository` in the query set)",
                file=sys.stderr,
            )
            return 2
    if args.sample is not None:
        queries = sample_queries(queries, args.sample, args.seed)
    try:
        kind = None if args.kind == "all" else ItemKind(args.kind)
        text = asyncio.run(
            evaluate(
                url, names, queries, args.k, kind, repository, refresh_github=args.refresh_github
            )
        )
    except (psycopg.Error, RuntimeError, ValueError) as error:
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
