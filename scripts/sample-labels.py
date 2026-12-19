"""Draw a small sample from the eval file of a repository, for the folder `eval/labels`.

Usage: uv run --extra eval scripts/sample-labels.py INPUT.parquet
           [--output eval/labels/NAME.sample.parquet]
           [--budget 1000000] [--min-per-label 3] [--max-item 6000]

INPUT is an eval file from `scripts/export-labels.py`. The sample comes from the eval split
only, so it never has an item that a training run could see. The sample file has the same
columns and metadata as INPUT, and its `split` is `sample`.

The size of an item is the number of bytes of its text: the URL, the title, the body and the
labels. First, each label gets at least `--min-per-label` items, or all its items if it has
fewer. The script takes the smallest items of the label first. Then it adds random items, with
at most `--max-item` bytes each, until the sample reaches `--budget` bytes. The seed is fixed,
so a new run gives the same sample.

Exit code: 0 for success, 2 when the arguments are not valid.
"""

import argparse
import random
import sys
from collections import defaultdict
from pathlib import Path

import pyarrow.parquet as pq

FOLDER = Path(__file__).resolve().parent.parent / "eval" / "labels"
SEED = 20261218


def text_size(row: dict) -> int:
    parts = [row["html_url"], row["title"], row["body"], *row["labels"]]
    return sum(len(part.encode()) for part in parts if part)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--budget", type=int, default=1_000_000)
    parser.add_argument("--min-per-label", type=int, default=3)
    parser.add_argument("--max-item", type=int, default=6000)
    args = parser.parse_args()
    if not args.input.is_file() or args.budget <= 0 or args.min_per_label < 0:
        print("error: INPUT must be a file, and the numbers must be positive", file=sys.stderr)
        return 2
    output = args.output or FOLDER / args.input.name.replace(".eval.parquet", ".sample.parquet")
    table = pq.read_table(args.input)
    rows = table.to_pylist()
    sizes = [text_size(row) for row in rows]
    by_label: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(rows):
        for name in row["labels"]:
            by_label[name].append(index)
    chosen: set[int] = set()
    for name in sorted(by_label, key=lambda n: len(by_label[n])):  # rare labels first
        have = sum(1 for i in by_label[name] if i in chosen)
        for i in sorted(by_label[name], key=lambda i: sizes[i]):
            if have >= args.min_per_label:
                break
            if i not in chosen:
                chosen.add(i)
                have += 1
    total = sum(sizes[i] for i in chosen)
    rest = [i for i in range(len(rows)) if i not in chosen and sizes[i] <= args.max_item]
    random.Random(SEED).shuffle(rest)
    for i in rest:
        if total + sizes[i] > args.budget:
            continue
        chosen.add(i)
        total += sizes[i]
    metadata = {**(table.schema.metadata or {}), b"split": b"sample"}
    sample = table.take(sorted(chosen)).replace_schema_metadata(metadata)
    output.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(sample, output, compression="zstd")
    covered = {n for i in chosen for n in rows[i]["labels"]}
    print(f"{output}: {len(chosen)} items, {total} bytes, {len(covered)}/{len(by_label)} labels")
    return 0


if __name__ == "__main__":
    sys.exit(main())
