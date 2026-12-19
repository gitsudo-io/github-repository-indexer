"""Write a training set and an eval set of labelled items, from the database.

Usage: uv run scripts/export-labels.py [--output tmp/labels] [--eval-percent 20]

For each repository, the script writes two Parquet files, `OWNER--REPO.train.parquet` and
`OWNER--REPO.eval.parquet`. One row is one issue or pull request, with its `kind`, `number`,
`html_url`, `title`, `body`, `state` and `labels` (a list of names). The repository is not a
column. It is in the metadata of the file, with the key `repository`, and the key `split` has
`train` or `eval`. The labels include the ones that GitHub creates by default. An item with no
label has an empty list: it is a negative example, or it was never labelled.

The split is stable. It depends only on the ID of the repository, the kind and the number, so a
new run keeps each item in the same file, also after GitHub renames the repository. Each
repository has its own labels, so train and evaluate one repository at a time.

The script reads INDEXER_DATABASE_URL. Exit code: 0 for success, 2 when the settings are not
valid.
"""

import argparse
import hashlib
import os
import sys
from pathlib import Path

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq

# The folder is in .gitignore. The files are big: use `sample-labels.py` for `eval/labels/`.
FOLDER = Path(__file__).resolve().parent.parent / "tmp" / "labels"

SCHEMA = pa.schema(
    [
        ("kind", pa.string()),
        ("number", pa.int32()),
        ("html_url", pa.string()),
        ("title", pa.string()),
        ("body", pa.string()),
        ("state", pa.string()),
        ("labels", pa.list_(pa.string())),
    ]
)

QUERY = """
WITH item_urls AS (
    SELECT 'pull_request' AS kind, id, html_url FROM pull_requests
    UNION ALL
    SELECT 'issue', id, html_url FROM issues
),
item_label_names AS (
    SELECT il.kind, il.id, array_agg(l.name ORDER BY l.name) AS labels
    FROM item_labels il
    JOIN labels l ON l.id = il.label_id
    GROUP BY il.kind, il.id
)
SELECT i.repository_id, i.repository, i.kind, i.number, u.html_url, i.title, i.body, i.state,
       COALESCE(n.labels, '{}') AS labels
FROM items_index i
JOIN item_urls u ON u.kind = i.kind AND u.id = i.id
LEFT JOIN item_label_names n ON n.kind = i.kind AND n.id = i.id
ORDER BY i.repository, i.kind, i.number
"""


def is_eval(repository_id: int, kind: str, number: int, percent: int) -> bool:
    digest = hashlib.sha256(f"{repository_id}/{kind}/{number}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100 < percent


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--output", type=Path, default=FOLDER)
    parser.add_argument("--eval-percent", type=int, default=20)
    args = parser.parse_args()
    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url or not 0 <= args.eval_percent <= 100:
        print(
            "error: set INDEXER_DATABASE_URL, and use --eval-percent from 0 to 100", file=sys.stderr
        )
        return 2
    args.output.mkdir(parents=True, exist_ok=True)
    files: dict[tuple[str, str], list[dict]] = {}
    with psycopg.connect(url) as conn:
        rows = conn.execute(QUERY).fetchall()
    for repository_id, repository, kind, number, html_url, title, body, state, labels in rows:
        part = "eval" if is_eval(repository_id, kind, number, args.eval_percent) else "train"
        record = {
            "kind": kind,
            "number": number,
            "html_url": html_url,
            "title": title,
            "body": body,
            "state": state,
            "labels": labels,
        }
        files.setdefault((repository, part), []).append(record)
    for (repository, part), records in sorted(files.items()):
        path = args.output / f"{repository.replace('/', '--')}.{part}.parquet"
        schema = SCHEMA.with_metadata({"repository": repository, "split": part})
        pq.write_table(pa.Table.from_pylist(records, schema=schema), path, compression="zstd")
        print(f"{path}: {len(records)} items")
    return 0


if __name__ == "__main__":
    sys.exit(main())
