"""`GitHubClient` adapter that calls the GitHub REST API with `httpx2`."""

import asyncio
import csv
import logging
import os
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2

from indexer.ports.github_client import GitHubError

logger = logging.getLogger("indexer.github")

API_URL = "https://api.github.com"
PAGE_SIZE = 100
MAX_WAIT_SECONDS = 120.0
"""The longest time that the client waits for a rate limit. A longer wait is an error."""
MAX_TRIES = 3


@dataclass(frozen=True)
class _CachedPage:
    """What we keep of one page of a list: its ETag, and the link to the next page.

    A `304 Not Modified` answer has no body, so the link to the next page comes from here.
    `next_url` is None for the last page.
    """

    etag: str
    next_url: str | None


class GitHubClientHttpxAdapter:
    """Reads pull requests and issues from GitHub.

    The token is optional. Without it, GitHub lets you read public repositories, but gives a
    small number of requests for each hour. When GitHub says that the limit is reached, the
    client waits until the limit resets (up to `MAX_WAIT_SECONDS`) and tries again. The
    caller can pass its own `client` (the tests do) and its own `sleep`.

    With an `etag_file` (a CSV file), the client remembers the ETag of each page. The next time,
    it asks "has this page changed?" (`If-None-Match`). GitHub answers `304 Not Modified` with
    no body,
    and that does not count against the primary rate limit. The client then skips the page: the
    caller has seen its items before. The client keeps the ETag of a page only after the caller
    has taken all its items, so a failure in the middle of a page does not hide the page the
    next time. `pages_not_modified` counts the pages that were skipped.

    The file has one row for each page: `url`, `etag`, `next_url` (empty for the last page). It
    is a cache: you can delete it, and the next run then reads every page again. The client reads
    it when it starts and writes it again after each page, through a temporary file, so a crash
    never leaves half a file. It is meant for one process at a time.
    """

    def __init__(
        self,
        token: str | None = None,
        *,
        client: httpx2.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        etag_file: Path | None = None,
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
        self._etag_file = etag_file
        self._pages = _read_etag_file(etag_file) if etag_file else {}
        self.pages_not_modified = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_pull_requests(
        self, owner: str, repository: str, *, since: datetime | None = None
    ) -> AsyncGenerator[dict[str, Any]]:
        async for item in self._list(f"/repos/{owner}/{repository}/pulls", since):
            yield item

    async def list_issues(
        self, owner: str, repository: str, *, since: datetime | None = None
    ) -> AsyncGenerator[dict[str, Any]]:
        # GitHub puts the pull requests in this list too. They have a `pull_request` key.
        async for item in self._list(f"/repos/{owner}/{repository}/issues", since):
            if "pull_request" not in item:
                yield item

    async def get_repository(self, owner: str, repository: str) -> dict[str, Any]:
        response = await self._get(f"/repos/{owner}/{repository}", None)
        data = response.json()
        if not isinstance(data, dict):
            raise GitHubError(f"GitHub gave {type(data).__name__}, and not an object")
        return data

    async def _list(self, path: str, since: datetime | None) -> AsyncGenerator[dict[str, Any]]:
        """Give the items of a list, page after page. The `since` rule and the ETags are here."""
        url: str | None = path
        params: dict[str, str | int] | None = {
            "state": "all",
            "sort": "updated",
            "direction": "desc",
            "per_page": PAGE_SIZE,
        }
        while url is not None:
            key = str(self._client.build_request("GET", url, params=params).url)
            cached = self._pages.get(key)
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
            if self._etag_file and etag:
                self._pages[key] = _CachedPage(etag=etag, next_url=next_url)
                _write_etag_file(self._etag_file, self._pages)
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


def _read_etag_file(path: Path) -> dict[str, _CachedPage]:
    pages: dict[str, _CachedPage] = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as file:
            for row in csv.DictReader(file):
                if row.get("url") and row.get("etag"):  # skip a row that is not valid
                    pages[row["url"]] = _CachedPage(
                        etag=row["etag"], next_url=row.get("next_url") or None
                    )
    return pages


def _write_etag_file(path: Path, pages: dict[str, _CachedPage]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(("url", "etag", "next_url"))
        for url, page in pages.items():
            writer.writerow((url, page.etag, page.next_url or ""))
    os.replace(temporary, path)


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
