"""`PullRequestSearchIndex` adapter that writes to Postgres (with the `vector` extension)."""

from collections.abc import Sequence

from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.pull_request_sql import PULL_REQUEST_LABEL_IDS
from indexer.domain.pull_request_search import IndexablePullRequest

SEARCH_TEXT = (
    "CASE WHEN coalesce(p.body, '') = '' THEN p.title ELSE p.title || E'\\n\\n' || p.body END"
)
"""The SQL form of `IndexablePullRequest.text`."""

STALE_FROM = f"""
FROM pull_requests p
LEFT JOIN pull_request_search s ON s.pull_request_id = p.id
WHERE (s.pull_request_id IS NULL
   OR s.content_hash <> encode(sha256(convert_to({SEARCH_TEXT}, 'UTF8')), 'hex'))
"""

SELECT_STALE = f"SELECT p.id, p.title, p.body {STALE_FROM} ORDER BY p.id LIMIT %s"

SELECT_STALE_FOR = f"SELECT p.id, p.title, p.body {STALE_FROM} AND p.id = ANY(%s) ORDER BY p.id"

UPSERT_SEARCH = """
INSERT INTO pull_request_search (pull_request_id, content_hash)
VALUES (%s, %s)
ON CONFLICT (pull_request_id) DO UPDATE SET
    content_hash = EXCLUDED.content_hash,
    indexed_at = now()
"""

# The embedding goes to `item_embeddings` in the same transaction (migration 0014).
UPSERT_EMBEDDING = f"""
INSERT INTO item_embeddings (kind, id, repository_id, state, label_ids, embedding)
SELECT 'pull_request', p.id, p.repository_id, p.state, {PULL_REQUEST_LABEL_IDS}, %s::vector
FROM pull_requests p
WHERE p.id = %s
ON CONFLICT (kind, id) DO UPDATE SET
    repository_id = EXCLUDED.repository_id,
    state = EXCLUDED.state,
    label_ids = EXCLUDED.label_ids,
    embedding = EXCLUDED.embedding
"""


def vector_literal(vector: Sequence[float]) -> str:
    """Write a vector in the text form that the `vector` type reads: `[0.1,0.2]`."""
    return "[" + ",".join(repr(float(number)) for number in vector) + "]"


class PullRequestSearchIndexPostgresAdapter:
    """Reads the pull requests that need an index, and saves the search rows."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def stale(self, limit: int) -> list[IndexablePullRequest]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT_STALE, (limit,))
            rows = await cursor.fetchall()
        return [IndexablePullRequest(id_, title, body) for id_, title, body in rows]

    async def stale_for(self, pull_request_ids: Sequence[int]) -> list[IndexablePullRequest]:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT_STALE_FOR, (list(pull_request_ids),))
            rows = await cursor.fetchall()
        return [IndexablePullRequest(id_, title, body) for id_, title, body in rows]

    async def save(
        self, items: Sequence[IndexablePullRequest], vectors: Sequence[Sequence[float]]
    ) -> None:
        if len(items) != len(vectors):
            raise ValueError("There must be one vector for each item.")
        async with self._pool.connection() as connection, connection.transaction():
            for item, vector in zip(items, vectors, strict=True):
                await connection.execute(UPSERT_SEARCH, (item.pull_request_id, item.content_hash))
                await connection.execute(
                    UPSERT_EMBEDDING, (vector_literal(vector), item.pull_request_id)
                )
