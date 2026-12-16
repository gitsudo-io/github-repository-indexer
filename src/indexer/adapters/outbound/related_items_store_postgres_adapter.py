"""`RelatedItemsStore` adapter that keeps the lists in Postgres (migration 0011)."""

from collections.abc import Sequence
from typing import LiteralString

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from indexer.domain.search import ItemKind, SearchHit
from indexer.ports.related_items_store import StoredRelated

# The header is on the search table of each kind.
SELECT_HEADER: dict[ItemKind, LiteralString] = {
    ItemKind.PULL_REQUEST: """
        SELECT related_content_hash, related_computed_at
        FROM pull_request_search WHERE pull_request_id = %s
    """,
    ItemKind.ISSUE: """
        SELECT related_content_hash, related_computed_at
        FROM issue_search WHERE issue_id = %s
    """,
}

# A plain UPDATE of the two columns: the save of an embedding does not touch them.
UPDATE_HEADER: dict[ItemKind, LiteralString] = {
    ItemKind.PULL_REQUEST: """
        UPDATE pull_request_search SET related_content_hash = %s, related_computed_at = now()
        WHERE pull_request_id = %s
    """,
    ItemKind.ISSUE: """
        UPDATE issue_search SET related_content_hash = %s, related_computed_at = now()
        WHERE issue_id = %s
    """,
}

# The title, the state and the repository are read now, not when the list was computed.
SELECT_ITEMS = """
SELECT i.kind, i.id, i.number, i.title, i.state, i.repository, r.score, r.rerank_score,
       coalesce(i.body, '') AS body,
       left(coalesce(nullif(i.body, ''), i.title), 200) AS snippet
FROM related_items r
JOIN items_index i ON i.kind = r.related_kind AND i.id = r.related_id
WHERE r.source_kind = %s AND r.source_id = %s
ORDER BY r.rank
"""

DELETE_ITEMS = "DELETE FROM related_items WHERE source_kind = %s AND source_id = %s"

INSERT_ITEM = """
INSERT INTO related_items
    (source_kind, source_id, rank, related_kind, related_id, score, rerank_score)
VALUES (%s, %s, %s, %s, %s, %s, %s)
"""

# The hash is the one of `IndexablePullRequest.content_hash` and `IndexableIssue.content_hash`.
SELECT_PENDING = """
SELECT i.kind, i.id
FROM items_index i
JOIN (
    SELECT 'pull_request' AS kind, pull_request_id AS id, related_content_hash
    FROM pull_request_search
    UNION ALL
    SELECT 'issue', issue_id, related_content_hash FROM issue_search
) h ON h.kind = i.kind AND h.id = i.id
WHERE i.embedding IS NOT NULL
  AND h.related_content_hash IS DISTINCT FROM encode(sha256(convert_to(
      CASE WHEN coalesce(i.body, '') = '' THEN i.title ELSE i.title || E'\\n\\n' || i.body END,
      'UTF8')), 'hex')
ORDER BY i.kind, i.id
LIMIT %s
"""


class RelatedItemsStorePostgresAdapter:
    """Reads and writes `related_items` and the related columns of the search rows."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get(self, kind: ItemKind, item_id: int) -> StoredRelated | None:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT_HEADER[kind], (item_id,))
            header = await cursor.fetchone()
            if header is None or header[0] is None:
                return None
            cursor = await connection.cursor(row_factory=dict_row).execute(
                SELECT_ITEMS, (kind.value, item_id)
            )
            rows = await cursor.fetchall()
        hits = [SearchHit(**{**row, "kind": ItemKind(row["kind"])}) for row in rows]
        return StoredRelated(header[0], header[1], hits)

    async def save(
        self, kind: ItemKind, item_id: int, content_hash: str, hits: Sequence[SearchHit]
    ) -> None:
        async with self._pool.connection() as connection, connection.transaction():
            cursor = await connection.execute(UPDATE_HEADER[kind], (content_hash, item_id))
            if cursor.rowcount == 0:
                raise LookupError(f"The {kind} {item_id} is not indexed")
            await connection.execute(DELETE_ITEMS, (kind.value, item_id))
            for rank, hit in enumerate(hits, start=1):
                await connection.execute(
                    INSERT_ITEM,
                    (
                        kind.value,
                        item_id,
                        rank,
                        hit.kind.value,
                        hit.id,
                        hit.score,
                        hit.rerank_score,
                    ),
                )

    async def pending(self, limit: int) -> list[tuple[ItemKind, int]]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT_PENDING, (limit,))
            return [(ItemKind(kind), item_id) for kind, item_id in await cursor.fetchall()]

    async def clear(self) -> None:
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute("DELETE FROM related_items")
            await connection.execute(
                "UPDATE pull_request_search"
                " SET related_content_hash = NULL, related_computed_at = NULL"
            )
            await connection.execute(
                "UPDATE issue_search SET related_content_hash = NULL, related_computed_at = NULL"
            )
