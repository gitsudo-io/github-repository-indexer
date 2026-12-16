"""`RelatedPullRequestsStore` adapter that keeps the lists in Postgres (migration 0007)."""

from collections.abc import Sequence

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.pull_request_search_index_postgres_adapter import SEARCH_TEXT
from indexer.domain.search import ItemKind, SearchHit
from indexer.ports.related_pull_requests_store import StoredRelated

SELECT_HEADER = """
SELECT related_content_hash, related_computed_at
FROM pull_request_search WHERE pull_request_id = %s
"""

# The title, the state and the repository are read now, not when the list was computed.
SELECT_ITEMS = """
SELECT 'pull_request' AS kind, p.id, p.number, p.title, p.state,
       o.name || '/' || r.name AS repository,
       i.score, i.rerank_score, coalesce(p.body, '') AS body,
       left(coalesce(nullif(p.body, ''), p.title), 200) AS snippet
FROM pull_request_related_items i
JOIN pull_requests p ON p.id = i.related_pull_request_id
JOIN repositories r ON r.id = p.repository_id
JOIN repository_owners o ON o.id = r.owner_id
WHERE i.pull_request_id = %s
ORDER BY i.rank
"""

# A plain UPDATE of the two columns: the embedding save (`UPSERT_SEARCH`) does not touch them.
UPDATE_HEADER = """
UPDATE pull_request_search SET related_content_hash = %s, related_computed_at = now()
WHERE pull_request_id = %s
"""

DELETE_ITEMS = "DELETE FROM pull_request_related_items WHERE pull_request_id = %s"

INSERT_ITEM = """
INSERT INTO pull_request_related_items
    (pull_request_id, rank, related_pull_request_id, score, rerank_score)
VALUES (%s, %s, %s, %s, %s)
"""

SELECT_PENDING = f"""
SELECT s.pull_request_id
FROM pull_request_search s
JOIN pull_requests p ON p.id = s.pull_request_id
WHERE s.embedding IS NOT NULL
  AND s.related_content_hash IS DISTINCT FROM
      encode(sha256(convert_to({SEARCH_TEXT}, 'UTF8')), 'hex')
ORDER BY s.pull_request_id
LIMIT %s
"""


class RelatedPullRequestsStorePostgresAdapter:
    """Reads and writes `pull_request_related_items` and the related columns of the search row."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get(self, pull_request_id: int) -> StoredRelated | None:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT_HEADER, (pull_request_id,))
            header = await cursor.fetchone()
            if header is None or header[0] is None:
                return None
            cursor = await connection.cursor(row_factory=dict_row).execute(
                SELECT_ITEMS, (pull_request_id,)
            )
            rows = await cursor.fetchall()
        return StoredRelated(
            header[0],
            header[1],
            [SearchHit(**{**row, "kind": ItemKind(row["kind"])}) for row in rows],
        )

    async def save(
        self, pull_request_id: int, content_hash: str, hits: Sequence[SearchHit]
    ) -> None:
        async with self._pool.connection() as connection, connection.transaction():
            cursor = await connection.execute(UPDATE_HEADER, (content_hash, pull_request_id))
            if cursor.rowcount == 0:
                raise LookupError(f"Pull request {pull_request_id} is not indexed")
            await connection.execute(DELETE_ITEMS, (pull_request_id,))
            for rank, hit in enumerate(hits, start=1):
                await connection.execute(
                    INSERT_ITEM,
                    (pull_request_id, rank, hit.id, hit.score, hit.rerank_score),
                )

    async def pending(self, limit: int) -> list[int]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT_PENDING, (limit,))
            return [row[0] for row in await cursor.fetchall()]

    async def clear(self) -> None:
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute("DELETE FROM pull_request_related_items")
            await connection.execute(
                "UPDATE pull_request_search"
                " SET related_content_hash = NULL, related_computed_at = NULL"
            )
