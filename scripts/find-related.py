"""Find the pull requests that are related to one pull request, and print the two orders.

Usage: uv run --extra embedding scripts/find-related.py gitsudo-io/github-repository-indexer#28
       uv run --extra embedding scripts/find-related.py yaml-schema/yaml-schema#12 --any-repository
       uv run scripts/find-related.py owner/name#7 --no-rerank

The script reads the database directly (INDEXER_DATABASE_URL). The service does not need to run.
It prints the order of the search (the stored embedding and the words of the pull request, fused
with RRF), and then the order of the reranker, with the time of each step. The reranker reads the
title and the start of the body of the pull request and of each candidate. The first run loads
the model (Qwen3-Reranker-0.6B), and can download it.

Without `--any-repository`, the search covers only the repository of the pull request.

Exit code: 0 when it finished, 1 when the pull request is not indexed or on an error, 2 when the
arguments or the settings are not valid.
"""

import argparse
import asyncio
import os
import re
import sys
import time
from collections.abc import Callable

import psycopg
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.item_links_postgres_adapter import ItemLinksPostgresAdapter
from indexer.adapters.outbound.reranker_qwen3_adapter import RerankerQwen3Adapter
from indexer.adapters.outbound.search_backend_postgres_adapter import SearchBackendPostgresAdapter
from indexer.domain.search import ItemKind, SearchFilters, SearchHit
from indexer.ports.item_links import ItemLinks
from indexer.ports.reranker import Reranker
from indexer.ports.search_backend import SearchBackend
from indexer.services.find_related_items import CANDIDATES, FindRelatedItems

REFERENCE = re.compile(r"^([\w.-]+/[\w.-]+)#(\d+)$")


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def reference(value: str) -> tuple[str, int]:
    match = REFERENCE.match(value)
    if match is None:
        raise argparse.ArgumentTypeError("must look like owner/name#number")
    return match.group(1), int(match.group(2))


def line(hit: SearchHit, score: float) -> str:
    note = f"  [{hit.link}]" if hit.link else ""
    return (
        f"  {score:.4f}  {hit.repository}#{hit.number} ({hit.kind}, {hit.state})  {hit.title}{note}"
    )


async def run(
    backend: SearchBackend,
    reranker: Reranker | None,
    repository: str,
    number: int,
    *,
    filters: SearchFilters,
    any_repository: bool,
    limit: int,
    candidates: int,
    write: Callable[[str], object] = print,
    links: ItemLinks | None = None,
) -> bool:
    """Print the results. Give False when the pull request is not indexed."""
    service = FindRelatedItems(backend, reranker, links=links)
    started = time.perf_counter()
    found = await service.find(
        repository,
        number,
        filters=filters,
        any_repository=any_repository,
        limit=limit,
        candidates=candidates,
        rerank=False,
    )
    search_ms = (time.perf_counter() - started) * 1000
    if found is None:
        write(f"error: {repository}#{number} is not indexed")
        return False
    write(f"\n{repository}#{number}: search order ({len(found)} results, {search_ms:.0f} ms)")
    for hit in found:
        write(line(hit, hit.score))
    if reranker is None:
        return True
    started = time.perf_counter()
    reranked = await service.find(
        repository,
        number,
        filters=filters,
        any_repository=any_repository,
        limit=limit,
        candidates=candidates,
    )
    rerank_ms = (time.perf_counter() - started) * 1000
    write(f"\nreranked order of the best {candidates} candidates ({rerank_ms:.0f} ms)")
    for hit in reranked or []:
        write(line(hit, hit.rerank_score or 0.0))
    return True


async def main_async(url: str, args: argparse.Namespace) -> bool:
    repository, number = args.pull_request
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        return await run(
            SearchBackendPostgresAdapter(pool),
            None if args.no_rerank else RerankerQwen3Adapter(),
            repository,
            number,
            filters=SearchFilters(
                state=args.state, kind=None if args.kind == "all" else ItemKind(args.kind)
            ),
            any_repository=args.any_repository,
            limit=args.limit,
            candidates=args.candidates,
            links=ItemLinksPostgresAdapter(pool),
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("pull_request", type=reference, metavar="OWNER/NAME#NUMBER")
    parser.add_argument("--limit", type=positive_int, default=10)
    parser.add_argument("--candidates", type=positive_int, default=CANDIDATES)
    parser.add_argument("--state", choices=("open", "closed"))
    parser.add_argument("--kind", choices=("all", *ItemKind), default="all", help="default: all")
    parser.add_argument("--any-repository", action="store_true")
    parser.add_argument("--no-rerank", action="store_true", help="print only the search order")
    args = parser.parse_args(argv)

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        return 0 if asyncio.run(main_async(url, args)) else 1
    except (psycopg.Error, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
