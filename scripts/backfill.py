"""Read the pull requests and the issues of a repository from GitHub, and queue them for indexing.

Usage: uv run scripts/backfill.py OWNER/REPO [--kind all|pull-requests|issues|links]
                                  [--since 2026-01-01] [--no-cache] [--limit 1000]
       uv run scripts/backfill.py https://github.com/OWNER/REPO

The repository is `OWNER/REPO`, or the URL of its page on github.com, with or without the scheme
(`https://github.com/OWNER/REPO` and `github.com/OWNER/REPO`). A trailing `/` or `.git` is
accepted. Only github.com is supported.

`--kind` says what to read: `pull-requests`, `issues`, `links`, or `all` (the default). The script
calls the GitHub REST API (`GET /repos/{owner}/{repo}/pulls?state=all` and `GET
/repos/{owner}/{repo}/issues?state=all`). GitHub also puts the pull requests in the list of issues,
and the script leaves them out. It saves each pull request as a synthetic `pull_request` event, and
each issue as a synthetic `issues` event (the action is `backfill` for both), with a job, in one
transaction. The service does the rest, as for a real webhook: its job workers project the pull
request or the issue and index it. If the service is not running, the jobs wait in the table `jobs`
until it runs. Because the events are in `webhook_events`, a rebuild of the tables
(scripts/rebuild-tables.py) keeps the backfilled items.

You can run the script again at any time. An item that did not change has the same delivery ID,
so its event is saved once. It gets one more job, and the job does not embed it again because its
text has the same hash.

The script remembers the ETag of each page that GitHub gave, in the file `tmp/github-etags.csv`
(git ignores `tmp/`). On the next run it asks GitHub "has this page changed?", and GitHub answers
`304 Not Modified` for a page that did not change. The script then skips the page, and the
request does not count against the rate limit. A page is remembered only after all its items
were saved. `--no-cache` reads every page again and does not use or change the file. Use it, or
delete the file, if you deleted rows of `webhook_events` and want the items back.

`links` reads the links that the events do not tell us: the links made by hand between a pull
request and an issue (only with a token), and the "relates to" links of each issue. With a token
it reads 100 items with one request, and waits when GitHub says that the limit is reached. Without
a token, the "relates to" links take one request for each issue. It saves a synthetic `links`
event for each item whose links changed, as soon as it reads the item. It always reads all the
items: `--since` and the ETags do not apply to it.

`--since` is a date or a time with a time zone (for example `2026-01-01` or
`2026-01-01T12:00:00+00:00`). A date has the time zone UTC. The script reads only the items that
were updated on or after it. Without `--since`, it reads all of them.

`--limit N` reads in batches: each run queues at most N pull requests and at most N issues, the
most recently created first, and the next run continues where this one stopped. The position of
each list is in `tmp/backfill-{pulls,issues}-{owner}--{repo}.json`. `--no-cache` starts again
from the newest item. A batch does not use the ETags, does not read the links, and does not go
with `--since`. An item that is made after the first batch is not read by a later batch: use
`--since` for it.

With `--queue`, the script does not read GitHub. It adds one backfill job, and
`scripts/backfiller.py` does it: it saves its progress after each page, and tries again after an
error (see ADR 0020). It does not read the links, and it does not use the ETags.

The script reads INDEXER_DATABASE_URL. It reads INDEXER_GITHUB_TOKEN if it is set (a public
repository works without a token, but GitHub gives few requests per hour). The script never
prints the token.

Exit code: 0 when it finished, 1 on an error, 2 when the arguments or the settings are not valid.
"""

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.backfill_queue_postgres_adapter import BackfillQueuePostgresAdapter
from indexer.adapters.outbound.backfill_state_file_adapter import BackfillStateFileAdapter
from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryStorePostgresAdapter,
)
from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.adapters.outbound.link_projection_postgres_adapter import (
    LinkProjectionPostgresAdapter,
)
from indexer.domain.backfill_job import BackfillRequest
from indexer.ports.github_client import GitHubError, ListName
from indexer.services.backfill_batch import BackfillBatch
from indexer.services.backfill_issues import BackfillIssues
from indexer.services.backfill_links import BackfillLinks
from indexer.services.backfill_pull_requests import BackfillPullRequests, BackfillResult

ETAG_FILE = Path(__file__).resolve().parent.parent / "tmp" / "github-etags.csv"


STATE_FOLDER = ETAG_FILE.parent

KINDS = ("pull-requests", "issues", "links")
LINKS_MAX_WAIT_SECONDS = 3700.0
"""A little more than the hour of a GitHub rate limit."""
BATCH_LISTS: dict[str, ListName] = {"pull-requests": "pulls", "issues": "issues"}


@dataclass(frozen=True)
class KindResult:
    """What the script did for one kind of item."""

    kind: str
    result: BackfillResult
    not_modified: int  # the pages that GitHub said did not change
    complete: bool | None = None  # for a batch: the whole list was read


async def backfill(
    url: str,
    token: str | None,
    owner: str,
    repository: str,
    since: datetime | None,
    *,
    kinds: tuple[str, ...] = KINDS,
    use_cache: bool = True,
    limit: int | None = None,
) -> list[KindResult]:
    """Run the backfill for each kind, in the order of `KINDS`. Give one result for each."""
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        github = GitHubClientHttpxAdapter(token, etag_file=ETAG_FILE if use_cache else None)
        store = DeliveryStorePostgresAdapter(pool)
        try:
            results: list[KindResult] = []
            for kind in (kind for kind in KINDS if kind in kinds):
                if limit is not None:
                    batch = BackfillBatch(github, store, BackfillStateFileAdapter(STATE_FOLDER))
                    result, complete = await batch.run(
                        owner,
                        repository,
                        BATCH_LISTS[kind],
                        limit=limit,
                        restart=not use_cache,
                    )
                    results.append(KindResult(kind, result, 0, complete))
                    continue
                if kind == "links":
                    results.append(await backfill_links(pool, token, store, owner, repository))
                    continue
                use_case = (
                    BackfillPullRequests(github, store)
                    if kind == "pull-requests"
                    else BackfillIssues(github, store)
                )
                before = github.pages_not_modified
                result = await use_case.run(owner, repository, since=since)
                results.append(KindResult(kind, result, github.pages_not_modified - before))
            return results
        finally:
            await github.aclose()


async def backfill_links(
    pool: AsyncConnectionPool,
    token: str | None,
    store: DeliveryStorePostgresAdapter,
    owner: str,
    repository: str,
) -> KindResult:
    """Read the links. It has its own client with no ETags: it needs the whole lists."""
    if token is None:
        print("note: INDEXER_GITHUB_TOKEN is not set, so links made by hand are not read")
        github = GitHubClientHttpxAdapter()
    else:
        # The limit of a token resets each hour, so the script can wait for it.
        github = GitHubClientHttpxAdapter(token, max_wait=LINKS_MAX_WAIT_SECONDS)
    try:
        links = LinkProjectionPostgresAdapter(pool)
        use_case = BackfillLinks(github, store, links, token=token is not None)
        return KindResult("link changes", await use_case.run(owner, repository), 0)
    finally:
        await github.aclose()


async def queue_job(url: str, request: BackfillRequest) -> tuple[int, bool]:
    connections: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with connections as pool:
        await pool.open()
        return await BackfillQueuePostgresAdapter(pool).add(request)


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


def positive(value: str) -> int:
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError("must be a number, 1 or more")
    return int(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "repository",
        type=repository_name,
        metavar="OWNER/REPO",
        help="OWNER/REPO, or the URL of the repository on github.com",
    )
    parser.add_argument(
        "--kind",
        choices=("all", *KINDS),
        default="all",
        help="what to read: pull requests, issues, links, or all (the default)",
    )
    parser.add_argument("--since", type=moment, help="only items updated on or after this")
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="read every page again, and do not use or change the remembered ETags",
    )
    parser.add_argument(
        "--limit",
        type=positive,
        help="queue at most this many of each kind, and continue from there the next time",
    )
    parser.add_argument(
        "--queue",
        action="store_true",
        help="add a backfill job for scripts/backfiller.py, and do not read GitHub",
    )
    args = parser.parse_args(argv)
    if args.queue and (args.no_cache or args.kind == "links"):
        parser.error("--queue does not go with --no-cache or --kind links")
    kinds = KINDS if args.kind == "all" else (args.kind,)
    if args.limit is not None and not args.queue:
        if args.since is not None:
            parser.error("--limit does not go with --since")
        if args.kind == "links":
            parser.error("--limit does not go with --kind links")
        if "links" in kinds:
            print("note: a batch does not read the links")
            kinds = tuple(kind for kind in kinds if kind != "links")

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    token = os.environ.get("INDEXER_GITHUB_TOKEN") or None
    owner, name = args.repository
    if args.queue:
        request = BackfillRequest(
            owner,
            name,
            issues="issues" in kinds,
            pull_requests="pull-requests" in kinds,
            since=args.since,
            item_limit=args.limit,
        )
        try:
            job_id, new = asyncio.run(queue_job(url, request))
        except psycopg.Error as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        state = "added" if new else "it was waiting already"
        print(f"backfill job {job_id}: {state}. Run scripts/backfiller.py to do it.")
        return 0
    try:
        results = asyncio.run(
            backfill(
                url,
                token,
                owner,
                name,
                args.since,
                kinds=kinds,
                use_cache=not args.no_cache,
                limit=args.limit,
            )
        )
    except (psycopg.Error, GitHubError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for item in results:
        queued = f"queued {item.result.saved} {item.kind.replace('-', ' ')}"
        if item.complete is None:
            detail = f"{item.result.skipped} skipped, {item.not_modified} pages not modified"
        else:
            state = "the list is complete" if item.complete else "run again to continue"
            detail = f"{item.result.skipped} skipped, {state}"
        print(f"{queued} ({detail})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
