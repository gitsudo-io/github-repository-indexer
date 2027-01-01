"""`GitHubClient` adapter that calls the GitHub REST API with `httpx2`."""

import asyncio
import csv
import logging
import os
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import httpx2

from indexer.ports.github_client import GitHubError, ListName

logger = logging.getLogger("indexer.github")

API_URL = "https://api.github.com"
PAGE_SIZE = 100
MAX_WAIT_SECONDS = 120.0
"""The longest time that the client waits for a rate limit. A longer wait is an error."""
MAX_TRIES = 3
RELATES_TO_API_VERSION = "2026-03-10"
"""The API version that has the "relates to" links. The other requests use an older one."""

CLOSING_LINKS_QUERY = """
query($owner: String!, $name: String!, $after: String, $manual: Boolean!) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        closingIssuesReferences(first: 50, userLinkedOnly: $manual) {
          nodes { number repository { nameWithOwner } }
        }
      }
    }
  }
}
"""


RELATES_TO_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    issues(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        relatesTo(first: 50) {
          pageInfo { hasNextPage }
          nodes { number repository { nameWithOwner } }
        }
      }
    }
  }
}
"""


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
    client waits until the limit resets (up to `max_wait` seconds) and tries again. The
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
        max_wait: float = MAX_WAIT_SECONDS,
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
        self._max_wait = max_wait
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

    async def get_list_page(
        self,
        owner: str,
        repository: str,
        name: ListName,
        url: str | None = None,
        *,
        since: datetime | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        if url is None:
            sort = "created" if since is None else "updated"
            params = {"state": "all", "sort": sort, "direction": "desc", "per_page": PAGE_SIZE}
            response = await self._get(f"/repos/{owner}/{repository}/{name}", params)
        else:
            # The URL can come from a file. Never send the token to another host.
            if not url.startswith(f"{str(self._client.base_url).rstrip('/')}/"):
                raise GitHubError(f"not a URL of the GitHub API: {url}")
            response = await self._get(url, None)
        items = response.json()
        if not isinstance(items, list):
            raise GitHubError(f"GitHub gave {type(items).__name__}, and not a list")
        next_url = response.links.get("next", {}).get("url")
        if since is not None:
            for position, item in enumerate(items):
                if _updated_before(item, since):
                    return items[:position], None
        return items, next_url

    async def get_repository(self, owner: str, repository: str) -> dict[str, Any]:
        response = await self._get(f"/repos/{owner}/{repository}", None)
        data = response.json()
        if not isinstance(data, dict):
            raise GitHubError(f"GitHub gave {type(data).__name__}, and not an object")
        return data

    async def list_closing_links(
        self, owner: str, repository: str, *, manual_only: bool = False
    ) -> AsyncGenerator[tuple[int, list[tuple[str, int]]]]:
        variables = {"owner": owner, "name": repository, "manual": manual_only}
        async for node in self._nodes(CLOSING_LINKS_QUERY, variables, "pullRequests"):
            yield node["number"], _targets(node["closingIssuesReferences"])

    async def list_issue_relations(
        self, owner: str, repository: str
    ) -> AsyncGenerator[tuple[int, list[tuple[str, int]]]]:
        variables = {"owner": owner, "name": repository}
        async for node in self._nodes(RELATES_TO_QUERY, variables, "issues"):
            related = node["relatesTo"]
            if related["pageInfo"]["hasNextPage"]:  # rare: read all of them one by one
                yield (
                    node["number"],
                    await self.list_related_issues(owner, repository, node["number"]),
                )
            else:
                yield node["number"], _targets(related)

    async def _nodes(
        self, query: str, variables: Mapping[str, Any], connection: str
    ) -> AsyncGenerator[dict[str, Any]]:
        """Give the nodes of a list of the repository, page after page, from GraphQL."""
        after: str | None = None
        while True:
            data = await self.graphql(query, {**variables, "after": after})
            try:
                page = data["repository"][connection]
                nodes, info = page["nodes"], page["pageInfo"]
            except KeyError, TypeError:
                raise GitHubError(f"GitHub GraphQL gave no {connection}") from None
            for node in nodes:
                yield node
            if not info["hasNextPage"]:
                return
            after = info["endCursor"]

    async def graphql(self, query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
        """Send a GraphQL query and give its `data`. It is for the scripts, not in the port."""
        body = {"query": query, "variables": dict(variables)}
        response = await self._send(
            partial(self._client.post, "/graphql", json=body, headers=self._headers)
        )
        answer = response.json()
        if answer.get("errors") or not answer.get("data"):
            raise GitHubError(f"GitHub GraphQL gave no data: {answer.get('errors')}")
        return answer["data"]

    async def list_related_issues(
        self, owner: str, repository: str, number: int
    ) -> list[tuple[str, int]]:
        url: str | None = f"/repos/{owner}/{repository}/issues/{number}/relates_to"
        params: dict[str, str | int] | None = {"per_page": PAGE_SIZE}
        headers = {**self._headers, "X-GitHub-Api-Version": RELATES_TO_API_VERSION}
        found: list[tuple[str, int]] = []
        while url is not None:
            response = await self._send(
                partial(self._client.get, url, params=params, headers=headers)
            )
            for item in response.json():
                owner_name = item["repository_url"].rsplit("/", 2)[-2:]
                found.append(("/".join(owner_name), item["number"]))
            url = response.links.get("next", {}).get("url")
            params = None
        return found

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
        return await self._send(
            lambda: self._client.get(url, params=params, headers=headers),
            not_modified=etag is not None,
        )

    async def _send(
        self,
        request: Callable[[], Awaitable[httpx2.Response]],
        *,
        not_modified: bool = False,
    ) -> httpx2.Response:
        """Send a request, and wait and try again when GitHub says that the limit is reached."""
        for attempt in range(1, MAX_TRIES + 1):
            try:
                response = await request()
            except httpx2.TransportError as error:
                raise GitHubError(f"cannot reach GitHub: {error}") from error
            wait = rate_limit_wait(response)
            if wait is None and (
                response.status_code == 200 or (response.status_code == 304 and not_modified)
            ):
                return response
            if wait is None or wait > self._max_wait or attempt == MAX_TRIES:
                raise GitHubError(
                    _describe(response, wait),
                    permanent=wait is None and _is_permanent(response),
                )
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


def rate_limit_wait(response: httpx2.Response) -> float | None:
    """Seconds to wait if the response means "limit reached", else None."""
    if response.status_code == 200:
        # GraphQL says that the limit is reached with status 200 and an error.
        if response.headers.get("x-ratelimit-remaining") != "0" or not _is_rate_limited(response):
            return None
    elif response.status_code not in (403, 429):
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


def _is_rate_limited(response: httpx2.Response) -> bool:
    """True for a GraphQL answer that has a rate limit error."""
    try:
        errors = response.json()["errors"]
        return any(error.get("type") == "RATE_LIMITED" for error in errors)
    except ValueError, KeyError, TypeError, AttributeError:
        return False


def _targets(connection: dict[str, Any]) -> list[tuple[str, int]]:
    """The issues of a GraphQL list, as (`owner/name`, number)."""
    return [(i["repository"]["nameWithOwner"], i["number"]) for i in connection["nodes"]]


def _is_permanent(response: httpx2.Response) -> bool:
    """True when a later try would fail the same way."""
    if response.status_code == 403:  # a secondary rate limit can come with no header
        return "rate limit" not in response.text.lower()
    return response.status_code in (401, 404, 410)


def _describe(response: httpx2.Response, wait: float | None) -> str:
    if wait is not None:
        return f"GitHub rate limit reached: the limit resets in {wait:.0f} s"
    if response.status_code == 404:
        return "GitHub gave 404: the repository does not exist, or the token cannot read it"
    return f"GitHub gave status {response.status_code}"
