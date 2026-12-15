"""Tests of scripts/migrate-db.py, each with a fresh database (needs the compose Postgres)."""

import os
from collections.abc import Generator
from pathlib import Path

import psycopg
import pytest
from postgres_support import fresh_database, load_migrate_script, needs_postgres
from psycopg.conninfo import conninfo_to_dict, make_conninfo

migrate_db = load_migrate_script()

pytestmark = needs_postgres


@pytest.fixture
def database_url(monkeypatch: pytest.MonkeyPatch) -> Generator[str]:
    with fresh_database() as url:
        monkeypatch.setenv("INDEXER_DATABASE_URL", url)
        yield url


@pytest.fixture
def migrations(tmp_path: Path) -> Path:
    directory = tmp_path / "migrations"
    directory.mkdir()
    (directory / "0001-create-a.sql").write_text("CREATE TABLE a (id int);\n")
    (directory / "0002-create-b.sql").write_text("CREATE TABLE b (id int);\n")
    return directory


def run(directory: Path, *args: str) -> int:
    return migrate_db.main(["--dir", str(directory), *args])


def applied_names(url: str) -> list[str]:
    with psycopg.connect(url) as conn:
        rows = conn.execute("SELECT filename FROM migrations ORDER BY filename").fetchall()
    return [name for (name,) in rows]


def table_exists(url: str, name: str) -> bool:
    with psycopg.connect(url) as conn:
        row = conn.execute("SELECT to_regclass(%s)", (name,)).fetchone()
    return row is not None and row[0] is not None


def test_first_run_creates_the_table_and_applies_all_files_in_order(
    database_url: str, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(migrations) == 0

    out = capsys.readouterr().out
    assert out.index("applied 0001-create-a.sql") < out.index("applied 0002-create-b.sql")
    assert "applied 2, unchanged 0, warnings 0" in out
    assert applied_names(database_url) == ["0001-create-a.sql", "0002-create-b.sql"]
    assert table_exists(database_url, "a")
    assert table_exists(database_url, "b")


def test_second_run_applies_nothing_and_prints_each_file_as_unchanged(
    database_url: str, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(migrations)
    capsys.readouterr()

    assert run(migrations) == 0

    out = capsys.readouterr().out
    assert "unchanged 0001-create-a.sql" in out
    assert "unchanged 0002-create-b.sql" in out
    assert "applied 0, unchanged 2, warnings 0" in out


def test_an_edited_file_gives_a_warning_that_names_the_file_and_the_difference(
    database_url: str, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(migrations)
    capsys.readouterr()
    (migrations / "0001-create-a.sql").write_text("CREATE TABLE a (id int, name text);\n")

    assert run(migrations) == 0

    out = capsys.readouterr().out
    assert "warning: 0001-create-a.sql was changed after it was applied" in out
    assert "sha256 recorded" in out
    assert "size recorded" in out
    assert "will not be applied again" in out
    assert "warnings 1" in out


def test_a_changed_mtime_alone_gives_a_warning(
    database_url: str, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(migrations)
    capsys.readouterr()
    path = migrations / "0001-create-a.sql"
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))

    run(migrations)

    out = capsys.readouterr().out
    assert "0001-create-a.sql was changed after it was applied: mtime recorded" in out
    assert "sha256 recorded" not in out


def test_a_new_file_that_sorts_before_the_last_applied_file_gives_a_warning(
    database_url: str, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(migrations)
    capsys.readouterr()
    (migrations / "0001-abc.sql").write_text("CREATE TABLE c (id int);\n")

    assert run(migrations) == 0

    out = capsys.readouterr().out
    assert "0001-abc.sql is new but sorts before the already applied 0002-create-b.sql" in out
    assert "applied 0001-abc.sql" in out
    assert table_exists(database_url, "c")


def test_a_failing_file_is_reported_not_recorded_and_stops_the_run(
    database_url: str, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (migrations / "0002-create-b.sql").write_text(
        "CREATE TABLE b (id int);\nSELECT * FROM does_not_exist;\n"
    )
    (migrations / "0003-create-c.sql").write_text("CREATE TABLE c (id int);\n")

    assert run(migrations) == 1

    captured = capsys.readouterr()
    assert "0002-create-b.sql failed" in captured.err
    assert 'relation "does_not_exist" does not exist' in captured.err
    assert "position:" in captured.err
    assert applied_names(database_url) == ["0001-create-a.sql"]
    assert not table_exists(database_url, "b")  # the transaction was rolled back
    assert not table_exists(database_url, "c")  # later files did not run


def test_a_migrations_table_with_the_wrong_columns_stops_the_run(
    database_url: str, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("CREATE TABLE migrations (filename text, sha256 text)")

    assert run(migrations) == 1

    err = capsys.readouterr().err
    assert "does not have the expected columns" in err
    assert "column file_mtime is missing" in err
    assert "column sha256 is ('text', None), expected ('character', 64)" in err
    assert not table_exists(database_url, "a")


def test_a_file_that_was_removed_gives_a_warning(
    database_url: str, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(migrations)
    capsys.readouterr()
    (migrations / "0002-create-b.sql").unlink()

    assert run(migrations) == 0

    assert "0002-create-b.sql was applied, but the file is no longer in" in capsys.readouterr().out


def test_strict_turns_a_warning_into_a_failure(database_url: str, migrations: Path) -> None:
    run(migrations)
    (migrations / "0001-create-a.sql").write_text("CREATE TABLE a (id int, x int);\n")

    assert run(migrations) == 0
    assert run(migrations, "--strict") == 1


def test_an_empty_folder_applies_nothing(
    database_url: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(tmp_path) == 0

    assert "applied 0, unchanged 0, warnings 0" in capsys.readouterr().out


def test_a_missing_database_url_is_an_error(
    monkeypatch: pytest.MonkeyPatch, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("INDEXER_DATABASE_URL", raising=False)

    assert run(migrations) == 2

    assert "INDEXER_DATABASE_URL is not set" in capsys.readouterr().err


def answer(monkeypatch: pytest.MonkeyPatch, text: str | None) -> list[str]:
    """Replace input(). `None` means end of input. Return the prompts that were shown."""
    prompts: list[str] = []

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        if text is None:
            raise EOFError
        return text

    monkeypatch.setattr("builtins.input", fake_input)
    return prompts


def put_row(url: str) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("CREATE TABLE keep (id int)")
        conn.execute("INSERT INTO keep VALUES (1)")


def test_reset_with_yes_drops_and_creates_the_database_and_runs_the_migrations(
    database_url: str,
    migrations: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(migrations)
    put_row(database_url)
    capsys.readouterr()
    answer(monkeypatch, " yes \n")

    assert run(migrations, "--reset") == 0

    out = capsys.readouterr().out
    name = conninfo_to_dict(database_url)["dbname"]
    assert f"dropped and created database {name}" in out
    assert "created table migrations" in out
    assert "applied 2, unchanged 0, warnings 0" in out
    assert not table_exists(database_url, "keep")
    assert applied_names(database_url) == ["0001-create-a.sql", "0002-create-b.sql"]


def test_reset_works_with_strict(
    database_url: str, migrations: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer(monkeypatch, "yes")

    assert run(migrations, "--reset", "--strict") == 0

    assert table_exists(database_url, "a")


@pytest.mark.parametrize("text", ["no", "y", "YES", "", None])
def test_reset_aborts_on_any_answer_but_yes(
    text: str | None,
    database_url: str,
    migrations: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(migrations)
    put_row(database_url)
    capsys.readouterr()
    answer(monkeypatch, text)

    assert run(migrations, "--reset") == 1

    assert "aborted" in capsys.readouterr().out
    assert table_exists(database_url, "keep")
    assert applied_names(database_url) == ["0001-create-a.sql", "0002-create-b.sql"]


def test_reset_warning_names_the_database_the_host_and_the_port(
    database_url: str,
    migrations: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer(monkeypatch, "no")

    run(migrations, "--reset")

    out = capsys.readouterr().out
    info = conninfo_to_dict(database_url)
    assert f"'{info['dbname']}'" in out
    assert f"host {info['host']}, port {info['port']}" in out
    assert "ALL data" in out


def test_without_reset_nothing_asks_a_question(
    database_url: str, migrations: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(prompt: str = "") -> str:
        raise AssertionError("input() must not be called")

    monkeypatch.setattr("builtins.input", fail)

    assert run(migrations) == 0


def test_reset_asks_before_it_changes_anything(
    database_url: str, migrations: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []

    def check(prompt: str = "") -> str:
        seen.append(table_exists(database_url, "migrations"))
        return "no"

    run(migrations)
    monkeypatch.setattr("builtins.input", check)

    assert run(migrations, "--reset") == 1

    assert seen == [True]  # the database was still intact when the question came


def test_reset_needs_a_database_name_in_the_url(
    monkeypatch: pytest.MonkeyPatch, migrations: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with fresh_database() as url:
        monkeypatch.setenv("INDEXER_DATABASE_URL", make_conninfo(url, dbname=""))
        asked = answer(monkeypatch, "yes")

        assert run(migrations, "--reset") == 2

    assert "database name" in capsys.readouterr().err
    assert asked == []
