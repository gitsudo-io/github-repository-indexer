"""`EtagStore` adapter that keeps the ETags in a CSV file.

The file has one row for each page: `url`, `etag`, `next_url` (empty for the last page). It is a
cache, not a source of truth: you can delete the file at any time, and the next backfill then
reads every page again. The adapter reads the file when it starts and writes the whole file again
at each `put`, through a temporary file, so a crash never leaves half a file. It is meant for one
process at a time, with a small number of pages.
"""

import csv
import os
from pathlib import Path

from indexer.ports.etag_store import CachedPage

FIELDS = ("url", "etag", "next_url")


class EtagStoreCsvAdapter:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._pages: dict[str, CachedPage] = {}
        if path.exists():
            with path.open(newline="", encoding="utf-8") as file:
                for row in csv.DictReader(file):
                    if row.get("url") and row.get("etag"):
                        self._pages[row["url"]] = CachedPage(
                            etag=row["etag"], next_url=row.get("next_url") or None
                        )

    async def get(self, url: str) -> CachedPage | None:
        return self._pages.get(url)

    async def put(self, url: str, page: CachedPage) -> None:
        self._pages[url] = page
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(self._path.name + ".tmp")
        with temporary.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(FIELDS)
            for key, value in self._pages.items():
                writer.writerow((key, value.etag, value.next_url or ""))
        os.replace(temporary, self._path)
