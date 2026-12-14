"""Empty a table that is a projection of the events, and fill it again from the events.

Usage: uv run scripts/rebuild-tables.py --table pull_requests

The events in `webhook_events` are the source of truth. A table such as `pull_requests` is
derived from them, so it can be deleted and made again at any time. See
docs/development.md, section 10.1.

The script reads the database URL from INDEXER_DATABASE_URL. It deletes all the rows of the
table and replays the events in one transaction. If anything fails, the transaction is rolled
back and the table keeps its rows.

Exit code: 0 when the table is rebuilt, 1 on an error, 2 when the arguments or the settings are
not valid.
"""

import argparse
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass

import psycopg

from indexer.adapters.outbound.pull_request_sql import (
    UPSERT_OWNER,
    UPSERT_PULL_REQUEST,
    UPSERT_REPOSITORY,
    owner_params,
    pull_request_params,
    repository_params,
)
from indexer.domain.pull_request_snapshot import (
    InvalidPullRequestEventError,
    parse_pull_request_event,
)

# The events of one pull request are replayed in the order of their own `updated_at`, and
# then in the order that they arrived. So the last event of a pull request is the newest one.
# The SQL is the same as the one of the live projector (see `pull_request_sql.py`).
SELECT_PULL_REQUEST_EVENTS = """
SELECT delivery_id, payload
FROM webhook_events
WHERE event = 'pull_request'
ORDER BY payload #>> '{pull_request,updated_at}', received_at, delivery_id
"""


@dataclass
class Report:
    deleted: int = 0
    events: int = 0
    applied: int = 0
    older: int = 0
    invalid: int = 0


def rebuild_pull_requests(conn: psycopg.Connection) -> Report:
    """Delete all the pull requests, and make them again from the `pull_request` events.

    The repositories and the owners that the events name are also written (the pull requests
    need them for their foreign keys). The script does not delete them.
    """
    report = Report()
    report.deleted = conn.execute("DELETE FROM pull_requests").rowcount
    # A named cursor reads the events in parts, so they are not all in memory at once.
    with conn.cursor(name="pull_request_events") as events:
        events.execute(SELECT_PULL_REQUEST_EVENTS)
        for delivery_id, payload in events:
            report.events += 1
            try:
                snapshot = parse_pull_request_event(payload)
            except InvalidPullRequestEventError as error:
                report.invalid += 1
                print(f"warning: skipped {delivery_id}: {error}")
                continue
            conn.execute(UPSERT_OWNER, owner_params(snapshot))
            conn.execute(UPSERT_REPOSITORY, repository_params(snapshot))
            changed = conn.execute(UPSERT_PULL_REQUEST, pull_request_params(snapshot)).rowcount
            if changed:
                report.applied += 1
            else:
                report.older += 1
    return report


# One function for each table that can be rebuilt. `--all` or more than one table can use this
# later (the order will matter then, because of the foreign keys).
TABLES: dict[str, Callable[[psycopg.Connection], Report]] = {
    "pull_requests": rebuild_pull_requests,
}


def error_text(error: psycopg.Error) -> str:
    diag = error.diag
    lines = [diag.message_primary or str(error)]
    if diag.message_detail:
        lines.append(f"detail: {diag.message_detail}")
    return "\n  ".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--table",
        required=True,
        choices=sorted(TABLES),
        help="the table to empty and to fill again from the events",
    )
    args = parser.parse_args(argv)

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2

    try:
        with psycopg.connect(url) as conn, conn.transaction():
            report = TABLES[args.table](conn)
    except psycopg.OperationalError as error:
        print(f"error: cannot connect to Postgres: {error}", file=sys.stderr)
        return 1
    except psycopg.Error as error:
        print(
            f"error: {args.table} was not rebuilt (it keeps its rows):\n  {error_text(error)}",
            file=sys.stderr,
        )
        return 1

    print(
        f"rebuilt {args.table}: deleted {report.deleted}, read {report.events} events, "
        f"applied {report.applied}, older {report.older}, invalid {report.invalid}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
