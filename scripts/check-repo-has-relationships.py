"""Look for recorded relations between the issues and pull requests of a repository.

Usage: uv run scripts/check-repo-has-relationships.py OWNER/REPO
       uv run scripts/check-repo-has-relationships.py https://github.com/OWNER/REPO

It looks for:

- `closes`: a pull request closes an issue (from a keyword, or made by hand);
- `relates_to`: an issue "relates to" another (one request for each issue);
- sub-issues and "blocked by" dependencies (from the summaries in the list of issues).

It only reads, and it needs no database. It reads INDEXER_GITHUB_TOKEN and never prints it.
Without a token it skips `closes`, and GitHub gives few requests per hour.

Exit code: 0 when it finished (with or without relations), 1 on an error, 2 when the arguments
are not valid.
"""

import argparse
import asyncio
import os
import sys

from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.ports.github_client import GitHubError


async def check(token: str | None, owner: str, repository: str) -> None:
    github = GitHubClientHttpxAdapter(token)
    try:
        closes: list[str] = []
        pull_requests = 0
        if token:
            async for number, targets in github.list_closing_links(owner, repository):
                pull_requests += 1
                closes += [f"#{number} closes {name}#{issue}" for name, issue in targets]

        relates: list[str] = []
        sub_issues: list[str] = []
        blocked: list[str] = []
        issues = 0
        async for issue in github.list_issues(owner, repository):
            issues += 1
            number = issue["number"]
            for name, other in await github.list_related_issues(owner, repository, number):
                relates.append(f"#{number} relates to {name}#{other}")
            total = (issue.get("sub_issues_summary") or {}).get("total", 0)
            if total:
                sub_issues.append(f"#{number} has {total} sub-issues")
            total = (issue.get("issue_dependencies_summary") or {}).get("total_blocked_by", 0)
            if total:
                blocked.append(f"#{number} is blocked by {total} issues")
    finally:
        await github.aclose()

    print(f"{owner}/{repository}: {issues} issues")
    if token:
        print(f"{pull_requests} pull requests")
    else:
        print("note: INDEXER_GITHUB_TOKEN is not set, so `closes` was not checked")
    for title, found in (
        ("closes", closes),
        ("relates_to", relates),
        ("sub-issues", sub_issues),
        ("blocked by", blocked),
    ):
        if title == "closes" and not token:
            continue
        print(f"\n{title}: {len(found)}")
        for line in found:
            print(f"  {line}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("repository", metavar="OWNER/REPO", help="or its URL on github.com")
    args = parser.parse_args(argv)
    path = args.repository.removeprefix("https://").removeprefix("github.com/")
    parts = path.rstrip("/").removesuffix(".git").split("/")
    if len(parts) != 2 or not all(parts):
        parser.error("the repository must be OWNER/REPO or https://github.com/OWNER/REPO")
    try:
        asyncio.run(check(os.environ.get("INDEXER_GITHUB_TOKEN") or None, *parts))
    except GitHubError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
