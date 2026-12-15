"""Write the queries of `scripts/benchmark.py` to `scripts/benchmark_queries.txt`.

Usage: uv run scripts/make-benchmark-queries.py
       uv run scripts/make-benchmark-queries.py --count 500 --words 2 --seed 7

Each query is a few words of one pull request (its title and its description). All words of a
query come from the same pull request, so a lexical search (which needs all the words) finds at
least that pull request. A word has at least 4 letters, and it is in lower case. The same seed
gives the same file.

The script reads the pull requests of the repositories `--repository` (`OWNER/NAME`, can be
given more than once; by default `gitsudo-io/github-repository-indexer` and
`yaml-schema/yaml-schema`) from the database of INDEXER_DATABASE_URL. Run it again when
the pull requests change, and commit the file.

Exit code: 0 when it finished, 1 on an error, 2 when the arguments or the settings are not valid.
"""

import argparse
import os
import random
import re
import sys
from collections.abc import Sequence
from pathlib import Path

import psycopg

QUERIES_FILE = Path(__file__).with_name("benchmark_queries.txt")
REPOSITORIES = ["gitsudo-io/github-repository-indexer", "yaml-schema/yaml-schema"]
MIN_LETTERS = 4
WORD = re.compile(rf"[a-z]{{{MIN_LETTERS},}}")


def words_of(text: str) -> list[str]:
    """The distinct words of the text (lower case, at least 4 letters), in order of first use."""
    return list(dict.fromkeys(WORD.findall(text.lower())))


def make_queries(
    documents: Sequence[str], count: int, words_per_query: int, seed: int
) -> list[str]:
    """Make up to `count` distinct queries. Each one has words of a single document.

    A document with fewer words than `words_per_query` is not used. Returns fewer queries than
    `count` if the documents cannot make more.
    """
    usable = [words for words in map(words_of, documents) if len(words) >= words_per_query]
    if not usable:
        return []
    chooser = random.Random(seed)
    queries: dict[str, None] = {}
    attempts = 0
    while len(queries) < count and attempts < count * 20:
        attempts += 1
        words = chooser.choice(usable)
        queries[" ".join(chooser.sample(words, words_per_query))] = None
    return list(queries)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--count", type=int, default=1000, help="number of queries")
    parser.add_argument("--words", type=int, default=3, help="words in each query")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument(
        "--repository", action="append", help="OWNER/NAME to use (default: the two above)"
    )
    parser.add_argument("--output", type=Path, default=QUERIES_FILE)
    args = parser.parse_args(argv)
    if args.count < 1 or args.words < 1:
        parser.error("--count and --words must be 1 or more")
    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(url) as connection:
            rows = connection.execute(
                """
                SELECT p.title || ' ' || coalesce(p.body, '')
                FROM pull_requests p
                JOIN repositories r ON r.id = p.repository_id
                JOIN repository_owners o ON o.id = r.owner_id
                WHERE o.name || '/' || r.name = ANY(%s)
                ORDER BY p.id
                """,
                [args.repository or REPOSITORIES],
            ).fetchall()
    except psycopg.Error as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    queries = make_queries([row[0] for row in rows], args.count, args.words, args.seed)
    if not queries:
        print("error: no pull request has enough words", file=sys.stderr)
        return 1
    args.output.write_text("\n".join(queries) + "\n")
    print(f"wrote {len(queries)} queries from {len(rows)} pull requests to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
