"""Compute the related pull requests of the pull requests that have no list, or an old one.

Usage: uv run --extra embedding scripts/compute-related.py [--rebuild]

The service computes the list of a pull request in a job (the kind `related`) when its title or
body changes. This script does the same for the pull requests that have no list yet (for example
the ones that were indexed before migration 0007), and repairs a list that a job did not make. A
pull request has an old list when the hash of its list is not the hash of its current title and
body. So you can run the script again at any time: when everything is current, it does nothing.

With `--rebuild`, the script deletes all the lists first, and computes every list again (for
example, after you change the embedding model or the reranker). The lists of the other pull
requests do not change when one pull request changes, so a rebuild is also how you refresh them.

The reranker takes about 4 seconds for each pull request (20 candidates), and the first run loads
the model (Qwen3-Reranker-0.6B), and can download it. The script reads the database URL from
INDEXER_DATABASE_URL.

Exit code: 0 when all the lists are current, 1 when a list failed or on an error, 2 when the
arguments or the settings are not valid.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Callable

import psycopg
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.related_pull_requests_store_postgres_adapter import (
    RelatedPullRequestsStorePostgresAdapter,
)
from indexer.adapters.outbound.reranker_qwen3_adapter import RerankerQwen3Adapter
from indexer.adapters.outbound.search_backend_postgres_adapter import SearchBackendPostgresAdapter
from indexer.ports.related_pull_requests_store import RelatedPullRequestsStore
from indexer.ports.reranker import Reranker
from indexer.ports.search_backend import SearchBackend
from indexer.services.compute_related_pull_requests import ComputeRelatedPullRequests
from indexer.services.find_related_pull_requests import FindRelatedPullRequests

ALL = 1_000_000
"""More than the number of pull requests: the script reads the list of IDs once."""


async def compute_all(
    backend: SearchBackend,
    store: RelatedPullRequestsStore,
    reranker: Reranker,
    *,
    rebuild: bool = False,
    write: Callable[[str], object] = print,
) -> tuple[int, int]:
    """Compute the missing lists. Give the number of lists that were made and that failed."""
    if rebuild:
        await store.clear()
    job = ComputeRelatedPullRequests(
        backend, store, FindRelatedPullRequests(backend, reranker, store)
    )
    made = failed = 0
    ids = await store.pending(ALL)
    for number, pull_request_id in enumerate(ids, start=1):
        try:
            await job.compute(pull_request_id)
        except Exception as error:  # one bad pull request must not stop the others
            write(f"error: pull request {pull_request_id}: {error}")
            failed += 1
        else:
            made += 1
            write(f"[{number}/{len(ids)}] pull request {pull_request_id}")
    return made, failed


async def run(url: str, *, rebuild: bool) -> tuple[int, int]:
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        return await compute_all(
            SearchBackendPostgresAdapter(pool),
            RelatedPullRequestsStorePostgresAdapter(pool),
            RerankerQwen3Adapter(),
            rebuild=rebuild,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="delete all the lists first, and compute every list again",
    )
    args = parser.parse_args(argv)

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        made, failed = asyncio.run(run(url, rebuild=args.rebuild))
    except (psycopg.Error, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"computed {made} lists, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
