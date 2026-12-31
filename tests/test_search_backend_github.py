"""Tests of the adapter for the semantic search of GitHub, with a fake GitHub (no network)."""

import asyncio
import functools
import json
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx2
import pytest
from postgres_support import load_script

from indexer.adapters.outbound.github_client_httpx_adapter import API_URL
from indexer.adapters.outbound.search_backend_github_adapter import (
    SearchBackendGithubAdapter,
)
from indexer.domain.search import ItemKind, SearchFilters, SearchMode
from indexer.ports.github_client import GitHubError


def sync[**P, R](test: Callable[P, Coroutine[Any, Any, R]]) -> Callable[P, R]:
    """Run an async test (the project has no plugin for them)."""

    @functools.wraps(test)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        return asyncio.run(test(*args, **kwargs))

    return run


FILTERS = SearchFilters(kind=ItemKind.ISSUE, repository="o/r")


def item(number: int, title: str = "A title") -> dict[str, Any]:
    return {
        "id": 1000 + number,
        "number": number,
        "title": title,
        "state": "open",
        "body": "The body " * 50,
        "score": 1.0,
        "repository_url": "https://api.github.com/repos/o/r",
    }


def answer(items: list[dict[str, Any]], search_type: str = "semantic") -> dict[str, Any]:
    return {"total_count": len(items), "search_type": search_type, "items": items}


class FakeGitHub:
    """Gives the answers in turn, and remembers the requests and the time of each one."""

    def __init__(self, *responses: httpx2.Response) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []
        self.now = 0.0
        self.times: list[float] = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        self.times.append(self.now)
        return self.responses.pop(0)

    async def sleep(self, seconds: float) -> None:
        self.now += seconds

    def clock(self) -> float:
        return self.now


def make(
    github: FakeGitHub, tmp_path: Path | None = None, **options: Any
) -> SearchBackendGithubAdapter:
    return SearchBackendGithubAdapter(
        "a-token",
        client=httpx2.AsyncClient(base_url=API_URL, transport=httpx2.MockTransport(github.handler)),
        sleep=github.sleep,
        clock=github.clock,
        cache_file=tmp_path / "cache.json" if tmp_path else None,
        **options,
    )


async def search(adapter: SearchBackendGithubAdapter, query: str = "a query", limit: int = 5):
    return await adapter.search(query, None, mode=SearchMode.HYBRID, filters=FILTERS, limit=limit)


@sync
async def test_the_hits_have_the_repository_the_number_and_the_order_of_github() -> None:
    github = FakeGitHub(httpx2.Response(200, json=answer([item(7, "First"), item(3, "Second")])))

    hits = await search(make(github))

    assert [(h.repository, h.number, h.title, h.kind) for h in hits] == [
        ("o/r", 7, "First", ItemKind.ISSUE),
        ("o/r", 3, "Second", ItemKind.ISSUE),
    ]
    assert len(hits[0].snippet) == 200


@sync
async def test_the_request_asks_for_issues_of_the_repository_with_the_search_type() -> None:
    github = FakeGitHub(httpx2.Response(200, json=answer([])))

    await search(make(github), "find a thing", limit=7)

    request = github.requests[0]
    assert request.url.path == "/search/issues"
    assert request.url.params["q"] == "find a thing is:issue repo:o/r"
    assert request.url.params["search_type"] == "semantic"
    assert request.url.params["per_page"] == "7"
    assert request.headers["authorization"] == "Bearer a-token"


@sync
async def test_a_keyword_search_instead_of_a_semantic_one_is_an_error() -> None:
    body = answer([item(1)], "lexical") | {"lexical_fallback_reason": ["non_issue_target"]}
    github = FakeGitHub(httpx2.Response(200, json=body))

    with pytest.raises(GitHubError, match="not a 'semantic' one"):
        await search(make(github))


@sync
async def test_a_query_of_more_than_256_characters_is_refused_before_a_request() -> None:
    github = FakeGitHub()

    with pytest.raises(ValueError, match="256"):
        await search(make(github), "x" * 257)
    assert github.requests == []


@pytest.mark.parametrize(
    "filters",
    [
        SearchFilters(kind=ItemKind.PULL_REQUEST, repository="o/r"),
        SearchFilters(kind=None, repository="o/r"),
        SearchFilters(kind=ItemKind.ISSUE),
    ],
)
@sync
async def test_only_the_issues_of_one_repository_can_be_searched(filters: SearchFilters) -> None:
    with pytest.raises(ValueError, match="issues of one repository"):
        await make(FakeGitHub()).search("q", None, mode=SearchMode.HYBRID, filters=filters, limit=5)


def test_a_token_is_required() -> None:
    with pytest.raises(ValueError, match="INDEXER_GITHUB_TOKEN"):
        SearchBackendGithubAdapter(None)


@sync
async def test_the_second_search_of_a_query_comes_from_the_cache_file(tmp_path: Path) -> None:
    github = FakeGitHub(httpx2.Response(200, json=answer([item(4)])))
    first = make(github, tmp_path)
    await search(first)

    again = make(FakeGitHub(), tmp_path)  # a new run: it has no response to give
    hits = await search(again)

    assert [h.number for h in hits] == [4]
    assert (first.requests_made, again.requests_made, again.cache_hits) == (1, 0, 1)
    assert len(json.loads((tmp_path / "cache.json").read_text())) == 1


@sync
async def test_refresh_asks_github_again(tmp_path: Path) -> None:
    await search(make(FakeGitHub(httpx2.Response(200, json=answer([item(4)]))), tmp_path))
    github = FakeGitHub(httpx2.Response(200, json=answer([item(5)])))

    hits = await search(make(github, tmp_path, refresh=True))

    assert [h.number for h in hits] == [5]


@sync
async def test_two_requests_are_at_least_6_5_seconds_apart() -> None:
    github = FakeGitHub(
        httpx2.Response(200, json=answer([])), httpx2.Response(200, json=answer([]))
    )
    adapter = make(github)

    await search(adapter, "one")
    await search(adapter, "two")

    assert github.times[1] - github.times[0] >= 6.5


@sync
async def test_when_the_limit_is_reached_it_waits_and_tries_again() -> None:
    limited = httpx2.Response(403, headers={"retry-after": "30"})
    github = FakeGitHub(limited, httpx2.Response(200, json=answer([item(2)])))

    hits = await search(make(github))

    assert [h.number for h in hits] == [2]
    assert github.times[1] - github.times[0] >= 30


@sync
async def test_a_limit_that_stays_is_an_error() -> None:
    github = FakeGitHub(*[httpx2.Response(403, headers={"retry-after": "1"})] * 3)

    with pytest.raises(GitHubError, match="rate limit"):
        await search(make(github))


@sync
async def test_a_bad_token_is_an_error() -> None:
    github = FakeGitHub(httpx2.Response(401, json={"message": "Bad credentials"}))

    with pytest.raises(GitHubError, match="token is not valid"):
        await search(make(github))


# ---- the script ----


def test_the_github_variants_are_not_in_the_default_variants() -> None:
    script = load_script("evaluate-search.py")

    assert set(script.GITHUB_SEARCH_TYPES) == {"github-semantic", "github-hybrid"}
    assert not set(script.GITHUB_SEARCH_TYPES) & set(script.VARIANTS)


def test_a_github_variant_needs_the_kind_issue(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = load_script("evaluate-search.py")
    queries = tmp_path / "q.yaml"
    queries.write_text("repository: o/r\nqueries:\n  - query: a\n    relevant: [1]\n")
    monkeypatch.setenv("INDEXER_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")

    code = script.main([str(queries), "--variant", "github-semantic"])

    assert code == 2
    assert "--kind issue" in capsys.readouterr().err
