"""Do the backfill jobs that `scripts/backfill.py --queue` added (see ADR 0020).

Usage: uv run scripts/backfiller.py [--once]

It claims one job at a time and queues its issues and pull requests. The workers of the service
then project and index them. It waits for more jobs; with `--once`, it stops when no job can
run. Ctrl-C and SIGTERM put the job back, and the next run continues at the saved page.

It reads INDEXER_DATABASE_URL and INDEXER_GITHUB_TOKEN, and never prints the token.

Exit code: 0 when it stopped, 1 on an error, 2 when the settings are not valid.
"""

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import sys

import psycopg
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.backfill_queue_postgres_adapter import BackfillQueuePostgresAdapter
from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryStorePostgresAdapter,
)
from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.services.run_backfill_job import RunBackfillJob

POLL_SECONDS = 5.0


async def work(url: str, token: str | None, *, once: bool) -> None:
    task = asyncio.current_task()
    assert task is not None
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    connections: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with connections as pool:
        await pool.open()
        github = GitHubClientHttpxAdapter(token)
        worker = RunBackfillJob(
            BackfillQueuePostgresAdapter(pool), github, DeliveryStorePostgresAdapter(pool)
        )
        try:
            while True:
                if not await worker.run_next():
                    if once:
                        return
                    await asyncio.sleep(POLL_SECONDS)
        finally:
            await github.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--once", action="store_true", help="stop when no job can run")
    args = parser.parse_args(argv)
    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    token = os.environ.get("INDEXER_GITHUB_TOKEN") or None
    try:
        with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
            asyncio.run(work(url, token, once=args.once))
    except psycopg.Error as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
