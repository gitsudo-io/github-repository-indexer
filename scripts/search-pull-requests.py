"""Call `/search` of a running service and print the results of each mode.

Usage: uv run scripts/search-pull-requests.py "retry logic" ["another query" ...]
       uv run scripts/search-pull-requests.py "cache" --mode lexical --state open --label bug
       uv run scripts/search-pull-requests.py "cache" --mode all

Without `--repository`, the search covers all the repositories that the service indexed. Use
`--repository owner/name` to search one repository.

By default, a reranker puts the best 10 results in a better order (`rerank`). The score that the
script prints is then the score of the reranker (0 to 1). Use `--no-rerank` for the score of the
search alone. The first reranked search takes a few seconds, because the model loads.

Without `--mode`, each query runs in the `hybrid` mode. Use `--mode all` to run the three modes
(`hybrid`, `lexical` and `dense`) and compare them. The service must run
(`uvicorn indexer.app:app --port 8080`). The URL is `--url`, or
`http://127.0.0.1:INDEXER_PORT` (the port is 8080 if it is not set).

Exit code: 0 when all the searches worked, 1 when one failed (the service is not reachable, or
it answered with an error).
"""

import argparse
import os
import sys

import httpx2

MODES = ("hybrid", "lexical", "dense")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("queries", nargs="+", metavar="QUERY")
    parser.add_argument("--mode", choices=(*MODES, "all"), default="hybrid", help="default: hybrid")
    parser.add_argument(
        "--repository", help="owner/name (default: search all the indexed repositories)"
    )
    parser.add_argument("--state", choices=("open", "closed"))
    parser.add_argument("--label", action="append", default=[], help="can be repeated")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument(
        "--rerank",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="rerank the best results (default: on)",
    )
    parser.add_argument(
        "--url", default=f"http://127.0.0.1:{os.environ.get('INDEXER_PORT', '8080')}"
    )
    args = parser.parse_args(argv)

    failed = False
    with httpx2.Client(base_url=args.url, timeout=120.0) as client:
        for query in args.queries:
            for mode in MODES if args.mode == "all" else [args.mode]:
                body = {
                    "query": query,
                    "mode": mode,
                    "repository": args.repository,
                    "state": args.state,
                    "labels": args.label,
                    "limit": args.limit,
                    "rerank": args.rerank,
                }
                try:
                    response = client.post("/search", json=body)
                    response.raise_for_status()
                except httpx2.HTTPError as error:
                    print(f"error: {mode} search for {query!r}: {error}", file=sys.stderr)
                    failed = True
                    continue
                results = response.json()["results"]
                ms = response.elapsed.total_seconds() * 1000
                print(f"\n{query!r} [{mode}] {len(results)} results ({ms:.0f} ms)")
                for hit in results:
                    print(
                        f"  {hit['rerank_score'] or hit['score']:.4f}  "
                        f"{hit['repository']}#{hit['number']} "
                        f"({hit['state']})  {hit['title']}"
                    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
