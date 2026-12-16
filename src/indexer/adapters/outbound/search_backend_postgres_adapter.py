"""`SearchBackend` adapter that searches with Postgres: `tsvector` and pgvector."""

from collections.abc import Sequence
from typing import LiteralString

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.pull_request_search_index_postgres_adapter import vector_literal
from indexer.domain.search import SearchFilters, SearchHit, SearchMode

RRF_K = 60
"""The constant of reciprocal rank fusion: a result at rank `r` adds `1 / (RRF_K + r)`."""

MIN_CANDIDATES = 50
"""Each part of a hybrid search takes at least this many results before the fusion."""

# The filters. They join the tables, so the search table holds no copy of names, state or labels.
# A pull request must have all the labels of the filter. A filter with no label has no cost.
CANDIDATES = """
WITH candidates AS (
    SELECT p.id, p.number, p.title, p.body, p.state, p.tsv, o.name || '/' || r.name AS repository
    FROM pull_requests p
    JOIN repositories r ON r.id = p.repository_id
    JOIN repository_owners o ON o.id = r.owner_id
    WHERE (%(repository)s::text IS NULL OR o.name || '/' || r.name = %(repository)s)
      AND (%(state)s::text IS NULL OR p.state = %(state)s)
      AND (cardinality(%(labels)s::text[]) = 0 OR (
          SELECT count(DISTINCT l.name)
          FROM pull_request_labels pl
          JOIN labels l ON l.id = pl.label_id
          WHERE pl.pull_request_id = p.id AND l.name = ANY(%(labels)s::text[])
      ) = cardinality(%(labels)s::text[]))
)
"""

QUERY = """
, q AS (SELECT websearch_to_tsquery('english', %(query)s) AS query)
"""

# Each part gives `id`, `score` and `rank` (1 is the best).
LEXICAL = """
lexical AS (
    SELECT id, score, row_number() OVER (ORDER BY score DESC, id) AS rank
    FROM (
        SELECT c.id, ts_rank_cd(c.tsv, q.query)::float8 AS score
        FROM candidates c, q
        WHERE c.tsv @@ q.query
        ORDER BY score DESC, c.id
        LIMIT %(k)s
    ) t
)
"""

DENSE = """
dense AS (
    SELECT id, score, row_number() OVER (ORDER BY score DESC, id) AS rank
    FROM (
        SELECT c.id, (1 - (s.embedding <=> %(vector)s::vector))::float8 AS score
        FROM candidates c
        JOIN pull_request_search s ON s.pull_request_id = c.id
        WHERE s.embedding IS NOT NULL
        ORDER BY s.embedding <=> %(vector)s::vector, c.id
        LIMIT %(k)s
    ) t
)
"""

FUSED = """
fused AS (
    SELECT id, sum(1.0 / (%(rrf_k)s + rank))::float8 AS score
    FROM (SELECT id, rank FROM lexical UNION ALL SELECT id, rank FROM dense) both_parts
    GROUP BY id
)
"""

# `ts_headline` shows the words of the query in the body. With no match, it shows the start.
SELECT_HITS = """
SELECT c.id AS pull_request_id, c.number, c.title, c.state, c.repository, ranked.score,
       coalesce(c.body, '') AS body,
       ts_headline('english', coalesce(nullif(c.body, ''), c.title), q.query,
                   'MinWords=15, MaxWords=35, StartSel="", StopSel=""') AS snippet
FROM ranked
JOIN candidates c ON c.id = ranked.id
CROSS JOIN q
ORDER BY ranked.score DESC, c.id
LIMIT %(limit)s
"""

# The snippet of `similar` is the start of the body. The query has all the words of the source,
# so `ts_headline` would show the part with the most of them: often the template of the pull
# request ("Checklist", "Tests pass"), not its summary.
SIMILAR_SELECT_HITS = """
SELECT c.id AS pull_request_id, c.number, c.title, c.state, c.repository, ranked.score,
       coalesce(c.body, '') AS body,
       left(coalesce(nullif(c.body, ''), c.title), 200) AS snippet
FROM ranked
JOIN candidates c ON c.id = ranked.id
ORDER BY ranked.score DESC, c.id
LIMIT %(limit)s
"""

SQL: dict[SearchMode, LiteralString] = {
    SearchMode.LEXICAL: f"{CANDIDATES}{QUERY}, {LEXICAL}, ranked AS (SELECT id, score FROM lexical)"
    f"{SELECT_HITS}",
    SearchMode.DENSE: f"{CANDIDATES}{QUERY}, {DENSE}, ranked AS (SELECT id, score FROM dense)"
    f"{SELECT_HITS}",
    SearchMode.HYBRID: f"{CANDIDATES}{QUERY}, {LEXICAL}, {DENSE}, {FUSED}, "
    f"ranked AS (SELECT * FROM fused){SELECT_HITS}",
}

# `similar`: the source pull request takes the place of the query. Its embedding is the vector.
# Its words (the lexemes of its `tsv`) make a query with OR between them: `websearch_to_tsquery`
# would need all the words, and would find nothing. The lexemes are quoted for `to_tsquery`
# (a quote or a backslash in a lexeme is removed).
SOURCE = """
, src AS (
    SELECT p.id, s.embedding,
           (SELECT to_tsquery('simple', string_agg(
                       chr(39) || translate(lexeme, chr(39) || chr(92), '') || chr(39), ' | '))
            FROM unnest(tsvector_to_array(p.tsv)) AS lexeme) AS query
    FROM pull_requests p
    LEFT JOIN pull_request_search s ON s.pull_request_id = p.id
    WHERE p.id = %(source)s
),
q AS (SELECT query FROM src)
"""

SIMILAR_LEXICAL = LEXICAL.replace(
    "WHERE c.tsv @@ q.query", "WHERE c.tsv @@ q.query AND c.id <> %(source)s"
)

SIMILAR_DENSE = """
dense AS (
    SELECT id, score, row_number() OVER (ORDER BY score DESC, id) AS rank
    FROM (
        SELECT c.id, (1 - (s.embedding <=> src.embedding))::float8 AS score
        FROM candidates c
        JOIN pull_request_search s ON s.pull_request_id = c.id
        CROSS JOIN src
        WHERE s.embedding IS NOT NULL AND src.embedding IS NOT NULL AND c.id <> %(source)s
        ORDER BY s.embedding <=> src.embedding, c.id
        LIMIT %(k)s
    ) t
)
"""

SIMILAR_SQL: LiteralString = (
    f"{CANDIDATES}{SOURCE}, {SIMILAR_LEXICAL}, {SIMILAR_DENSE}, {FUSED}, "
    f"ranked AS (SELECT * FROM fused){SIMILAR_SELECT_HITS}"
)

GET_FROM = """
SELECT p.id AS pull_request_id, p.number, p.title, p.state, o.name || '/' || r.name AS repository,
       0.0::float8 AS score, p.title AS snippet, coalesce(p.body, '') AS body
FROM pull_requests p
JOIN repositories r ON r.id = p.repository_id
JOIN repository_owners o ON o.id = r.owner_id
"""
GET_SQL = GET_FROM + "WHERE o.name || '/' || r.name = %(repository)s AND p.number = %(number)s"
GET_BY_ID_SQL = GET_FROM + "WHERE p.id = %(id)s"


class SearchBackendPostgresAdapter:
    """Searches `pull_requests` and `pull_request_search`.

    - **lexical:** `websearch_to_tsquery` and `ts_rank_cd` on `pull_requests.tsv` (title weight A,
      body weight B). This is not BM25: the rank has no inverse document frequency.
    - **dense:** the cosine similarity of the embedding (`1 - (embedding <=> query)`).
    - **hybrid:** the best results of both, fused with reciprocal rank fusion (RRF), in one
      statement.

    The filters run first, and the ranking runs on what is left. At this size the planner may
    scan, and it does not need the HNSW index.
    """

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def search(
        self,
        query: str,
        vector: Sequence[float] | None,
        *,
        mode: SearchMode,
        filters: SearchFilters,
        limit: int,
    ) -> list[SearchHit]:
        if mode is not SearchMode.LEXICAL and vector is None:
            raise ValueError(f"The {mode} mode needs the vector of the query")
        params = {
            "query": query,
            "vector": None if vector is None else vector_literal(vector),
            "repository": filters.repository,
            "state": filters.state,
            "labels": list(filters.labels),
            "limit": limit,
            "k": max(limit, MIN_CANDIDATES),
            "rrf_k": RRF_K,
        }
        async with self._pool.connection() as connection:
            cursor = await connection.cursor(row_factory=dict_row).execute(SQL[mode], params)
            rows = await cursor.fetchall()
        return [SearchHit(**row) for row in rows]

    async def get(self, repository: str, number: int) -> SearchHit | None:
        async with self._pool.connection() as connection:
            cursor = await connection.cursor(row_factory=dict_row).execute(
                GET_SQL, {"repository": repository, "number": number}
            )
            row = await cursor.fetchone()
        return None if row is None else SearchHit(**row)

    async def get_by_id(self, pull_request_id: int) -> SearchHit | None:
        async with self._pool.connection() as connection:
            cursor = await connection.cursor(row_factory=dict_row).execute(
                GET_BY_ID_SQL, {"id": pull_request_id}
            )
            row = await cursor.fetchone()
        return None if row is None else SearchHit(**row)

    async def similar(
        self, pull_request_id: int, *, filters: SearchFilters, limit: int
    ) -> list[SearchHit]:
        params = {
            "source": pull_request_id,
            "repository": filters.repository,
            "state": filters.state,
            "labels": list(filters.labels),
            "limit": limit,
            "k": max(limit, MIN_CANDIDATES),
            "rrf_k": RRF_K,
        }
        async with self._pool.connection() as connection:
            cursor = await connection.cursor(row_factory=dict_row).execute(SIMILAR_SQL, params)
            rows = await cursor.fetchall()
        return [SearchHit(**row) for row in rows]
