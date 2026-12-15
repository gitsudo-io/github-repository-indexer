"""`GitHubClient` adapter that calls the GitHub REST API with `httpx2`."""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime
from typing import Any

import httpx2

from indexer.ports.etag_store import CachedPage, EtagStore
from indexer.ports.github_client import GitHubError

logger = logging.getLogger("indexer.github")

API_URL = "https://api.github.com"
PAGE_SIZE = 100
MAX_WAIT_SECONDS = 120.0
"""The longest time that the client waits for a rate limit. A longer wait is an error."""
MAX_TRIES = 3


class GitHubClientHttpxAdapter:
    """Reads pull requests from GitHub.

    The token is optional. Without it, GitHub lets you read public repositories, but gives a
    small number of requests for each hour. When GitHub says that the limit is reached, the
    client waits until the limit resets (up to `MAX_WAIT_SECONDS`) and tries again. The
    caller can pass its own `client` (the tests do) and its own `sleep`.

    With an `etags` store, the client remembers the ETag of each page. The next time, it asks
    "has this page changed?" (`If-None-Match`). GitHub answers `304 Not Modified` with no body,
    and that does not count against the primary rate limit. The client then skips the page: the
    caller has seen its items before. The client keeps the ETag of a page only after the caller
    has taken all its items, so a failure in the middle of a page does not hide the page the
    next time. `pages_not_modified` counts the pages that were skipped.
    """

    def __init__(
        self,
        token: str | None = None,
        *,
        client: httpx2.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        etags: EtagStore | None = None,
    ) -> None:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = client or httpx2.AsyncClient(base_url=API_URL, timeout=30.0)
        self._headers = headers
        self._sleep = sleep
        self._etags = etags
        self.pages_not_modified = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_pull_requests(
        self, owner: str, repository: str, *, since: datetime | None = None
    ) -> AsyncGenerator[dict[str, Any]]:
        url: str | None = f"/repos/{owner}/{repository}/pulls"
        params: dict[str, str | int] | None = {
            "state": "all",
            "sort": "updated",
            "direction": "desc",
            "per_page": PAGE_SIZE,
        }
        while url is not None:
            key = str(self._client.build_request("GET", url, params=params).url)
            cached = await self._etags.get(key) if self._etags else None
            response = await self._get(url, params, cached.etag if cached else None)
            if response.status_code == 304 and cached is not None:
                self.pages_not_modified += 1
                url, params = cached.next_url, None
                continue
            items = response.json()
            if not isinstance(items, list):
                raise GitHubError(f"GitHub gave {type(items).__name__}, and not a list")
            for item in items:
                if since is not None and _updated_before(item, since):
                    return
                yield item
            next_url = response.links.get("next", {}).get("url")
            etag = response.headers.get("etag")
            if self._etags and etag:
                await self._etags.put(key, CachedPage(etag=etag, next_url=next_url))
            url = next_url
            params = None  # the next link has the query already

    async def _get(
        self, url: str, params: dict[str, str | int] | None, etag: str | None = None
    ) -> httpx2.Response:
        headers = {**self._headers, "If-None-Match": etag} if etag else self._headers
        for attempt in range(1, MAX_TRIES + 1):
            try:
                response = await self._client.get(url, params=params, headers=headers)
            except httpx2.TransportError as error:
                raise GitHubError(f"cannot reach GitHub: {error}") from error
            if response.status_code == 200 or (response.status_code == 304 and etag):
                return response
            wait = _rate_limit_wait(response)
            if wait is None or wait > MAX_WAIT_SECONDS or attempt == MAX_TRIES:
                raise GitHubError(_describe(response, wait))
            logger.warning("GitHub rate limit: waiting %.0f s", wait)
            await self._sleep(wait)
        raise AssertionError("unreachable")  # the loop always returns or raises


def _updated_before(item: object, since: datetime) -> bool:
    updated = item.get("updated_at") if isinstance(item, dict) else None
    if not isinstance(updated, str):
        return False
    try:
        return datetime.fromisoformat(updated) < since
    except ValueError:
        return False


def _rate_limit_wait(response: httpx2.Response) -> float | None:
    """Seconds to wait if the response means "limit reached", else None."""
    if response.status_code not in (403, 429):
        return None
    retry_after = response.headers.get("retry-after")
    if retry_after is not None:
        try:
            return max(float(retry_after), 0.0)
        except ValueError:
            return None
    if response.headers.get("x-ratelimit-remaining") == "0":
        try:
            return max(float(response.headers["x-ratelimit-reset"]) - time.time(), 0.0) + 1.0
        except KeyError, ValueError:
            return None
    return None


def _describe(response: httpx2.Response, wait: float | None) -> str:
    if wait is not None:
        return f"GitHub rate limit reached: the limit resets in {wait:.0f} s"
    if response.status_code == 404:
        return "GitHub gave 404: the repository does not exist, or the token cannot read it"
    return f"GitHub gave status {response.status_code}"
