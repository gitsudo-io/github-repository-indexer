"""Tests of the backfill of issues: the synthetic delivery, the GitHub client and the use case."""

import argparse
import asyncio
import json
from collections.abc import Callable, Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fakes import FakeGitHubClient, HashEmbedder, InMemoryDeliveryStore
from payloads import rest_issue, rest_pull_request, rest_repository
from postgres_support import apply_migrations, fresh_database, load_script, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryReaderPostgresAdapter,
    DeliveryStorePostgresAdapter,
)
from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.adapters.outbound.issue_projection_postgres_adapter import (
    IssueProjectionPostgresAdapter,
)
from indexer.adapters.outbound.issue_search_index_postgres_adapter import (
    IssueSearchIndexPostgresAdapter,
)
from indexer.domain.backfill import backfill_delivery, backfill_issue_delivery
from indexer.domain.issue_snapshot import InvalidIssueEventError, parse_issue_event
from indexer.domain.job import ISSUE_JOB, Job, job_for
from indexer.ports.github_client import GitHubError
from indexer.services.backfill_issues import BackfillIssues
from indexer.services.process_issue_events import ProcessIssueEvents

# ---- the synthetic delivery ----


def test_a_rest_item_becomes_a_delivery_that_the_parser_reads() -> None:
    item = rest_issue(issue_id=7, number=3, title="The parser fails on tabs", labels=["bug"])

    delivery = backfill_issue_delivery(item, rest_repository())

    assert delivery.event == "issues"
    assert delivery.action == "backfill"
    assert job_for(delivery) == (ISSUE_JOB, 7)
    snapshot = parse_issue_event(json.loads(delivery.body))
    assert (snapshot.issue_id, snapshot.number, snapshot.title) == (
        7,
        3,
        "The parser fails on tabs",
    )
    assert [label.name for label in snapshot.labels] == ["bug"]


def test_the_delivery_id_changes_with_the_version_of_the_issue() -> None:
    old = backfill_issue_delivery(rest_issue(updated_at="2026-12-14T10:00:00Z"), rest_repository())
    same = backfill_issue_delivery(rest_issue(updated_at="2026-12-14T10:00:00Z"), rest_repository())
    new = backfill_issue_delivery(rest_issue(updated_at="2026-12-14T11:00:00Z"), rest_repository())

    assert old.delivery_id == same.delivery_id
    assert old.delivery_id != new.delivery_id


def test_an_issue_and_a_pull_request_of_the_same_number_have_different_delivery_ids() -> None:
    issue = backfill_issue_delivery(rest_issue(number=5), rest_repository())
    pull_request = backfill_delivery(rest_pull_request(number=5))

    assert issue.delivery_id != pull_request.delivery_id


def test_an_item_that_is_not_valid_is_refused() -> None:
    broken = rest_issue()
    del broken["updated_at"]
    with pytest.raises(InvalidIssueEventError):
        backfill_issue_delivery(broken, rest_repository())
    with pytest.raises(InvalidIssueEventError):
        backfill_issue_delivery("not an object", rest_repository())
    with pytest.raises(InvalidIssueEventError):
        backfill_issue_delivery(rest_issue(), None)


# ---- the GitHub client ----


def client_with(
    handler: Callable[[httpx2.Request], httpx2.Response], *, etag_file: Path | None = None
) -> GitHubClientHttpxAdapter:
    http = httpx2.AsyncClient(
        base_url="https://api.github.test", transport=httpx2.MockTransport(handler)
    )
    return GitHubClientHttpxAdapter(client=http, etag_file=etag_file)


def collect(client: GitHubClientHttpxAdapter, since: datetime | None = None) -> list[int]:
    async def run() -> list[int]:
        return [i["id"] async for i in client.list_issues("o", "r", since=since)]

    return asyncio.run(run())


def test_the_client_reads_the_issues_and_leaves_out_the_pull_requests() -> None:
    requests: list[httpx2.Request] = []
    pull_request = {**rest_issue(issue_id=2), "pull_request": {"url": "https://example.test"}}

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if request.url.params.get("page") == "2":
            return httpx2.Response(200, json=[rest_issue(issue_id=4)])
        link = '<https://api.github.test/repos/o/r/issues?page=2>; rel="next"'
        items = [rest_issue(issue_id=1), pull_request, rest_issue(issue_id=3)]
        return httpx2.Response(200, json=items, headers={"Link": link})

    assert collect(client_with(handler)) == [1, 3, 4]
    assert requests[0].url.path == "/repos/o/r/issues"
    assert requests[0].url.params["state"] == "all"
    assert requests[0].url.params["sort"] == "updated"
    assert requests[0].url.params["direction"] == "desc"


def test_the_client_stops_at_the_first_issue_older_than_since() -> None:
    items = [
        rest_issue(issue_id=1, updated_at="2026-12-14T12:00:00Z"),
        {**rest_issue(issue_id=2, updated_at="2026-12-12T12:00:00Z"), "pull_request": {}},
        rest_issue(issue_id=3, updated_at="2026-12-10T12:00:00Z"),
        rest_issue(issue_id=4, updated_at="2026-12-01T12:00:00Z"),
    ]
    client = client_with(lambda request: httpx2.Response(200, json=items))

    assert collect(client, since=datetime(2026, 12, 5, tzinfo=UTC)) == [1, 3]


def test_the_client_gives_the_repository_object() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, json=rest_repository(repo_id=77))

    repository = asyncio.run(client_with(handler).get_repository("o", "r"))

    assert repository["id"] == 77
    assert requests[0].url.path == "/repos/o/r"


def test_the_client_refuses_a_repository_that_is_not_an_object() -> None:
    client = client_with(lambda request: httpx2.Response(200, json=[]))

    with pytest.raises(GitHubError, match="not an object"):
        asyncio.run(client.get_repository("o", "r"))


def test_the_client_says_why_the_repository_was_not_read() -> None:
    client = client_with(lambda request: httpx2.Response(404, json={"message": "Not Found"}))

    with pytest.raises(GitHubError):
        asyncio.run(client.get_repository("o", "r"))


def test_the_etags_of_the_issues_and_of_the_pull_requests_are_kept_apart(tmp_path: Path) -> None:
    etag_file = tmp_path / "etags.csv"
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        kind = request.url.path.rsplit("/", 1)[-1]
        if request.headers.get("if-none-match") == f'"{kind}"':
            return httpx2.Response(304)
        item = rest_issue() if kind == "issues" else rest_pull_request()
        return httpx2.Response(200, json=[item], headers={"ETag": f'"{kind}"'})

    async def read_both(client: GitHubClientHttpxAdapter) -> None:
        _ = [i async for i in client.list_pull_requests("o", "r")]
        _ = [i async for i in client.list_issues("o", "r")]

    asyncio.run(read_both(client_with(handler, etag_file=etag_file)))
    seen.clear()
    second = client_with(handler, etag_file=etag_file)
    asyncio.run(read_both(second))

    assert [r.headers["if-none-match"] for r in seen] == ['"pulls"', '"issues"']
    assert second.pages_not_modified == 2


# ---- the use case ----


def test_each_issue_gets_an_event_and_a_job() -> None:
    github = FakeGitHubClient(
        issues=[rest_issue(issue_id=1, number=1), rest_issue(issue_id=2, number=2)],
        repository=rest_repository(),
    )
    store = InMemoryDeliveryStore()

    result = asyncio.run(BackfillIssues(github, store).run("o", "r"))

    assert (result.saved, result.skipped) == (2, 0)
    assert store.jobs == [(ISSUE_JOB, 1), (ISSUE_JOB, 2)]
    assert {d.action for d in store.deliveries} == {"backfill"}
    assert {d.event for d in store.deliveries} == {"issues"}
    assert github.issue_calls == [("o", "r", None)]
    assert github.calls == []  # it does not read the pull requests


def test_the_since_date_is_given_to_the_client() -> None:
    github = FakeGitHubClient(issues=[], repository=rest_repository())
    since = datetime(2026, 1, 1, tzinfo=UTC)

    asyncio.run(BackfillIssues(github, InMemoryDeliveryStore()).run("o", "r", since=since))

    assert github.issue_calls == [("o", "r", since)]


def test_an_item_that_cannot_be_read_is_skipped_and_the_others_are_saved() -> None:
    broken = rest_issue(issue_id=1)
    del broken["title"]
    github = FakeGitHubClient(issues=[broken, rest_issue(issue_id=2)], repository=rest_repository())
    store = InMemoryDeliveryStore()

    result = asyncio.run(BackfillIssues(github, store).run("o", "r"))

    assert (result.saved, result.skipped) == (1, 1)
    assert store.jobs == [(ISSUE_JOB, 2)]


def test_an_issue_with_no_body_and_no_author_is_saved() -> None:
    item = rest_issue(issue_id=1)
    item["body"] = None
    item["user"] = None
    github = FakeGitHubClient(issues=[item], repository=rest_repository())
    store = InMemoryDeliveryStore()

    result = asyncio.run(BackfillIssues(github, store).run("o", "r"))

    assert (result.saved, result.skipped) == (1, 0)


# ---- in Postgres: a backfilled issue is projected and indexed by the job ----


@pytest.fixture
def url() -> Generator[str]:
    with fresh_database() as database_url:
        apply_migrations(database_url)
        yield database_url


@needs_postgres
def test_in_postgres_a_backfilled_issue_is_projected_and_indexed(url: str) -> None:
    items = [rest_issue(issue_id=8, number=4, title="The parser fails on tabs", labels=["bug"])]

    async def run() -> tuple[Any, ...]:
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
        async with pool:
            await pool.open()
            store = DeliveryStorePostgresAdapter(pool)
            use_case = BackfillIssues(
                FakeGitHubClient(issues=items, repository=rest_repository()), store
            )
            await use_case.run("o", "r")
            await use_case.run("o", "r")  # a rerun
            async with pool.connection() as connection:
                cursor = await connection.execute(
                    "SELECT delivery_id, event, action FROM webhook_events"
                )
                events = await cursor.fetchall()
                cursor = await connection.execute(
                    "SELECT id, kind, key, delivery_id FROM jobs ORDER BY id"
                )
                jobs = await cursor.fetchall()
            handler = ProcessIssueEvents(
                DeliveryReaderPostgresAdapter(pool),
                IssueProjectionPostgresAdapter(pool),
                IssueSearchIndexPostgresAdapter(pool),
                HashEmbedder(1024),
            )
            result = await handler.process([Job(j[0], j[1], j[2], j[3], None, 1) for j in jobs])
            async with pool.connection() as connection:
                cursor = await connection.execute("SELECT title, number FROM issues")
                issues = await cursor.fetchall()
                cursor = await connection.execute("SELECT count(*) FROM issue_search")
                indexed = await cursor.fetchone()
                cursor = await connection.execute("SELECT count(*) FROM issue_labels")
                labels = await cursor.fetchone()
            return events, jobs, result, issues, indexed, labels

    events, jobs, result, issues, indexed, labels = asyncio.run(run())

    assert [(e, a) for _, e, a in events] == [("issues", "backfill")]  # one event, not two
    assert [(kind, key) for _, kind, key, _ in jobs] == [(ISSUE_JOB, 8), (ISSUE_JOB, 8)]
    assert result.failed == ()
    assert issues == [("The parser fails on tabs", 4)]
    assert indexed == (1,)
    assert labels == (1,)


# ---- the script ----

backfill_script = load_script("backfill.py")


def run_script(
    monkeypatch: pytest.MonkeyPatch, *args: str
) -> tuple[int, list[dict[str, Any]], str]:
    calls: list[dict[str, Any]] = []

    async def fake_backfill(*arguments: Any, **options: Any) -> list[Any]:
        calls.append({"arguments": arguments, **options})
        result = backfill_script.BackfillResult(saved=2, skipped=1)
        return [backfill_script.KindResult(kind, result, 3) for kind in options["kinds"]]

    monkeypatch.setenv("INDEXER_DATABASE_URL", "postgresql://example.test/db")
    monkeypatch.setattr(backfill_script, "backfill", fake_backfill)
    return backfill_script.main(list(args)), calls, ""


def test_the_script_reads_all_kinds_by_default(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, calls, _ = run_script(monkeypatch, "yaml-schema/yaml-schema")

    assert code == 0
    assert calls[0]["kinds"] == ("pull-requests", "issues", "links")
    assert calls[0]["arguments"][2:4] == ("yaml-schema", "yaml-schema")
    assert capsys.readouterr().out.splitlines() == [
        "queued 2 pull requests (1 skipped, 3 pages not modified)",
        "queued 2 issues (1 skipped, 3 pages not modified)",
        "queued 2 links (1 skipped, 3 pages not modified)",
    ]


@pytest.mark.parametrize(
    ("kind", "expected"), [("issues", ("issues",)), ("pull-requests", ("pull-requests",))]
)
def test_the_script_reads_one_kind_when_it_is_asked_to(
    monkeypatch: pytest.MonkeyPatch, kind: str, expected: tuple[str, ...]
) -> None:
    code, calls, _ = run_script(monkeypatch, "o/r", "--kind", kind)

    assert code == 0
    assert calls[0]["kinds"] == expected


def test_the_script_refuses_another_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as error:
        run_script(monkeypatch, "o/r", "--kind", "comments")

    assert error.value.code == 2


def test_the_script_passes_since_and_no_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    _, calls, _ = run_script(monkeypatch, "o/r", "--since", "2026-01-01", "--no-cache")

    assert calls[0]["arguments"][4] == datetime(2026, 1, 1, tzinfo=UTC)
    assert calls[0]["use_cache"] is False


def test_the_script_needs_a_repository_in_the_right_form() -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        backfill_script.repository_name("yaml-schema")
