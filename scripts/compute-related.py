"""Compute the related items of the issues and pull requests that have no list, or an old one.

Usage: uv run --extra embedding scripts/compute-related.py [--rebuild] [--repository OWNER/NAME]
           [--item KIND:ID ...] [--after TIME] [--before TIME] [--first N | --last N]
           [--direction forward|backward] [--force]

The service computes the list of an item in a job when its title or body changes, and again when
a related item changes. This script makes the lists that are missing (for example the ones from
before migration 0011) or were computed from an old title or body, and so repairs a list that a
job did not make. You can run it again at any time: when everything is current, it does nothing.

With `--rebuild`, the script deletes all the lists first, and computes every list again (for
example, after you change the embedding model or the reranker). You cannot use `--rebuild` with
`--repository`, `--item`, `--after`, `--before`, `--first`, `--last` or `--force`, because it
deletes all the lists (and so it computes every list again already).

You can limit the work to some of the items that need a list:

- `--repository OWNER/NAME` keeps the items of one repository.
- `--item KIND:ID` keeps one item. KIND is `pull_request` or `issue`, and ID is the number that
  GitHub gives to the item (not the number in the repository). You can use the option more than
  once. An item that already has a current list is not computed again.
- `--after TIME` and `--before TIME` keep the items that were created later or earlier than
  TIME. The time itself is not included. TIME is a whole number of seconds since the epoch
  (1970-01-01 00:00:00 UTC), or an ISO 8601 text such as `2026-12-01`, `2026-12-01T08:30:00Z` or
  `2026-12-01T08:30:00+02:00`. With no time zone, the time is UTC. A text of digits only is
  always seconds since the epoch.
- `--first N` keeps the N oldest items of those that are left, and `--last N` keeps the N newest.
  You can use only one of them. They work after `--after` and `--before`.
- `--direction` is the order of the work: `forward` (the default) goes from the oldest item to
  the newest, and `backward` goes from the newest to the oldest. It does not choose which items
  the script keeps.

- `--force` also computes the items that have a current list, and replaces their lists. The other
  options still limit the items. Unlike `--rebuild`, it does not delete a list first, so an item
  that fails keeps its old list. An item with no embedding is still left out.

The time of an item is the time when it was created on GitHub.

The reranker takes about 4 seconds for each item (20 candidates), and the first run loads the
model (Qwen3-Reranker-0.6B), and can download it. The script reads the database URL from
INDEXER_DATABASE_URL.

Exit code: 0 when all the lists are current, 1 when a list failed or on an error, 2 when the
arguments or the settings are not valid (this includes a repository that is not known).
"""

import argparse
import asyncio
import logging
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime

import psycopg
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.models import make_reranker
from indexer.adapters.outbound.related_items_store_postgres_adapter import (
    RelatedItemsStorePostgresAdapter,
)
from indexer.adapters.outbound.search_backend_postgres_adapter import SearchBackendPostgresAdapter
from indexer.domain.search import ItemKind
from indexer.logs import script_errors
from indexer.ports.related_items_store import PendingSelection, RelatedItemsStore
from indexer.ports.reranker import Reranker
from indexer.ports.search_backend import SearchBackend
from indexer.services.compute_related_items import ComputeRelatedItems
from indexer.services.find_related_items import FindRelatedItems

logger = logging.getLogger("indexer.scripts")

ALL = 1_000_000
"""More than the number of items: the script reads the list of them once."""


async def compute_all(
    backend: SearchBackend,
    store: RelatedItemsStore,
    reranker: Reranker,
    *,
    rebuild: bool = False,
    selection: PendingSelection | None = None,
    write: Callable[[str], object] = print,
) -> tuple[int, int]:
    """Compute the missing lists. Give the number of lists that were made and that failed.

    With a `selection`, the script keeps only some of the items that need a list. It does not
    work with `rebuild`, which deletes all the lists. With `selection.force`, the lists that are
    current are computed again too.
    """
    if rebuild:
        await store.clear()
    finder = FindRelatedItems(backend, reranker, store)
    # No queue: the script computes every list that is old, so it adds no refresh jobs.
    jobs = {kind: ComputeRelatedItems(kind, backend, store, finder) for kind in ItemKind}
    made = failed = 0
    force = bool(selection and selection.force)
    items = await store.pending(ALL, selection)
    for number, (kind, item_id) in enumerate(items, start=1):
        try:
            # `refresh` makes the job compute a list that is current. The job has no queue here,
            # so it adds no refresh jobs.
            await jobs[kind].compute(item_id, refresh=force)
        except Exception as error:  # one bad item must not stop the others
            logger.exception("The %s %s: the related items failed", kind, item_id)
            write(f"error: {kind} {item_id}: {error}")
            failed += 1
        else:
            made += 1
            write(f"[{number}/{len(items)}] {kind} {item_id}")
    return made, failed


async def run(
    url: str, *, rebuild: bool, selection: PendingSelection | None = None
) -> tuple[int, int]:
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        return await compute_all(
            SearchBackendPostgresAdapter(pool),
            RelatedItemsStorePostgresAdapter(pool),
            make_reranker(),
            rebuild=rebuild,
            selection=selection,
        )


def parse_time(text: str) -> datetime:
    """A whole number is seconds since the epoch. Else it is ISO 8601, and UTC with no zone."""
    try:
        if re.fullmatch(r"[+-]?\d+", text):
            return datetime.fromtimestamp(int(text), UTC)
        parsed = datetime.fromisoformat(text)
    except (ValueError, OverflowError, OSError) as error:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a time: use whole seconds since the epoch, or ISO 8601"
        ) from error
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_item(text: str) -> tuple[ItemKind, int]:
    """`KIND:ID`, for example `pull_request:5918758250`."""
    kind, separator, item_id = text.partition(":")
    try:
        if not separator:
            raise ValueError(text)
        return ItemKind(kind), int(item_id)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not an item: use KIND:ID, with KIND pull_request or issue"
        ) from error


def count(text: str) -> int:
    """A whole number of 1 or more."""
    try:
        number = int(text)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of 1 or more")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="delete all the lists first, and compute every list again",
    )
    parser.add_argument(
        "--repository", metavar="OWNER/NAME", help="only the items of this repository"
    )
    parser.add_argument(
        "--item",
        type=parse_item,
        action="append",
        default=[],
        metavar="KIND:ID",
        help="only this item (pull_request or issue, and its GitHub ID). You can repeat it",
    )
    parser.add_argument(
        "--after", type=parse_time, metavar="TIME", help="only the items created after TIME"
    )
    parser.add_argument(
        "--before", type=parse_time, metavar="TIME", help="only the items created before TIME"
    )
    parser.add_argument("--first", type=count, metavar="N", help="only the N oldest items")
    parser.add_argument("--last", type=count, metavar="N", help="only the N newest items")
    parser.add_argument(
        "--direction",
        choices=("forward", "backward"),
        default="forward",
        help="forward: from the oldest item to the newest (the default). backward: the reverse",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="also compute the items that have a current list, and replace their lists",
    )
    args = parser.parse_args(argv)
    try:
        selection = PendingSelection(
            args.repository,
            tuple(args.item),
            args.after,
            args.before,
            args.first,
            args.last,
            args.direction,
            args.force,
        )
    except ValueError as error:
        parser.error(str(error))
    if args.rebuild and selection != PendingSelection(direction=args.direction):
        parser.error(
            "--rebuild deletes all the lists, so it cannot be used with"
            " --repository, --item, --after, --before, --first, --last or --force"
        )

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        with script_errors("compute-related.py"):
            made, failed = asyncio.run(run(url, rebuild=args.rebuild, selection=selection))
    except LookupError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except (psycopg.Error, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"computed {made} lists, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
