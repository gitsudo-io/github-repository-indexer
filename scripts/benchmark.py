"""Benchmark `/search` of a running service: requests per second and latency.

Usage: uv run scripts/benchmark.py
       uv run scripts/benchmark.py --duration 60 --warmup 10 --concurrency 8
       uv run scripts/benchmark.py --mode hybrid --rerank on

For each mode (`hybrid`, `lexical`, `dense`) and each setting of `rerank` (off, on), the script
sends `POST /search` requests for `--duration` seconds (30 by default), with `--concurrency`
requests at the same time. Before that, it sends requests for `--warmup` seconds (5 by default),
in the same way, and it does not count them: the first request loads the models, and the
database needs a moment to fill its caches. Use `--warmup 0` for no warm-up.

Each query is a few words from `scripts/benchmark_words.txt` (words from the pull requests).
The queries come from a fixed seed, so each run of the script sends the same ones, in the same
order, to every configuration.

It prints a Markdown table: the number of requests, the errors, the requests per second, and the
mean, p50, p95, p99 and maximum latency in milliseconds. It does not measure the accuracy of the
results (see `scripts/evaluate-search.py` for that).

The service must run (`uvicorn indexer.app:app --port 8080`). The URL is `--url`, or
`http://127.0.0.1:INDEXER_PORT` (the port is 8080 if it is not set). Note that the service and the
script share the computer, and the reranked searches use the model, so the numbers are for this
machine only. A reranked search takes seconds, so use a longer `--duration` for it. A request
that is running at the end of a period is finished and counted.

Exit code: 0 when it finished, 1 when the service is not reachable, 2 when the arguments are not
valid.
"""

import argparse
import asyncio
import collections
import os
import random
import statistics
import sys
import time
from pathlib import Path

import httpx2

from indexer.domain.evaluation import percentile

MODES = ("hybrid", "lexical", "dense")
RERANK_SETTINGS: dict[str, tuple[bool, ...]] = {
    "all": (False, True),
    "off": (False,),
    "on": (True,),
}
"""The values of `rerank` that each choice of `--rerank` runs."""
WORDS_FILE = Path(__file__).with_name("benchmark_words.txt")


def load_words(path: Path) -> list[str]:
    words = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    if not words:
        raise ValueError(f"{path} has no words")
    return words


def make_queries(words: list[str], count: int, words_per_query: int, seed: int) -> list[str]:
    chooser = random.Random(seed)
    return [" ".join(chooser.choices(words, k=words_per_query)) for _ in range(count)]


async def request(
    client: httpx2.AsyncClient, query: str, mode: str, rerank: bool, limit: int
) -> tuple[float, str | None]:
    """Send one search. Return the time in milliseconds, and the error (None if it worked)."""
    body: dict[str, str | bool | int] = {
        "query": query,
        "mode": mode,
        "rerank": rerank,
        "limit": limit,
    }
    started = time.perf_counter()
    error: str | None = None
    try:
        response = await client.post("/search", json=body)
        if response.status_code != 200:
            error = f"HTTP {response.status_code}: {response.text[:200]}"
    except httpx2.HTTPError as exception:
        error = f"{type(exception).__name__}: {exception}"
    return (time.perf_counter() - started) * 1000, error


async def run_configuration(
    client: httpx2.AsyncClient,
    queries: list[str],
    mode: str,
    rerank: bool,
    *,
    warmup: float,
    duration: float,
    concurrency: int,
    limit: int,
) -> tuple[list[float], collections.Counter[str], float]:
    """Warm up, then measure. Return the latencies of the good requests, the errors and the seconds.

    The errors are a count of each kind of error (the HTTP status and the start of the answer, or
    the exception).

    The warm-up sends the same kind of requests as the measurement, and keeps nothing.
    """
    next_query = 0

    async def send_for(seconds: float) -> tuple[list[float], collections.Counter[str], float]:
        nonlocal next_query
        latencies: list[float] = []
        errors: collections.Counter[str] = collections.Counter()
        deadline = time.perf_counter() + seconds

        async def worker() -> None:
            nonlocal next_query
            while time.perf_counter() < deadline:
                query = queries[next_query % len(queries)]
                next_query += 1
                milliseconds, error = await request(client, query, mode, rerank, limit)
                if error is None:
                    latencies.append(milliseconds)
                else:
                    errors[f"{query!r}: {error}"] += 1

        started = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(concurrency)))
        return latencies, errors, time.perf_counter() - started

    if warmup > 0:
        await send_for(warmup)
    return await send_for(duration)


def row(name: str, latencies: list[float], error_count: int, seconds: float) -> str:
    if not latencies:
        return f"| {name} | 0 | {error_count} | 0.0 | - | - | - | - | - |"
    return (
        f"| {name} | {len(latencies)} | {error_count} | {len(latencies) / seconds:.1f} "
        f"| {statistics.fmean(latencies):.0f} | {percentile(latencies, 0.5):.0f} "
        f"| {percentile(latencies, 0.95):.0f} | {percentile(latencies, 0.99):.0f} "
        f"| {max(latencies):.0f} |"
    )


class Arguments(argparse.Namespace):
    """The command line, with a type and a default for each option."""

    mode: str = "all"
    rerank: str = "all"
    warmup: float = 5.0
    duration: float = 30.0
    concurrency: int = 4
    words_per_query: int = 3
    limit: int = 10
    seed: int = 1
    words_file: Path = WORDS_FILE
    url: str = f"http://127.0.0.1:{os.environ.get('INDEXER_PORT', '8080')}"


HEADER = [
    "| Configuration | Requests | Errors | Req/s | Mean ms | p50 ms | p95 ms | p99 ms | Max ms |",
    "| :-- | --: | --: | --: | --: | --: | --: | --: | --: |",
]


async def benchmark(args: Arguments) -> int:
    words = load_words(args.words_file)
    queries = make_queries(words, 1000, args.words_per_query, args.seed)
    modes = MODES if args.mode == "all" else (args.mode,)
    rerank_values = RERANK_SETTINGS[args.rerank]

    lines = list(HEADER)
    error_lines: list[str] = []
    async with httpx2.AsyncClient(base_url=args.url, timeout=300.0) as client:
        try:
            await client.get("/healthz")
        except httpx2.HTTPError as error:
            print(f"error: the service is not reachable at {args.url}: {error}", file=sys.stderr)
            return 1
        for mode in modes:
            for rerank in rerank_values:
                name = f"{mode}, rerank {'on' if rerank else 'off'}"
                print(f"running {name} ...", file=sys.stderr, flush=True)
                latencies, errors, seconds = await run_configuration(
                    client,
                    queries,
                    mode,
                    rerank,
                    warmup=args.warmup,
                    duration=args.duration,
                    concurrency=args.concurrency,
                    limit=args.limit,
                )
                lines.append(row(name, latencies, errors.total(), seconds))
                error_lines += [f"- {name}: {count} x {text}" for text, count in errors.items()]
    print("\n".join(lines))
    settings_text = ", ".join(
        [
            f"{args.warmup:g} s of warm-up and {args.duration:g} s of measurement for each run",
            f"{args.concurrency} at the same time",
            f"{args.words_per_query} words for each query",
            f"limit {args.limit}",
            f"seed {args.seed}",
        ]
    )
    print(f"\n{settings_text}.")
    if error_lines:
        print("\nErrors (the query, then the HTTP status and the start of the answer):")
        print("\n".join(error_lines))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    defaults = Arguments
    parser.add_argument("--mode", choices=(*MODES, "all"), default=defaults.mode)
    parser.add_argument("--rerank", choices=("off", "on", "all"), default=defaults.rerank)
    parser.add_argument(
        "--warmup", type=float, default=defaults.warmup, help="seconds of warm-up for each run"
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=defaults.duration,
        help="seconds of measurement for each run",
    )
    parser.add_argument(
        "--concurrency", type=int, default=defaults.concurrency, help="requests at the same time"
    )
    parser.add_argument("--words-per-query", type=int, default=defaults.words_per_query)
    parser.add_argument("--limit", type=int, default=defaults.limit, help="results for each search")
    parser.add_argument("--seed", type=int, default=defaults.seed)
    parser.add_argument("--words-file", type=Path, default=defaults.words_file)
    parser.add_argument("--url", default=defaults.url)
    args = parser.parse_args(argv, namespace=Arguments())
    if args.duration <= 0:
        parser.error("--duration must be more than 0")
    if args.warmup < 0:
        parser.error("--warmup must be 0 or more")
    if args.concurrency < 1 or args.words_per_query < 1:
        parser.error("--concurrency and --words-per-query must be 1 or more")
    if not 1 <= args.limit <= 50:
        parser.error("--limit must be from 1 to 50")
    try:
        load_words(args.words_file)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return asyncio.run(benchmark(args))


if __name__ == "__main__":
    sys.exit(main())
