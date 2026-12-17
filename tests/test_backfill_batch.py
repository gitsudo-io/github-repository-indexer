"""Tests of the backfill in batches: the use case, the state file and the pages of the client."""

import asyncio
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fakes import FakeGitHubClient, InMemoryDeliveryStore
from payloads import rest_issue, rest_pull_request, rest_repository

from indexer.adapters.outbound.backfill_state_file_adapter import BackfillStateFileAdapter
from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.ports.github_client import GitHubError, ListName
from indexer.services.backfill_batch import BackfillBatch


def pulls(*numbers: int) -> list[dict[str, Any]]:
    """Pull requests in the order of the API: the most recently created first."""
    return [rest_pull_request(pr_id=n, number=n) for n in numbers]


def run(
    github: FakeGitHubClient,
    store: InMemoryDeliveryStore,
    folder: Path,
    *,
    limit: int,
    name: ListName = "pulls",
    restart: bool = False,
) -> tuple[int, bool]:
    batch = BackfillBatch(github, store, BackfillStateFileAdapter(folder))
    result, complete = asyncio.run(batch.run("o", "r", name, limit=limit, restart=restart))
    return result.saved, complete


def test_each_batch_continues_where_the_last_one_stopped(tmp_path: Path) -> None:
    github, store = FakeGitHubClient(pulls(5, 4, 3, 2, 1)), InMemoryDeliveryStore()

    assert run(github, store, tmp_path, limit=3) == (3, False)  # it stops inside a page
    assert run(github, store, tmp_path, limit=3) == (2, True)
    assert run(github, store, tmp_path, limit=3) == (0, True)
    assert len(store.deliveries) == 5


def test_new_items_move_the_pages_and_no_item_is_lost_or_read_two_times(tmp_path: Path) -> None:
    github, store = FakeGitHubClient(pulls(5, 4, 3, 2, 1)), InMemoryDeliveryStore()
    run(github, store, tmp_path, limit=3)
    github.pull_requests = pulls(8, 7, 6, 5, 4, 3, 2, 1)

    assert run(github, store, tmp_path, limit=10) == (2, True)


def test_restart_reads_from_the_newest_item_again(tmp_path: Path) -> None:
    github, store = FakeGitHubClient(pulls(3, 2, 1)), InMemoryDeliveryStore()
    run(github, store, tmp_path, limit=10)

    assert run(github, store, tmp_path, limit=1, restart=True) == (1, False)


def test_the_limit_counts_issues_and_not_the_pull_requests_of_the_list(tmp_path: Path) -> None:
    items = [rest_issue(issue_id=n, number=n) for n in (4, 2, 1)]
    items.insert(1, {**rest_issue(issue_id=3, number=3), "pull_request": {}})
    github = FakeGitHubClient(issues=items, repository=rest_repository())
    store = InMemoryDeliveryStore()

    assert run(github, store, tmp_path, limit=2, name="issues") == (2, False)
    assert run(github, store, tmp_path, limit=2, name="issues") == (1, True)


def client_with(handler: Any) -> GitHubClientHttpxAdapter:
    http = httpx2.AsyncClient(
        base_url="https://api.github.test", transport=httpx2.MockTransport(handler)
    )
    return GitHubClientHttpxAdapter(client=http)


def test_the_client_gives_one_page_and_the_url_of_the_next_one() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.params["sort"] == "created"
        link = '<https://api.github.test/repos/o/r/pulls?page=2>; rel="next"'
        return httpx2.Response(200, json=[{"number": 1}], headers={"link": link})

    items, url = asyncio.run(client_with(handler).get_list_page("o", "r", "pulls"))

    assert (items, url) == ([{"number": 1}], "https://api.github.test/repos/o/r/pulls?page=2")


def test_the_client_does_not_send_a_request_to_another_host() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        pytest.fail("no request")

    client = client_with(handler)

    with pytest.raises(GitHubError):
        asyncio.run(client.get_list_page("o", "r", "pulls", "https://example.com/x"))
