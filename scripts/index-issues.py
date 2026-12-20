"""Embed the issues that are not indexed yet, or that changed, and save them for search.

Usage: uv run --extra embedding scripts/index-issues.py [--batch-size 16] [--rebuild]
           [--item issue:ID ...]

The script reads the rows of `issues` and writes `issue_search` (see migration
0009). An issue is indexed when it has no search row, or when the hash of its title and body
is not the same as the saved hash. A change of state or labels does not need a new index.
So you can run the script again at any time: when nothing changed, it does nothing.

`issue_search` is a projection of `issues`: you can delete it and make it again at
any time. A rebuild of `issues` (scripts/rebuild-tables.py) keeps its rows, because the
embeddings are slow to make. With `--rebuild`, the script deletes all the rows of
`issue_search` and the issue rows of `item_embeddings` first, and embeds every issue again (for
example, after you change the model).

With `--item issue:ID`, the script indexes only that issue. ID is the number that GitHub
gives to the issue (not the number in the repository). You can use the option more than once.
The issue must be new or changed, as for a run with no option: an issue that is current is
left alone. You cannot use `--item` with `--rebuild`.

The model is Qwen3-Embedding-0.6B (1024 dimensions). The first run loads it, and can download it.
The script reads the database URL from INDEXER_DATABASE_URL.

Exit code: 0 when it finished, 1 on an error, 2 when the arguments or the settings are not valid.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence

import psycopg
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.issue_search_index_postgres_adapter import (
    IssueSearchIndexPostgresAdapter,
)
from indexer.adapters.outbound.models import make_embedder
from indexer.logs import script_errors
from indexer.services.issue_indexer import IssueIndexer

VECTOR_SIZE = 1024
"""The size of the `embedding` column. The model must give vectors of this size."""


async def index(
    url: str, batch_size: int, *, rebuild: bool = False, items: Sequence[int] = ()
) -> int:
    embedder = make_embedder()
    if embedder.dimensions != VECTOR_SIZE:
        raise RuntimeError(
            f"The model gives {embedder.dimensions} numbers, and the column has {VECTOR_SIZE}."
        )
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        if rebuild:
            async with pool.connection() as connection:
                await connection.execute("DELETE FROM issue_search")
                await connection.execute("DELETE FROM item_embeddings WHERE kind = 'issue'")
        indexer = IssueIndexer(IssueSearchIndexPostgresAdapter(pool), embedder)
        if items:
            return await indexer.run_for(items, batch_size)
        return await indexer.run(batch_size)


def parse_item(text: str) -> int:
    """`issue:ID`. Give the ID. This script indexes only issues."""
    kind, separator, item_id = text.partition(":")
    if kind == "pull_request":
        raise argparse.ArgumentTypeError(
            f"{text!r} is not an issue: use scripts/index-pull-requests.py for it"
        )
    try:
        if kind != "issue" or not separator:
            raise ValueError(text)
        return int(item_id)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"{text!r} is not an item: use issue:ID") from error


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--batch-size", type=positive_int, default=16)
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="delete all the search rows first, and embed every issue again",
    )
    parser.add_argument(
        "--item",
        type=parse_item,
        action="append",
        default=[],
        metavar="issue:ID",
        help="only this issue (its GitHub ID). You can repeat it",
    )
    args = parser.parse_args(argv)
    if args.rebuild and args.item:
        parser.error("--rebuild deletes all the search rows, so it cannot be used with --item")

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        with script_errors("index-issues.py"):
            items = tuple(dict.fromkeys(args.item))
            count = asyncio.run(index(url, args.batch_size, rebuild=args.rebuild, items=items))
    except (psycopg.Error, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"indexed {count} issues")
    return 0


if __name__ == "__main__":
    sys.exit(main())
