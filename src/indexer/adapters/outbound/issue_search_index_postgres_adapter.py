"""`IssueSearchIndex` adapter that writes to Postgres (with the `vector` extension)."""

from collections.abc import Sequence

from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.issue_sql import ISSUE_LABEL_IDS
from indexer.adapters.outbound.pull_request_search_index_postgres_adapter import vector_literal
from indexer.domain.issue_search import IndexableIssue

SEARCH_TEXT = (
    "CASE WHEN coalesce(i.body, '') = '' THEN i.title ELSE i.title || E'\\n\\n' || i.body END"
)
"""The SQL form of `IndexableIssue.text`."""

STALE_FROM = f"""
FROM issues i
LEFT JOIN issue_search s ON s.issue_id = i.id
WHERE (s.issue_id IS NULL
   OR s.content_hash <> encode(sha256(convert_to({SEARCH_TEXT}, 'UTF8')), 'hex'))
"""

SELECT_STALE = f"SELECT i.id, i.title, i.body {STALE_FROM} ORDER BY i.id LIMIT %s"

SELECT_STALE_FOR = f"SELECT i.id, i.title, i.body {STALE_FROM} AND i.id = ANY(%s) ORDER BY i.id"

UPSERT_SEARCH = """
INSERT INTO issue_search (issue_id, content_hash)
VALUES (%s, %s)
ON CONFLICT (issue_id) DO UPDATE SET
    content_hash = EXCLUDED.content_hash,
    indexed_at = now()
"""

# The embedding goes to `item_embeddings` in the same transaction (migration 0014).
UPSERT_EMBEDDING = f"""
INSERT INTO item_embeddings (kind, id, repository_id, state, label_ids, embedding)
SELECT 'issue', i.id, i.repository_id, i.state, {ISSUE_LABEL_IDS}, %s::vector
FROM issues i
WHERE i.id = %s
ON CONFLICT (kind, id) DO UPDATE SET
    repository_id = EXCLUDED.repository_id,
    state = EXCLUDED.state,
    label_ids = EXCLUDED.label_ids,
    embedding = EXCLUDED.embedding
"""


class IssueSearchIndexPostgresAdapter:
    """Reads the issues that need an index, and saves the search rows."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def stale(self, limit: int) -> list[IndexableIssue]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT_STALE, (limit,))
            rows = await cursor.fetchall()
        return [IndexableIssue(id_, title, body) for id_, title, body in rows]

    async def stale_for(self, issue_ids: Sequence[int]) -> list[IndexableIssue]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT_STALE_FOR, (list(issue_ids),))
            rows = await cursor.fetchall()
        return [IndexableIssue(id_, title, body) for id_, title, body in rows]

    async def save(
        self, items: Sequence[IndexableIssue], vectors: Sequence[Sequence[float]]
    ) -> None:
        if len(items) != len(vectors):
            raise ValueError("There must be one vector for each item.")
        async with self._pool.connection() as connection, connection.transaction():
            for item, vector in zip(items, vectors, strict=True):
                await connection.execute(UPSERT_SEARCH, (item.issue_id, item.content_hash))
                await connection.execute(UPSERT_EMBEDDING, (vector_literal(vector), item.issue_id))
