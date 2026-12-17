"""Count again how common each word is in the issues and pull requests.

Usage: uv run scripts/refresh-word-stats.py [OWNER/REPO]

Without a repository, it counts all of them. The counts go into `word_stats` and
`word_stats_repositories` (migration 0013). Run it by hand after a backfill: nothing else
updates these tables.

The script reads INDEXER_DATABASE_URL.

Exit code: 0 when it finished, 1 on an error or an unknown repository, 2 when the arguments or
the settings are not valid.
"""

import argparse
import os
import sys

import psycopg

from indexer.adapters.outbound.word_stats_postgres_adapter import WordStatsPostgresAdapter


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("repository", nargs="?", metavar="OWNER/REPO")
    args = parser.parse_args(argv)
    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(url, autocommit=True) as connection:
            refreshed = WordStatsPostgresAdapter(connection).refresh(args.repository)
    except psycopg.Error as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.repository and not refreshed:
        print(f"error: {args.repository} is not in the database", file=sys.stderr)
        return 1
    for item in refreshed:
        print(f"{item.repository}: {item.words} words in {item.documents} items")
    return 0


if __name__ == "__main__":
    sys.exit(main())
