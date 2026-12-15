"""Read the pull requests of a repository from GitHub, and queue them for indexing.

Usage: uv run scripts/backfill-pull-requests.py OWNER/REPO [--since 2026-01-01] [--no-cache]
       uv run scripts/backfill-pull-requests.py https://github.com/OWNER/REPO

The repository is `OWNER/REPO`, or the URL of its page on github.com, with or without the scheme
(`https://github.com/OWNER/REPO` and `github.com/OWNER/REPO`). A trailing `/` or `.git` is
accepted. Only github.com is supported.

The script calls the GitHub REST API (`GET /repos/{owner}/{repo}/pulls?state=all`). It saves
each pull request as a synthetic `pull_request` event (action `backfill`) with a job, in one
transaction. The service does the rest, as for a real webhook: its job workers project the pull
request and index it (`INDEXER_RUN_JOBS=true`). If the service is not running, the jobs wait in
the table `jobs` until it runs. Because the events are in `webhook_events`, a rebuild of the
tables (scripts/rebuild-tables.py) keeps the backfilled pull requests.

You can run the script again at any time. A pull request that did not change has the same
delivery ID, so its event is saved once. It gets one more job, and the job does not embed it
again because its text has the same hash.

The script remembers the ETag of each page that GitHub gave, in the file `tmp/github-etags.csv`
(git ignores `tmp/`). On the next run it asks GitHub "has this page changed?", and GitHub answers
`304 Not Modified` for a page that did not change. The script then skips the page, and the
request does not count against the rate limit. A page is remembered only after all its pull
requests were saved. `--no-cache` reads every page again and does not use or change the file.
Use it, or delete the file, if you deleted rows of `webhook_events` and want the pull requests
back.

`--since` is a date or a time with a time zone (for example `2026-01-01` or
`2026-01-01T12:00:00+00:00`). A date has the time zone UTC. The script reads only the pull
requests that were updated on or after it. Without `--since`, it reads all of them.

The script reads INDEXER_DATABASE_URL. It reads INDEXER_GITHUB_TOKEN if it is set (a public
repository works without a token, but GitHub gives few requests per hour). The script never
prints the token.

Exit code: 0 when it finished, 1 on an error, 2 when the arguments or the settings are not valid.
"""

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryStorePostgresAdapter,
)
from indexer.adapters.outbound.etag_store_csv_adapter import EtagStoreCsvAdapter
from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.ports.github_client import GitHubError
from indexer.services.backfill_pull_requests import BackfillPullRequests, BackfillResult

ETAG_FILE = Path(__file__).resolve().parent.parent / "tmp" / "github-etags.csv"


async def backfill(
    url: str,
    token: str | None,
    owner: str,
    repository: str,
    since: datetime | None,
    *,
    use_cache: bool = True,
) -> tuple[BackfillResult, int]:
    """Run the backfill. Give the result and the number of pages that GitHub said did not change."""
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        etags = EtagStoreCsvAdapter(ETAG_FILE) if use_cache else None
        github = GitHubClientHttpxAdapter(token, etags=etags)
        try:
            use_case = BackfillPullRequests(github, DeliveryStorePostgresAdapter(pool))
            result = await use_case.run(owner, repository, since=since)
            return result, github.pages_not_modified
        finally:
            await github.aclose()


def repository_name(value: str) -> tuple[str, str]:
    """Read `OWNER/REPO` or a github.com URL (with or without the scheme) of a repository."""
    text = value.strip()
    for scheme in ("https://", "http://"):
        if text.lower().startswith(scheme):
            text = text[len(scheme) :]
            break
    parts = text.rstrip("/").removesuffix(".git").split("/")
    if parts[0].lower() in ("github.com", "www.github.com"):
        parts = parts[1:]
    elif "." in parts[0]:  # a GitHub owner has no dot, so this is another host
        raise argparse.ArgumentTypeError("only github.com is supported")
    if len(parts) != 2 or not all(parts):
        raise argparse.ArgumentTypeError(
            "must look like OWNER/REPO or https://github.com/OWNER/REPO"
        )
    return parts[0], parts[1]


def moment(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "must be a date or a time, for example 2026-01-01"
        ) from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "repository",
        type=repository_name,
        metavar="OWNER/REPO",
        help="OWNER/REPO, or the URL of the repository on github.com",
    )
    parser.add_argument("--since", type=moment, help="only pull requests updated on or after this")
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="read every page again, and do not use or change the remembered ETags",
    )
    args = parser.parse_args(argv)

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    token = os.environ.get("INDEXER_GITHUB_TOKEN") or None
    owner, name = args.repository
    try:
        result, not_modified = asyncio.run(
            backfill(url, token, owner, name, args.since, use_cache=not args.no_cache)
        )
    except (psycopg.Error, GitHubError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(
        f"queued {result.saved} pull requests ({result.skipped} skipped, "
        f"{not_modified} pages not modified)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
