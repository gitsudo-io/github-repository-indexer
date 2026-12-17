"""Measure how well `/find-related` finds the recorded links by similarity only.

Usage: uv run --extra embedding scripts/evaluate-related.py eval/links/NAME.yaml [...]
       uv run scripts/evaluate-related.py eval/links/NAME.yaml --no-rerank

For each link of the golden dataset, and in both directions, the script looks for one item in
the related list of the other (the first 10). It prints recall@10 and MRR (mean reciprocal
rank), and the pairs that it did not find. The recorded links do not move items up here:
otherwise each pair would be first. The search covers the repository of the source, and all the
repositories for a link between two of them.

The script reads INDEXER_DATABASE_URL. The items must be indexed (see scripts/backfill.py).
With the reranker it loads the model, and can download it.

Exit code: 0 when it finished, 1 on an error, 2 when the arguments or the settings are not valid.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

import psycopg
import yaml
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.reranker_qwen3_adapter import RerankerQwen3Adapter
from indexer.adapters.outbound.search_backend_postgres_adapter import SearchBackendPostgresAdapter
from indexer.domain.evaluation import InvalidQuerySetError
from indexer.domain.golden_links import GoldenLink, parse_golden_links
from indexer.services.evaluate_related import RelatedReport, evaluate_related
from indexer.services.find_related_items import FindRelatedItems


async def evaluate(url: str, links: list[GoldenLink], rerank: list[bool]) -> str:
    pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
    async with pool:
        await pool.open()
        reranker = RerankerQwen3Adapter()
        finder = FindRelatedItems(SearchBackendPostgresAdapter(pool), reranker)
        reports = {on: await evaluate_related(finder, links, rerank=on) for on in rerank}
    return report_text(reports)


def report_text(reports: dict[bool, RelatedReport]) -> str:
    lines = ["| Rerank | Pairs | Recall@10 | MRR |", "| :-- | --: | --: | --: |"]
    lines += [
        f"| {'on' if on else 'off'} | {len(r.directions)} | {r.recall:.3f} | {r.mrr:.3f} |"
        for on, r in reports.items()
    ]
    for on, report in reports.items():
        missed = [f"- {d.source} -> {d.target}" for d in report.directions if d.rank is None]
        if missed:
            lines += ["", f"Not found (rerank {'on' if on else 'off'}):", *missed]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("datasets", nargs="+", type=Path, metavar="LINKS.yaml")
    parser.add_argument("--no-rerank", action="store_true", help="only without the reranker")
    args = parser.parse_args(argv)
    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        links: list[GoldenLink] = []
        for path in args.datasets:
            links += parse_golden_links(yaml.safe_load(path.read_text()))
    except (OSError, yaml.YAMLError, InvalidQuerySetError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if not links:
        print("error: there are no links", file=sys.stderr)
        return 2
    try:
        rerank = [False] if args.no_rerank else [False, True]
        print(asyncio.run(evaluate(url, links, rerank)))
    except (psycopg.Error, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
