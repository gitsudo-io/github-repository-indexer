"""Apply the SQL files in db/migrations to the database.

Usage: uv run scripts/migrate-db.py [--strict] [--dir DIR] [--reset]

It reads the database URL from INDEXER_DATABASE_URL. See docs/development.md,
section 9, for the rules.

With --reset, the script first drops the database and creates it again. It
asks the operator to type "yes" before it changes anything.

Exit code: 0 when the run is complete, 1 on an error (or on a warning with --strict),
2 when the arguments or the settings are not valid.
"""

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "db" / "migrations"
FILE_NAME = re.compile(r"^\d{4}-[a-z0-9]+(-[a-z0-9]+)*\.sql$")

CREATE_MIGRATIONS_TABLE_SQL = """
CREATE TABLE migrations (
    filename   text PRIMARY KEY,
    file_mtime timestamptz NOT NULL,
    file_size  bigint NOT NULL,
    sha256     char(64) NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""

# column -> (data type in information_schema, maximum length of a character type)
EXPECTED_COLUMNS: dict[str, tuple[str, int | None]] = {
    "filename": ("text", None),
    "file_mtime": ("timestamp with time zone", None),
    "file_size": ("bigint", None),
    "sha256": ("character", 64),
    "applied_at": ("timestamp with time zone", None),
}


@dataclass(frozen=True)
class FileInfo:
    """What the script knows about a migration file."""

    name: str
    path: Path
    mtime: datetime
    size: int
    sha256: str

    @classmethod
    def read(cls, path: Path) -> FileInfo:
        data = path.read_bytes()
        mtime = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
            microseconds=path.stat().st_mtime_ns // 1000
        )
        return cls(path.name, path, mtime, len(data), hashlib.sha256(data).hexdigest())


@dataclass
class Report:
    applied: int = 0
    unchanged: int = 0
    warnings: int = 0

    def warn(self, message: str) -> None:
        self.warnings += 1
        print(f"warning: {message}")


class MigrationError(Exception):
    """A problem that stops the run."""


def check_table(conn: psycopg.Connection) -> None:
    """Make the `migrations` table, or check that the existing one has the right columns."""
    rows = conn.execute(
        """
        SELECT column_name, data_type, character_maximum_length
        FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'migrations'
        """
    ).fetchall()
    if not rows:
        conn.execute(CREATE_MIGRATIONS_TABLE_SQL)
        print("created table migrations")
        return
    found = {name: (data_type, length) for name, data_type, length in rows}
    problems = []
    for name, expected in EXPECTED_COLUMNS.items():
        if name not in found:
            problems.append(f"column {name} is missing")
        elif found[name] != expected:
            problems.append(f"column {name} is {found[name]}, expected {expected}")
    problems += [f"column {name} is not expected" for name in found if name not in EXPECTED_COLUMNS]
    if problems:
        raise MigrationError(
            "the table migrations does not have the expected columns:\n  " + "\n  ".join(problems)
        )


def compare(recorded: tuple, current: FileInfo) -> list[str]:
    """Return the fields that differ between the recorded row and the file now."""
    mtime, size, sha256 = recorded
    differences = []
    if sha256 != current.sha256:
        differences.append(f"sha256 recorded {sha256[:8]}... now {current.sha256[:8]}...")
    if size != current.size:
        differences.append(f"size recorded {size} now {current.size}")
    if mtime != current.mtime:
        differences.append(f"mtime recorded {mtime.isoformat()} now {current.mtime.isoformat()}")
    return differences


def error_text(error: psycopg.Error) -> str:
    diag = error.diag
    lines = [diag.message_primary or str(error)]
    if diag.message_detail:
        lines.append(f"detail: {diag.message_detail}")
    if diag.statement_position:
        lines.append(f"position: {diag.statement_position}")
    return "\n  ".join(lines)


def migrate(conn: psycopg.Connection, directory: Path) -> Report:
    report = Report()
    check_table(conn)
    recorded = {
        name: (mtime, size, sha256)
        for name, mtime, size, sha256 in conn.execute(
            "SELECT filename, file_mtime, file_size, sha256 FROM migrations"
        )
    }
    files = [FileInfo.read(path) for path in sorted(directory.glob("*.sql"))]
    for info in files:
        if not FILE_NAME.match(info.name):
            report.warn(f"{info.name} does not match NNNN-description.sql")
    on_disk = {info.name for info in files}
    for name in sorted(recorded.keys() - on_disk):
        report.warn(f"{name} was applied, but the file is no longer in {directory}")

    last_applied = max(recorded, default=None)
    for info in files:
        if info.name in recorded:
            differences = compare(recorded[info.name], info)
            if differences:
                report.warn(
                    f"{info.name} was changed after it was applied: "
                    + "; ".join(differences)
                    + "; it will not be applied again"
                )
            else:
                print(f"unchanged {info.name}")
            report.unchanged += 1
            continue
        if last_applied is not None and info.name < last_applied:
            report.warn(f"{info.name} is new but sorts before the already applied {last_applied}")
        try:
            with conn.transaction():
                # The SQL comes from a file of the repository, not from a user.
                conn.execute(info.path.read_text())  # pyright: ignore[reportArgumentType, reportCallIssue]
                conn.execute(
                    "INSERT INTO migrations (filename, file_mtime, file_size, sha256)"
                    " VALUES (%s, %s, %s, %s)",
                    (info.name, info.mtime, info.size, info.sha256),
                )
        except psycopg.Error as error:
            raise MigrationError(f"{info.name} failed:\n  {error_text(error)}") from error
        print(f"applied {info.name}")
        report.applied += 1
    return report


def confirm_reset(name: str, host: str, port: str) -> bool:
    """Warn the operator and ask for "yes". Any other answer, or no input, gives False."""
    print(
        f"WARNING: --reset will DROP the database '{name}' on host {host}, port {port}.\n"
        "ALL data in this database will be lost."
    )
    try:
        answer = input("Type 'yes' to continue: ")
    except EOFError:
        return False
    return answer.strip() == "yes"


def reset_database(url: str, name: str) -> None:
    """Drop the database and create it again. It connects to the database `postgres`."""
    identifier = sql.Identifier(name)
    with psycopg.connect(make_conninfo(url, dbname="postgres"), autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(identifier))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
    print(f"dropped and created database {name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--strict", action="store_true", help="exit with 1 on a warning")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help="folder of the .sql files")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="drop the database and create it again (asks for confirmation)",
    )
    args = parser.parse_args(argv)

    url = os.environ.get("INDEXER_DATABASE_URL")
    if not url:
        print("error: INDEXER_DATABASE_URL is not set", file=sys.stderr)
        return 2
    if not args.dir.is_dir():
        print(f"error: {args.dir} is not a folder", file=sys.stderr)
        return 2
    info = conninfo_to_dict(url)
    name = str(info.get("dbname") or "")
    if args.reset and not name:
        print("error: --reset needs a database name in INDEXER_DATABASE_URL", file=sys.stderr)
        return 2

    if args.reset and not confirm_reset(
        name, str(info.get("host") or "(default)"), str(info.get("port") or "5432")
    ):
        print("aborted")
        return 1

    try:
        if args.reset:
            reset_database(url, name)
        with psycopg.connect(url, autocommit=True) as conn:
            report = migrate(conn, args.dir)
    except MigrationError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except psycopg.OperationalError as error:
        print(f"error: cannot connect to Postgres: {error}", file=sys.stderr)
        return 1
    except psycopg.Error as error:
        print(f"error: {error_text(error)}", file=sys.stderr)
        return 1

    print(f"applied {report.applied}, unchanged {report.unchanged}, warnings {report.warnings}")
    return 1 if args.strict and report.warnings else 0


if __name__ == "__main__":
    sys.exit(main())
