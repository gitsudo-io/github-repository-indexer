"""Compute the related items of the issues and pull requests that have no list, or an old one.

Usage: uv run --extra embedding scripts/compute-related.py [--rebuild]

The service computes the list of an item in a job when its title or body changes, and again when
a related item changes. This script makes the lists that are missing (for example the ones from
before migration 0011) or were computed from an old title or body, and so repairs a list that a
job did not make. You can run it again at any time: when everything is current, it does nothing.

With `--rebuild`, the script deletes all the lists first, and computes every list again (for
example, after you change the embedding model or the reranker).

The reranker takes about 4 seconds for each item (20 candidates), and the first run loads the
model (Qwen3-Reranker-0.6B), and can download it. The script reads the database URL from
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

from indexer.adapters.outbound.related_items_store_postgres_adapter import (
    RelatedItemsStorePostgresAdapter,
)
from indexer.adapters.outbound.reranker_qwen3_adapter import RerankerQwen3Adapter
from indexer.adapters.outbound.search_backend_postgres_adapter import SearchBackendPostgresAdapter
from indexer.domain.search import ItemKind
from indexer.ports.related_items_store import RelatedItemsStore
from indexer.ports.reranker import Reranker
from indexer.ports.search_backend import SearchBackend
from indexer.services.compute_related_items import ComputeRelatedItems
from indexer.services.find_related_items import FindRelatedItems

ALL = 1_000_000
"""More than the number of items: the script reads the list of them once."""


async def compute_all(
    backend: SearchBackend,
    store: RelatedItemsStore,
    reranker: Reranker,
    *,
    rebuild: bool = False,
    write: Callable[[str], object] = print,
) -> tuple[int, int]:
    """Compute the missing lists. Give the number of lists that were made and that failed."""
    if rebuild:
        await store.clear()
    finder = FindRelatedItems(backend, reranker, store)
    # No queue: the script computes every list that is old, so it adds no refresh jobs.
    jobs = {kind: ComputeRelatedItems(kind, backend, store, finder) for kind in ItemKind}
    made = failed = 0
    items = await store.pending(ALL)
    for number, (kind, item_id) in enumerate(items, start=1):
        try:
            await jobs[kind].compute(item_id)
        except Exception as error:  # one bad item must not stop the others
            write(f"error: {kind} {item_id}: {error}")
            failed += 1
        else:
            made += 1
            write(f"[{number}/{len(items)}] {kind} {item_id}")
    return made, failed


async def run(url: str, *, rebuild: bool) -> tuple[int, int]:
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        return await compute_all(
            SearchBackendPostgresAdapter(pool),
            RelatedItemsStorePostgresAdapter(pool),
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
