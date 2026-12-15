"""`EtagStore` adapter that keeps the ETags in the `github_etags` table of Postgres."""

from psycopg_pool import AsyncConnectionPool

from indexer.ports.etag_store import CachedPage

GET_PAGE = "SELECT etag, next_url FROM github_etags WHERE url = %s"

PUT_PAGE = """
INSERT INTO github_etags (url, etag, next_url) VALUES (%s, %s, %s)
ON CONFLICT (url) DO UPDATE SET
    etag = EXCLUDED.etag,
    next_url = EXCLUDED.next_url,
    updated_at = now()
"""


class EtagStorePostgresAdapter:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get(self, url: str) -> CachedPage | None:
        async with self._pool.connection() as conn:
            cursor = await conn.execute(GET_PAGE, (url,))
            row = await cursor.fetchone()
        return CachedPage(etag=row[0], next_url=row[1]) if row else None

    async def put(self, url: str, page: CachedPage) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(PUT_PAGE, (url, page.etag, page.next_url))
