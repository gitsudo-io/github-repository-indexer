"""Empty a table that is a projection of the events, and fill it again from the events.

Usage: uv run scripts/rebuild-tables.py --table pull_requests

The tables are `owners`, `repositories`, `labels` and `pull_requests`. Each one is rebuilt alone:
the script writes only that table. (`pull_requests` also has its rows in `pull_request_labels`,
so it deletes and writes those too.)

The events in `webhook_events` are the source of truth. A table such as `pull_requests` is
derived from them, so it can be deleted and made again at any time. See
docs/development.md, section 10.1.

A table has foreign keys to other tables. The order is: `owners`, then `repositories`, then
`labels` and `pull_requests`. If you rebuild a table when the table before it has old or missing
rows, a foreign key can fail. The script then says so, and tells you which table to rebuild
first. The checks of the foreign keys run at the commit, so a table that other tables point to
can be rebuilt too, if the events name all the rows that are used.

The script reads the database URL from INDEXER_DATABASE_URL. It deletes all the rows of the
table and replays the events in one transaction. If anything fails, the transaction is rolled
back and the table keeps its rows.

Exit code: 0 when the table is rebuilt, 1 on an error, 2 when the arguments or the settings are
not valid.
"""

import argparse
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import psycopg

from indexer.adapters.outbound.pull_request_sql import (
    DELETE_PULL_REQUEST_LABELS,
    INSERT_PULL_REQUEST_LABEL,
    UPSERT_LABEL,
    UPSERT_OWNER,
    UPSERT_PULL_REQUEST,
    UPSERT_REPOSITORY,
    label_params,
    owner_params,
    pull_request_label_params,
    pull_request_params,
    repository_params,
)
from indexer.domain.pull_request_snapshot import (
    InvalidPullRequestEventError,
    PullRequestSnapshot,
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

    def count(self, changed: int) -> None:
        """Count a row that a replay wrote (`changed` is 1) or skipped as older (0)."""
        if changed:
            self.applied += 1
        else:
            self.older += 1


# What each table needs: the SQL tables that the rebuild deletes (children first), and what it
# writes for one snapshot. For `labels`, `applied` and `older` count labels, not events.
Writer = Callable[[psycopg.Connection, PullRequestSnapshot, Report], None]


def write_owner(conn: psycopg.Connection, snapshot: PullRequestSnapshot, report: Report) -> None:
    report.count(conn.execute(UPSERT_OWNER, owner_params(snapshot)).rowcount)


def write_repository(
    conn: psycopg.Connection, snapshot: PullRequestSnapshot, report: Report
) -> None:
    report.count(conn.execute(UPSERT_REPOSITORY, repository_params(snapshot)).rowcount)


def write_labels(conn: psycopg.Connection, snapshot: PullRequestSnapshot, report: Report) -> None:
    for label in snapshot.labels:
        report.count(conn.execute(UPSERT_LABEL, label_params(snapshot, label)).rowcount)


def write_pull_request(
    conn: psycopg.Connection, snapshot: PullRequestSnapshot, report: Report
) -> None:
    changed = conn.execute(UPSERT_PULL_REQUEST, pull_request_params(snapshot)).rowcount
    report.count(changed)
    if changed:
        # The event has the full list of labels, so it replaces the links of the pull request.
        conn.execute(DELETE_PULL_REQUEST_LABELS, (snapshot.pull_request_id,))
        for label in snapshot.labels:
            conn.execute(INSERT_PULL_REQUEST_LABEL, pull_request_label_params(snapshot, label))


@dataclass(frozen=True)
class Table:
    """A table that can be rebuilt: the SQL tables to empty first, and the writer."""

    delete: tuple[str, ...]
    write: Writer


TABLES: dict[str, Table] = {
    "owners": Table(("repository_owners",), write_owner),
    "repositories": Table(("repositories",), write_repository),
    "labels": Table(("labels",), write_labels),
    # The rows of `pull_request_labels` point to the pull requests, so they go first.
    "pull_requests": Table(("pull_request_labels", "pull_requests"), write_pull_request),
}

# For each foreign key: the table that has it, and the table that it points to (their names for
# `--table`). The pairs tell which table to rebuild when a foreign key fails.
FOREIGN_KEYS: dict[str, tuple[str, str]] = {
    "repositories_owner_id_fkey": ("repositories", "owners"),
    "labels_repository_id_fkey": ("labels", "repositories"),
    "pull_requests_repository_id_fkey": ("pull_requests", "repositories"),
    "pull_request_labels_pull_request_id_fkey": ("pull_requests", "pull_requests"),
    "pull_request_labels_label_id_fkey": ("pull_requests", "labels"),
}


def pull_request_snapshots(
    conn: psycopg.Connection, report: Report
) -> Iterator[PullRequestSnapshot]:
    """Read the `pull_request` events in the replay order. Skip those that cannot be read."""
    # A named cursor reads the events in parts, so they are not all in memory at once.
    with conn.cursor(name="pull_request_events") as events:
        events.execute(SELECT_PULL_REQUEST_EVENTS)
        for delivery_id, payload in events:
            report.events += 1
            try:
                yield parse_pull_request_event(payload)
            except InvalidPullRequestEventError as error:
                report.invalid += 1
                print(f"warning: skipped {delivery_id}: {error}")


def rebuild(conn: psycopg.Connection, table: Table) -> Report:
    """Delete the rows of the table, and write them again from the `pull_request` events."""
    report = Report()
    # The checks of the foreign keys wait for the commit, so one table can be rebuilt alone.
    conn.execute("SET CONSTRAINTS ALL DEFERRED")
    for name in table.delete:
        report.deleted += conn.execute(f"DELETE FROM {name}").rowcount  # ty: ignore[no-matching-overload]
    for snapshot in pull_request_snapshots(conn, report):
        table.write(conn, snapshot, report)
    return report


def foreign_key_hint(error: psycopg.errors.ForeignKeyViolation, table_name: str) -> str | None:
    """Tell which table to rebuild first, from the foreign key that failed."""
    pair = FOREIGN_KEYS.get(error.diag.constraint_name or "")
    if pair is None or pair[0] == pair[1]:
        return None
    child, parent = pair
    if table_name == child:
        return (
            f"{child} points to {parent}, and {parent} has old or missing rows. "
            f"Rebuild {parent} first: uv run scripts/rebuild-tables.py --table {parent}"
        )
    return (
        f"{child} still has rows that point to rows of {parent} that the events do not name. "
        f"Rebuild {child}: uv run scripts/rebuild-tables.py --table {child}"
    )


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
        choices=list(TABLES),
        help="the table to empty and to fill again from the events",
    )
    args = parser.parse_args(argv)

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2

    try:
        with psycopg.connect(url) as conn, conn.transaction():
            report = rebuild(conn, TABLES[args.table])
    except psycopg.OperationalError as error:
        print(f"error: cannot connect to Postgres: {error}", file=sys.stderr)
        return 1
    except psycopg.errors.ForeignKeyViolation as error:
        message = f"error: {args.table} was not rebuilt (it keeps its rows):\n  {error_text(error)}"
        hint = foreign_key_hint(error, args.table)
        print(message + (f"\n  hint: {hint}" if hint else ""), file=sys.stderr)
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
