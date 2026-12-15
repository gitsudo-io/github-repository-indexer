"""Load the deliveries that the file store saved in `tmp/` into the table `webhook_events`.

Usage: uv run scripts/local-redelivery.py [--tmp-dir DIR] [--repo-id ID] [--dry-run]

The file store (`INDEXER_SAVE_DELIVERY_FILES=true`) saves each delivery in
`{tmp dir}/{repository id}/deliveries/`, in a folder for its kind. This script reads all of
those files, puts the deliveries in the order of the time when they were saved (the number in
the file name, in milliseconds), and inserts them directly into the database. It does not send
anything to the service. Use it to fill `webhook_events` again, for example after
`scripts/migrate-db.py --reset`. See docs/development.md, section 10.2.

It reads the database URL from INDEXER_DATABASE_URL. The insert is idempotent: a delivery that
is already in the table (same `X-GitHub-Delivery`) stays as it is, so you can run the script
again. All inserts happen in one transaction.

The files have only what the file store saved. So the `body` column gets the JSON text as
saved (pretty printed), not the exact bytes that GitHub sent. The service checked the
signature before it saved the files, and this script does not check it again.

Exit code: 0 on success (also when it skips files), 1 on an error, 2 when the arguments or the
settings are not valid.
"""

import argparse
import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from indexer.adapters.outbound.delivery_store_postgres_adapter import parse_payload
from indexer.domain.delivery import Delivery, InvalidDeliveryError

INSERT = """
INSERT INTO webhook_events
    (delivery_id, target_id, event, action, headers, body, payload, received_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (delivery_id) DO NOTHING
"""


@dataclass(frozen=True)
class SavedDelivery:
    """A delivery that was read from the files, and the time when it was saved."""

    received_at: datetime
    path: Path
    delivery: Delivery


@dataclass
class Report:
    files: int = 0
    inserted: int = 0
    duplicates: int = 0
    skipped: int = 0


def find_header_files(tmp_dir: Path, repo_id: str | None) -> list[Path]:
    """Find the files of the headers: the files whose name is only the number of milliseconds."""
    if repo_id is not None:
        roots = [tmp_dir / repo_id / "deliveries"]
    else:
        roots = sorted(tmp_dir.glob("*/deliveries"))
    files = [
        path
        for root in roots
        if root.is_dir()
        for path in root.rglob("*")
        if path.is_file() and path.name.isdecimal()
    ]
    # Oldest first. The same millisecond in two folders is rare; the path breaks the tie.
    return sorted(files, key=lambda path: (int(path.name), str(path)))


def read_delivery(path: Path) -> SavedDelivery:
    """Read the delivery that the file store saved as `path` (and `path.json`, if it exists)."""
    text = path.read_text(encoding="utf-8")
    body_path = path.with_name(f"{path.name}.json")
    if body_path.is_file():
        header_text, body = text, body_path.read_bytes()
    else:
        # The body was not JSON: the file has the headers, a blank line, and the body.
        header_text, _, body_text = text.partition("\n\n")
        body = body_text.removesuffix("\n").encode("utf-8")
    headers = {}
    for line in header_text.splitlines():
        name, separator, value = line.partition(": ")
        if not separator and not line.endswith(":"):
            raise ValueError(f"not a header line: {line!r}")
        headers[name] = value
    received_at = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=int(path.name))
    return SavedDelivery(received_at, path, Delivery(headers=headers, body=body))


def insert_values(saved: SavedDelivery) -> tuple:
    """The values for `INSERT`. The columns are the same as the ones of the Postgres adapter."""
    delivery = saved.delivery
    payload = parse_payload(delivery.body)
    action = payload.get("action") if isinstance(payload, dict) else None
    return (
        delivery.delivery_id,
        delivery.target_id,
        delivery.event,
        action if isinstance(action, str) else None,
        Jsonb(dict(delivery.headers)),
        delivery.body,
        None if payload is None else Jsonb(payload),
        saved.received_at,
    )


def load(files: list[Path]) -> tuple[list[SavedDelivery], Report]:
    report = Report(files=len(files))
    deliveries = []
    for path in files:
        try:
            deliveries.append(read_delivery(path))
        except (OSError, ValueError, InvalidDeliveryError, json.JSONDecodeError) as error:
            report.skipped += 1
            print(f"warning: skipped {path}: {error}")
    return deliveries, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--tmp-dir",
        type=Path,
        default=Path(os.environ.get("INDEXER_TMP_DIR") or "tmp"),
        help="the folder of the file store (default: INDEXER_TMP_DIR, or tmp)",
    )
    parser.add_argument("--repo-id", help="only this repository ID (default: all of them)")
    parser.add_argument(
        "--dry-run", action="store_true", help="read the files and report, but do not insert"
    )
    args = parser.parse_args(argv)

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url and not args.dry_run:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    if not args.tmp_dir.is_dir():
        print(f"error: {args.tmp_dir} is not a folder", file=sys.stderr)
        return 2

    deliveries, report = load(find_header_files(args.tmp_dir, args.repo_id))
    if args.dry_run:
        print(
            f"dry run: read {report.files} files, {len(deliveries)} deliveries, "
            f"skipped {report.skipped}; nothing was inserted"
        )
        return 0

    try:
        with psycopg.connect(str(url)) as conn, conn.transaction():
            for saved in deliveries:
                if conn.execute(INSERT, insert_values(saved)).rowcount:
                    report.inserted += 1
                else:
                    report.duplicates += 1
    except psycopg.Error as error:
        print(f"error: nothing was inserted: {error}", file=sys.stderr)
        return 1

    print(
        f"read {report.files} files: inserted {report.inserted}, "
        f"already there {report.duplicates}, skipped {report.skipped}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
