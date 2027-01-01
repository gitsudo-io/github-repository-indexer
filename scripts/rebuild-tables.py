"""Empty tables that are projections of the events, and fill them again from the events.

Usage: uv run scripts/rebuild-tables.py --table pull_requests
       uv run scripts/rebuild-tables.py --table labels,pull_requests
       uv run scripts/rebuild-tables.py --table labels --table pull_requests
       uv run scripts/rebuild-tables.py --all

The tables are `owners`, `repositories`, `labels`, `pull_requests`, `issues` and `links`.
`--table` can be given more than once, and each value can be a list with commas. `--all` means all
the tables. The script writes only the tables that you ask for. (`pull_requests` also has its rows
in `pull_request_labels`, and `issues` in `issue_labels`, so it deletes and writes those too.)
`pull_requests` is made from the `pull_request` events, and `issues` from the `issues` events.
`links` (the table `item_links`) is made from the `pull_request`, `issue_relates_to` and `links`
events. `owners`, `repositories`
and `labels` are made from both kinds of event.

The tables depend on each other through foreign keys. `DEPENDS_ON` is the graph of these
dependencies. When you ask for more than one table, the script puts them in the order of the
graph, and does one pass over the events. For each event it writes the tables that the event
needs first (for example `labels`), and then the tables that need them (`pull_requests`,
`issues`).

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
import heapq
import json
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from graphlib import TopologicalSorter

import psycopg

from indexer.adapters.outbound.issue_sql import (
    DELETE_ISSUE_LABELS,
    INSERT_ISSUE_LABEL,
    SYNC_ISSUE_EMBEDDING,
    UPSERT_ISSUE,
    issue_label_params,
    issue_params,
)
from indexer.adapters.outbound.link_sql import (
    DELETE_BODY_LINKS,
    INSERT_BODY_LINK,
    body_link_key,
    body_link_params,
    link_statements,
)
from indexer.adapters.outbound.pull_request_sql import (
    DELETE_PULL_REQUEST_LABELS,
    INSERT_PULL_REQUEST_LABEL,
    SYNC_PULL_REQUEST_EMBEDDING,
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
from indexer.domain.event_fields import InvalidEventError
from indexer.domain.issue_snapshot import IssueSnapshot, parse_issue_event
from indexer.domain.link_event import LinkPair, LinkReplacement, parse_link_event
from indexer.domain.pull_request_snapshot import (
    PullRequestSnapshot,
    parse_pull_request_event,
)

# The events of one pull request (or one issue) are replayed in the order of their own
# `updated_at`, and then in the order that they arrived. So the last event of an item is the
# newest one. The SQL is the same as the one of the jobs (see `pull_request_sql.py` and
# `issue_sql.py`). Pull requests and issues share one sequence of events: the order is by time.
SELECT_EVENTS = """
SELECT delivery_id, event, payload, received_at
FROM webhook_events
WHERE event = ANY(%s) AND payload IS NOT NULL
ORDER BY coalesce(payload #>> '{pull_request,updated_at}', payload #>> '{issue,updated_at}'),
         received_at, delivery_id
"""

# `payload` is NULL when the body has `\u0000` (Postgres `jsonb` cannot hold U+0000), or when it is
# not JSON. These events are few. The script reads their bodies and puts them in the replay order.
SELECT_EVENTS_WITHOUT_PAYLOAD = """
SELECT delivery_id, event, body, received_at
FROM webhook_events
WHERE event = ANY(%s) AND payload IS NULL
"""

Event = tuple[str, str, object, datetime]
"""The delivery ID, the kind, the payload and the time of arrival."""


@dataclass(frozen=True)
class ReportedLinks:
    """A change of the links that GitHub reports, and when we received it."""

    change: LinkReplacement | LinkPair | None
    at: datetime


Snapshot = PullRequestSnapshot | IssueSnapshot | ReportedLinks

PARSERS: dict[str, Callable[[object, datetime], Snapshot]] = {
    "pull_request": lambda payload, _: parse_pull_request_event(payload),
    "issues": lambda payload, _: parse_issue_event(payload),
    "issue_relates_to": lambda payload, at: ReportedLinks(
        parse_link_event("issue_relates_to", payload), at
    ),
    "links": lambda payload, at: ReportedLinks(parse_link_event("links", payload), at),
}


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
Writer = Callable[[psycopg.Connection, Snapshot, Report], None]


def write_owner(conn: psycopg.Connection, snapshot: Snapshot, report: Report) -> None:
    assert not isinstance(snapshot, ReportedLinks)  # the events of these tables only
    report.count(conn.execute(UPSERT_OWNER, owner_params(snapshot)).rowcount)


def write_repository(conn: psycopg.Connection, snapshot: Snapshot, report: Report) -> None:
    assert not isinstance(snapshot, ReportedLinks)  # the events of these tables only
    report.count(conn.execute(UPSERT_REPOSITORY, repository_params(snapshot)).rowcount)


def write_labels(conn: psycopg.Connection, snapshot: Snapshot, report: Report) -> None:
    assert not isinstance(snapshot, ReportedLinks)  # the events of these tables only
    for label in snapshot.labels:
        report.count(conn.execute(UPSERT_LABEL, label_params(snapshot, label)).rowcount)


def write_pull_request(conn: psycopg.Connection, snapshot: Snapshot, report: Report) -> None:
    assert isinstance(snapshot, PullRequestSnapshot)  # `rebuild` gives it only its own events
    changed = conn.execute(UPSERT_PULL_REQUEST, pull_request_params(snapshot)).rowcount
    report.count(changed)
    if changed:
        # The event has the full list of labels, so it replaces the links of the pull request.
        conn.execute(DELETE_PULL_REQUEST_LABELS, (snapshot.pull_request_id,))
        for label in snapshot.labels:
            conn.execute(INSERT_PULL_REQUEST_LABEL, pull_request_label_params(snapshot, label))
        # `item_embeddings` has the state and the labels too (ADR 0018).
        conn.execute(SYNC_PULL_REQUEST_EMBEDDING, (snapshot.pull_request_id,))


def write_issue(conn: psycopg.Connection, snapshot: Snapshot, report: Report) -> None:
    assert isinstance(snapshot, IssueSnapshot)  # `rebuild` gives it only its own events
    changed = conn.execute(UPSERT_ISSUE, issue_params(snapshot)).rowcount
    report.count(changed)
    if changed:
        # The event has the full list of labels, so it replaces the links of the issue.
        conn.execute(DELETE_ISSUE_LABELS, (snapshot.issue_id,))
        for label in snapshot.labels:
            conn.execute(INSERT_ISSUE_LABEL, issue_label_params(snapshot, label))
        conn.execute(SYNC_ISSUE_EMBEDDING, (snapshot.issue_id,))


def write_links(conn: psycopg.Connection, snapshot: Snapshot, report: Report) -> None:
    if isinstance(snapshot, ReportedLinks):
        if snapshot.change is not None:
            for sql, params in link_statements(snapshot.change, snapshot.at):
                report.count(conn.execute(sql, params).rowcount)  # pyright: ignore[reportArgumentType]
        return
    assert isinstance(snapshot, PullRequestSnapshot)  # `rebuild` gives it only its own events
    # The events come in the order of their time, so the last one of a pull request wins.
    conn.execute(DELETE_BODY_LINKS, body_link_key(snapshot))
    for params in body_link_params(snapshot):
        report.count(conn.execute(INSERT_BODY_LINK, params).rowcount)


@dataclass(frozen=True)
class Table:
    """A table that can be rebuilt: the SQL tables to empty first, the writer, and the events.

    `events` are the kinds of event (`X-GitHub-Event`) that the table is made from.
    """

    delete: tuple[str, ...]
    write: Writer
    events: tuple[str, ...]


TABLES: dict[str, Table] = {
    "owners": Table(("repository_owners",), write_owner, ("pull_request", "issues")),
    "repositories": Table(("repositories",), write_repository, ("pull_request", "issues")),
    "labels": Table(("labels",), write_labels, ("pull_request", "issues")),
    # The rows of `pull_request_labels` point to the pull requests, so they go first.
    "pull_requests": Table(
        ("pull_request_labels", "pull_requests"), write_pull_request, ("pull_request",)
    ),
    # The rows of `issue_labels` point to the issues, so they go first.
    "issues": Table(("issue_labels", "issues"), write_issue, ("issues",)),
    # The links that the bodies of the pull requests name, and those that GitHub reports.
    "links": Table(("item_links",), write_links, ("pull_request", "issue_relates_to", "links")),
}

# The tables that each table needs: a table can only be written after these. `pull_requests`
# needs the owners and the repositories (the repository of a pull request), and the labels (the
# links in `pull_request_labels`). `issues` needs the same tables for its issues and its links in
# `issue_labels`. `labels` needs the repositories as well, because each label
# belongs to a repository.
DEPENDS_ON: dict[str, tuple[str, ...]] = {
    "owners": (),
    "repositories": ("owners",),
    "labels": ("repositories",),
    "pull_requests": ("owners", "repositories", "labels"),
    "issues": ("owners", "repositories", "labels"),
    # `item_links` has no foreign key. It comes last, after the items that it names.
    "links": ("pull_requests", "issues"),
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
    "issues_repository_id_fkey": ("issues", "repositories"),
    "issue_labels_issue_id_fkey": ("issues", "issues"),
    "issue_labels_label_id_fkey": ("issues", "labels"),
}


def replay_order(event: Event) -> tuple[bool, str, datetime, str]:
    """The sort key of `SELECT_EVENTS`: an event with no `updated_at` comes last."""
    delivery_id, _, payload, received_at = event
    updated_at = None
    if isinstance(payload, dict):
        item = payload.get("pull_request") or payload.get("issue")
        if isinstance(item, dict):
            updated_at = item.get("updated_at")
    if not isinstance(updated_at, str):
        return True, "", received_at, delivery_id
    return False, updated_at, received_at, delivery_id


def events_without_payload(
    conn: psycopg.Connection, kinds: tuple[str, ...], report: Report
) -> list[Event]:
    """Read the events that have no `payload` from their bodies, in the replay order."""
    events: list[Event] = []
    rows = conn.execute(SELECT_EVENTS_WITHOUT_PAYLOAD, (list(kinds),))
    for delivery_id, kind, body, received_at in rows:
        try:
            events.append((delivery_id, kind, json.loads(body), received_at))
        except ValueError:
            report.events += 1
            report.invalid += 1
            print(f"warning: skipped {delivery_id}: the body is not JSON")
    return sorted(events, key=replay_order)


def snapshots(
    conn: psycopg.Connection, kinds: tuple[str, ...], report: Report
) -> Iterator[tuple[str, Snapshot]]:
    """Read the events of these kinds in the replay order. Skip those that cannot be read."""
    others = events_without_payload(conn, kinds, report)
    # A named cursor reads the events in parts, so they are not all in memory at once.
    with conn.cursor(name="events") as events:
        events.execute(SELECT_EVENTS, (list(kinds),))
        for delivery_id, kind, payload, received_at in heapq.merge(
            events, others, key=replay_order
        ):
            report.events += 1
            try:
                yield kind, PARSERS[kind](payload, received_at)
            except InvalidEventError as error:
                report.invalid += 1
                print(f"warning: skipped {delivery_id}: {error}")


def rebuild(conn: psycopg.Connection, names: list[str]) -> tuple[Report, dict[str, Report]]:
    """Delete the rows of the tables, and write them again from the events.

    `names` is in the order of `build_order`. The events are read once. For each event, the
    tables that are made from its kind are written, in that order. Returns the report of the
    events, and a report for each table (`deleted`, `applied` and `older`).
    """
    events = Report()
    reports = {name: Report() for name in names}
    # The checks of the foreign keys wait for the commit, so one table can be rebuilt alone.
    conn.execute("SET CONSTRAINTS ALL DEFERRED")
    for name in reversed(names):  # the tables that need other tables go first
        for sql_table in TABLES[name].delete:
            reports[name].deleted += conn.execute(f"DELETE FROM {sql_table}").rowcount  # pyright: ignore[reportArgumentType, reportCallIssue]
    kinds = tuple(dict.fromkeys(kind for name in names for kind in TABLES[name].events))
    for kind, snapshot in snapshots(conn, kinds, events):
        for name in names:
            if kind in TABLES[name].events:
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
