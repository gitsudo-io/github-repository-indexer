"""Search adapter that asks the semantic search of GitHub, to compare it with our own search.

It has only the method `search` (see `indexer.services.evaluate_search.Searches`). GitHub has a
semantic search for issues only (`GET /search/issues` with `search_type=semantic` or `hybrid`).
It needs a token, and it gives 10 requests a minute. So the adapter:

- waits at least `min_interval` seconds between two requests, and waits again when GitHub says
  that the limit is reached;
- keeps each answer in a cache file, so the same query never costs a second request;
- fails when GitHub did not do the search that we asked for. GitHub answers with plain keyword
  search (and status 200) when it cannot do a semantic one, for example when the query can match
  pull requests. The field `search_type` of the response tells which search it did.
"""

import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx2

from indexer.adapters.outbound.github_client_httpx_adapter import (
    API_URL,
    MAX_TRIES,
    MAX_WAIT_SECONDS,
    rate_limit_wait,
)
from indexer.domain.search import ItemKind, SearchFilters, SearchHit, SearchMode
from indexer.ports.github_client import GitHubError

MAX_QUERY_LENGTH = 256
"""GitHub refuses a query text of more than 256 characters (the qualifiers do not count)."""
MAX_LIMIT = 100
MIN_INTERVAL_SECONDS = 6.5
"""The limit is 10 requests a minute. One request every 6.5 seconds stays under it."""
SNIPPET_LENGTH = 200


class SearchBackendGithubAdapter:
    """Finds issues with the semantic (or hybrid) search of GitHub.

    `search_type` is `semantic` or `hybrid`. The `mode` and the `vector` of `search` are not
    used. The filters must have a `repository` and the kind `issue`. `requests_made` and
    `cache_hits` count the requests that went to GitHub, and the answers that came from the
    cache file.
    """

    def __init__(
        self,
        token: str | None,
        *,
        search_type: str = "semantic",
        cache_file: Path | None = None,
        refresh: bool = False,
        min_interval: float = MIN_INTERVAL_SECONDS,
        client: httpx2.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not token:
            raise ValueError(
                "The semantic search of GitHub needs a token: set INDEXER_GITHUB_TOKEN"
            )
        self._headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {token}",
        }
        self._search_type = search_type
        self._cache_file = cache_file
        self._cache: dict[str, list[dict[str, Any]]] = _read_cache(cache_file)
        self._refresh = refresh
        self._min_interval = min_interval
        self._client = client or httpx2.AsyncClient(base_url=API_URL, timeout=30.0)
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None
        self.requests_made = 0
        self.cache_hits = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def search(
        self,
        query: str,
        vector: Sequence[float] | None,
        *,
        mode: SearchMode,
        filters: SearchFilters,
        limit: int,
    ) -> list[SearchHit]:
        if filters.kind != ItemKind.ISSUE or not filters.repository:
            raise ValueError(
                "The semantic search of GitHub finds issues of one repository:"
                " use the kind `issue` and a repository"
            )
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be from 1 to {MAX_LIMIT}")
        if len(query) > MAX_QUERY_LENGTH:
            raise ValueError(
                f"GitHub accepts a query of {MAX_QUERY_LENGTH} characters at most: {query[:40]!r}"
            )
        qualifiers = f"is:issue repo:{filters.repository}"
        if filters.state:
            qualifiers += f" state:{filters.state}"
        for label in filters.labels:
            qualifiers += f' label:"{label}"'
        key = json.dumps([self._search_type, query, qualifiers, limit])
        if not self._refresh and key in self._cache:
            self.cache_hits += 1
            return [_hit(item) for item in self._cache[key]]
        items = await self._request(f"{query} {qualifiers}", limit)
        self._cache[key] = [_cache_item(item) for item in items]
        _write_cache(self._cache_file, self._cache)
        return [_hit(item) for item in self._cache[key]]

    async def _request(self, text: str, limit: int) -> list[Mapping[str, Any]]:
        params: dict[str, str | int] = {
            "q": text,
            "search_type": self._search_type,
            "per_page": limit,
        }
        for attempt in range(1, MAX_TRIES + 1):
            await self._wait_for_turn()
            try:
                response = await self._client.get(
                    "/search/issues", params=params, headers=self._headers
                )
            except httpx2.TransportError as error:
                raise GitHubError(f"cannot reach GitHub: {error}") from error
            finally:
                self._last_request = self._clock()
            self.requests_made += 1
            if response.status_code == 200:
                return self._items(response.json())
            wait = rate_limit_wait(response)
            if wait is None or wait > MAX_WAIT_SECONDS or attempt == MAX_TRIES:
                raise GitHubError(_describe(response, wait))
            await self._sleep(wait)
        raise AssertionError("unreachable")  # the loop always returns or raises

    def _items(self, data: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        done = data.get("search_type")
        if done != self._search_type:
            reasons = ", ".join(data.get("lexical_fallback_reason") or []) or "no reason given"
            raise GitHubError(
                f"GitHub did a {done!r} search, not a {self._search_type!r} one ({reasons})"
            )
        return list(data.get("items") or [])

    async def _wait_for_turn(self) -> None:
        if self._last_request is None:
            return
        remaining = self._min_interval - (self._clock() - self._last_request)
        if remaining > 0:
            await self._sleep(remaining)


def _cache_item(item: Mapping[str, Any]) -> dict[str, Any]:
    body = item.get("body") or ""
    return {
        "id": item["id"],
        "number": item["number"],
        "title": item["title"],
        "state": item["state"],
        "repository": "/".join(item["repository_url"].split("/")[-2:]),
        "snippet": body[:SNIPPET_LENGTH],
    }


def _hit(item: Mapping[str, Any]) -> SearchHit:
    # GitHub gives the same score (1.0) to every hit, so only the order has a meaning.
    return SearchHit(kind=ItemKind.ISSUE, score=0.0, **item)


def _describe(response: httpx2.Response, wait: float | None) -> str:
    if wait is not None:
        return f"GitHub rate limit reached: the limit resets in {wait:.0f} s"
    if response.status_code == 401:
        return "GitHub gave 401: the token is not valid"
    if response.status_code == 422:
        return f"GitHub did not accept the query (422): {response.text[:200]}"
    return f"GitHub gave status {response.status_code}"


def _read_cache(path: Path | None) -> dict[str, list[dict[str, Any]]]:
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}  # a cache can be lost: the next run asks GitHub again
    return data if isinstance(data, dict) else {}


def _write_cache(path: Path | None, cache: dict[str, list[dict[str, Any]]]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(cache), encoding="utf-8")
    os.replace(temporary, path)
