"""`ItemLinks` adapter that reads `item_links` and `items_index` in Postgres."""

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from indexer.domain.search import ItemKind, LinkType, SearchHit

SELECT_LINKED = """
WITH source AS (
    SELECT kind, repository_id, number, lower(repository) AS repository
    FROM items_index WHERE kind = %(kind)s AND id = %(id)s
),
found AS (
    -- The links that the source has.
    SELECT t.kind, t.id, l.type AS link
    FROM source s
    JOIN item_links l
      ON l.repository_id = s.repository_id AND l.number = s.number AND NOT l.removed
    JOIN items_index t
      ON lower(t.repository) = l.target_repository AND t.number = l.target_number
    WHERE l.type <> 'closes' OR (s.kind = 'pull_request' AND t.kind = 'issue')
    UNION
    -- The links that point to the source.
    SELECT t.kind, t.id, CASE l.type WHEN 'closes' THEN 'closed_by' ELSE l.type END
    FROM source s
    JOIN item_links l
      ON l.target_repository = s.repository AND l.target_number = s.number AND NOT l.removed
    JOIN items_index t ON t.repository_id = l.repository_id AND t.number = l.number
    WHERE l.type <> 'closes' OR (s.kind = 'issue' AND t.kind = 'pull_request')
)
SELECT i.kind, i.id, i.number, i.title, i.state, i.repository, 0.0::float8 AS score,
       coalesce(i.body, '') AS body,
       left(coalesce(nullif(i.body, ''), i.title), 200) AS snippet, f.link
FROM found f
JOIN items_index i ON i.kind = f.kind AND i.id = f.id
ORDER BY f.link = 'relates_to', i.repository, i.number
"""


class ItemLinksPostgresAdapter:
    """Reads the links. A link names its items by number, so the IDs are found here."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def linked(self, kind: ItemKind, item_id: int) -> list[SearchHit]:
        async with self._pool.connection() as connection:
            cursor = await connection.cursor(row_factory=dict_row).execute(
                SELECT_LINKED, {"kind": kind.value, "id": item_id}
            )
            rows = await cursor.fetchall()
        return [
            SearchHit(**{**row, "kind": ItemKind(row["kind"]), "link": LinkType(row["link"])})
            for row in rows
        ]
