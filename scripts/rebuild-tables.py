"""Empty tables that are projections of the events, and fill them again from the events.

Usage: uv run scripts/rebuild-tables.py --table pull_requests
       uv run scripts/rebuild-tables.py --table labels,pull_requests
       uv run scripts/rebuild-tables.py --table labels --table pull_requests
       uv run scripts/rebuild-tables.py --all

The tables are `owners`, `repositories`, `labels` and `pull_requests`. `--table` can be given
more than once, and each value can be a list with commas. `--all` means all the tables. The
script writes only the tables that you ask for. (`pull_requests` also has its rows in
`pull_request_labels`, so it deletes and writes those too.)

The tables depend on each other through foreign keys. `DEPENDS_ON` is the graph of these
dependencies. When you ask for more than one table, the script puts them in the order of the
graph, and does one pass over the events. For each event it writes the tables that the event
needs first (for example `labels`), and then the tables that need them (`pull_requests`).

The events in `webhook_events` are the source of truth. A table such as `pull_requests` is
derived from them, so it can be deleted and made again at any time. See
docs/development.md, section 10.1.

If you rebuild a table when a table that it needs has old or missing rows, a foreign key can
fail. The script then says so, and tells you which table to rebuild with it. The checks of the
foreign keys run at the commit, so a table that other tables point to can be rebuilt too, if
the events name all the rows that are used.

The script reads the database URL from INDEXER_DATABASE_URL. It deletes all the rows of the
tables and replays the events in one transaction. If anything fails, the transaction is rolled
back and the tables keep their rows.

Exit code: 0 when the tables are rebuilt, 1 on an error, 2 when the arguments or the settings
are not valid.
"""

import argparse
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from graphlib import TopologicalSorter

import psycopg

from indexer.adapters.outbound.pull_request_sql import (
    DELETE_PULL_REQUEST_LABELS,
    INSERT_PULL_REQUEST_LABEL,
    UPSERT_PULL_REQUEST,
    pull_request_label_params,
    pull_request_params,
)
from indexer.adapters.outbound.repository_sql import (
    UPSERT_LABEL,
    UPSERT_OWNER,
    UPSERT_REPOSITORY,
    label_params,
    owner_params,
    repository_params,
)
from indexer.domain.pull_request_snapshot import (
    InvalidPullRequestEventError,
    PullRequestSnapshot,
    parse_pull_request_event,
)

# The events of one pull request are replayed in the order of their own `updated_at`, and
# then in the order that they arrived. So the last event of a pull request is the newest one.
# The SQL is the same as the one of the job (see `pull_request_sql.py`).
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

# The tables that each table needs: a table can only be written after these. `pull_requests`
# needs the owners and the repositories (the repository of a pull request), and the labels (the
# links in `pull_request_labels`). `labels` needs the repositories as well, because each label
# belongs to a repository.
DEPENDS_ON: dict[str, tuple[str, ...]] = {
    "owners": (),
    "repositories": ("owners",),
    "labels": ("repositories",),
    "pull_requests": ("owners", "repositories", "labels"),
}


def build_order(selected: set[str]) -> list[str]:
    """Put the selected tables in an order where each one comes after the tables it needs."""
    order = TopologicalSorter(DEPENDS_ON).static_order()
    return [name for name in order if name in selected]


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


def rebuild(conn: psycopg.Connection, names: list[str]) -> tuple[Report, dict[str, Report]]:
    """Delete the rows of the tables, and write them again from the `pull_request` events.

    `names` is in the order of `build_order`. The events are read once. For each event, the
    tables are written in that order. Returns the report of the events, and a report for each
    table (`deleted`, `applied` and `older`).
    """
    events = Report()
    reports = {name: Report() for name in names}
    # The checks of the foreign keys wait for the commit, so one table can be rebuilt alone.
    conn.execute("SET CONSTRAINTS ALL DEFERRED")
    for name in reversed(names):  # the tables that need other tables go first
        for sql_table in TABLES[name].delete:
            reports[name].deleted += conn.execute(f"DELETE FROM {sql_table}").rowcount  # pyright: ignore[reportArgumentType, reportCallIssue]
    for snapshot in pull_request_snapshots(conn, events):
        for name in names:
            TABLES[name].write(conn, snapshot, reports[name])
    return events, reports


def foreign_key_hint(error: psycopg.errors.ForeignKeyViolation, selected: set[str]) -> str | None:
    """Tell which table to rebuild, from the foreign key that failed."""
    pair = FOREIGN_KEYS.get(error.diag.constraint_name or "")
    if pair is None or pair[0] == pair[1]:
        return None
    child, parent = pair
    if child in selected and parent not in selected:
        return (
            f"{child} points to {parent}, and {parent} has old or missing rows. "
            f"Rebuild {parent} first: uv run scripts/rebuild-tables.py --table {parent}"
            f" (or both together: --table {parent},{child})"
        )
    if parent in selected and child not in selected:
        return (
            f"{child} still has rows that point to rows of {parent} that the events do not name. "
            f"Rebuild {child}: uv run scripts/rebuild-tables.py --table {child}"
            f" (or both together: --table {parent},{child})"
        )
    return None


def error_text(error: psycopg.Error) -> str:
    diag = error.diag
    lines = [diag.message_primary or str(error)]
    if diag.message_detail:
        lines.append(f"detail: {diag.message_detail}")
    return "\n  ".join(lines)


def table_names(text: str) -> list[str]:
    """Read the value of `--table`: one table, or a list with commas."""
    names = [name.strip() for name in text.split(",") if name.strip()]
    unknown = [name for name in names if name not in TABLES]
    if unknown or not names:
        raise argparse.ArgumentTypeError(
            f"invalid choice: {','.join(unknown) or text!r} (choose from {', '.join(TABLES)})"
        )
    return names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument(
        "--table",
        action="append",
        type=table_names,
        help="a table to empty and to fill again from the events (more than once, or a list"
        f" with commas): {', '.join(TABLES)}",
    )
    which.add_argument("--all", action="store_true", help="rebuild all the tables")
    args = parser.parse_args(argv)
    selected = set(TABLES) if args.all else {name for names in args.table for name in names}
    names = build_order(selected)
    label = ", ".join(names)
    plural = len(names) > 1

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2

    failed = f"{label} {'were' if plural else 'was'} not rebuilt"
    kept = "they keep their rows" if plural else "it keeps its rows"
    try:
        with psycopg.connect(url) as conn, conn.transaction():
            events, reports = rebuild(conn, names)
    except psycopg.OperationalError as error:
        print(f"error: cannot connect to Postgres: {error}", file=sys.stderr)
        return 1
    except psycopg.errors.ForeignKeyViolation as error:
        message = f"error: {failed} ({kept}):\n  {error_text(error)}"
        hint = foreign_key_hint(error, selected)
        print(message + (f"\n  hint: {hint}" if hint else ""), file=sys.stderr)
        return 1
    except psycopg.Error as error:
        print(f"error: {failed} ({kept}):\n  {error_text(error)}", file=sys.stderr)
        return 1

    for name in names:
        report = reports[name]
        print(
            f"rebuilt {name}: deleted {report.deleted}, read {events.events} events, "
            f"applied {report.applied}, older {report.older}, invalid {events.invalid}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
