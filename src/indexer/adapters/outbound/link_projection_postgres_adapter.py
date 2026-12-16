"""`LinkProjection` adapter that writes to Postgres."""

from datetime import datetime

from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.link_sql import link_statements
from indexer.domain.link_event import LinkChange, Target
from indexer.domain.search import LinkType

SELECT_GITHUB_LINKS = """
SELECT number, type, target_repository, target_number FROM item_links
WHERE repository_id = %s AND origin = 'github' AND NOT removed
"""


class LinkProjectionPostgresAdapter:
    """Records the links in `item_links`, all the statements of a change in one transaction."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def apply(self, change: LinkChange, at: datetime) -> None:
        async with self._pool.connection() as connection, connection.transaction():
            for sql, params in link_statements(change, at):
                await connection.execute(sql, params)  # pyright: ignore[reportArgumentType]

    async def github_links(self, repository_id: int) -> dict[tuple[int, LinkType], set[Target]]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT_GITHUB_LINKS, (repository_id,))
            rows = await cursor.fetchall()
        links: dict[tuple[int, LinkType], set[Target]] = {}
        for number, type_, repository, target in rows:
            links.setdefault((number, LinkType(type_)), set()).add((repository, target))
        return links
