"""The `EtagStore` port: remembers the ETag of a page that GitHub gave."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class CachedPage:
    """What we keep of one page of a list: its ETag, and the link to the next page.

    A `304 Not Modified` answer has no body, so the link to the next page comes from here.
    `next_url` is None for the last page.
    """

    etag: str
    next_url: str | None


class EtagStore(Protocol):
    """Keeps a `CachedPage` for each address of a page. This is a cache: it can lose rows.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def get(self, url: str) -> CachedPage | None:
        """Give the page that was kept for this address, or None."""
        ...

    async def put(self, url: str, page: CachedPage) -> None:
        """Keep the page for this address. It replaces an older one."""
        ...
