"""`SearchBackend` adapter that searches with Postgres: `tsvector` and pgvector."""

from collections.abc import Sequence
from typing import Any, LiteralString

from psycopg import sql
from psycopg.abc import Query
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.pull_request_search_index_postgres_adapter import vector_literal
from indexer.domain.search import ItemKind, SearchFilters, SearchHit, SearchMode

RRF_K = 60
"""The constant of reciprocal rank fusion: a result at rank `r` adds `1 / (RRF_K + r)`."""

EF_SEARCH = 100
"""The least `hnsw.ef_search`. A search that wants `k` results uses `2 * k` if that is more."""

EF_SEARCH_MAX = 1000
"""The most that pgvector accepts for `hnsw.ef_search`."""

MIN_CANDIDATES = 50
"""Each part of a hybrid search takes at least this many results before the fusion."""

# The filters. `items_index` (migration 0010) has the issues and the pull requests, with their
# search data and the name of the repository. An item is (`kind`, `id`): `id` alone is not unique.
# An item must have all the labels of the filter. A filter with no label has no cost.
# `NOT MATERIALIZED` lets the planner use the GIN indexes of the two tables.
CANDIDATES = """
WITH candidates AS NOT MATERIALIZED (
    SELECT i.kind, i.id, i.number, i.title, i.body, i.state, i.tsv, i.embedding, i.repository
    FROM items_index i
    WHERE (%(repository)s::text IS NULL OR i.repository = %(repository)s)
      AND (%(state)s::text IS NULL OR i.state = %(state)s)
      AND (%(kind)s::text IS NULL OR i.kind = %(kind)s)
      AND (cardinality(%(labels)s::text[]) = 0 OR (
          SELECT count(DISTINCT l.name)
          FROM item_labels il
          JOIN labels l ON l.id = il.label_id
          WHERE il.kind = i.kind AND il.id = i.id AND l.name = ANY(%(labels)s::text[])
      ) = cardinality(%(labels)s::text[]))
)
"""

QUERY = """
, q AS (SELECT websearch_to_tsquery('english', %(query)s) AS query)
"""

# Each part gives `kind`, `id`, `score` and `rank` (1 is the best).
LEXICAL = """
lexical AS (
    SELECT kind, id, score, row_number() OVER (ORDER BY score DESC, kind, id) AS rank
    FROM (
        SELECT c.kind, c.id, ts_rank_cd(c.tsv, q.query)::float8 AS score
        FROM candidates c, q
        WHERE c.tsv @@ (SELECT query FROM q)
        ORDER BY score DESC, c.kind, c.id
        LIMIT %(k)s
    ) t
)
"""

# The dense part reads `item_embeddings`, which has one HNSW index for all the items (ADR 0018).
# An order by distance over the view `items_index` cannot use an index, so the part does not use
# `candidates`. The table has the columns of every filter: the repository, the kind, the state
# and the IDs of the labels. `_run` turns the name of the repository and the names of the labels
# into IDs first. With a value in the query, the planner knows how many rows pass the filter:
# it uses the HNSW index for a filter that most items pass, and the btree index or the GIN index
# (then it sorts the few rows, and the result is exact) for a filter that few items pass.
# `hnsw.iterative_scan` makes the HNSW scan go on until enough rows pass. The results of an HNSW
# scan are approximate and not exactly in order (`relaxed_order`), so the outer query sorts them
# again, from a `MATERIALIZED` CTE.
#
# An item must have all the labels. A label name can belong to labels of more than one
# repository, so the test for one name is `label_ids && ids`, with all the IDs of the name. There
# is one test for each name, and `LABELS_TOKEN` marks where `_run` puts them.
LABELS_TOKEN: LiteralString = "/*LABELS*/"

DENSE_FILTERS = """
      AND (%(repository_id)s::bigint IS NULL OR e.repository_id = %(repository_id)s)
      AND (%(kind)s::text IS NULL OR e.kind = %(kind)s)
      AND (%(state)s::text IS NULL OR e.state = %(state)s)
      /*LABELS*/
"""

DENSE = f"""
approx AS MATERIALIZED (
    SELECT e.kind, e.id, (1 - (e.embedding <=> %(vector)s::vector))::float8 AS score
    FROM item_embeddings e
    WHERE true {DENSE_FILTERS}
    ORDER BY e.embedding <=> %(vector)s::vector
    LIMIT %(k)s
),
dense AS (
    SELECT kind, id, score, row_number() OVER (ORDER BY score DESC, kind, id) AS rank
    FROM approx
)
"""

FUSED = """
fused AS (
    SELECT kind, id, sum(1.0 / (%(rrf_k)s + rank))::float8 AS score
    FROM (
        SELECT kind, id, rank FROM lexical
        UNION ALL
        SELECT kind, id, rank FROM dense
    ) both_parts
    GROUP BY kind, id
)
"""

# The parts have applied the filters already, so the hits are read from `items_index` by key. With
# a plain join, the planner reads the whole view and joins it to the hits: a full scan of both
# item tables, which takes longer for each new item (ADR 0018). `LATERAL` with `OFFSET 0` keeps the
# planner from flattening the subquery, so it makes one lookup by primary key for each hit.
# `ts_headline` shows the words of the query in the body. With no match, it shows the start.
SELECT_HITS = """
SELECT c.kind, c.id, c.number, c.title, c.state, c.repository, ranked.score,
       coalesce(c.body, '') AS body,
       ts_headline('english', coalesce(nullif(c.body, ''), c.title), q.query,
                   'MinWords=15, MaxWords=35, StartSel="", StopSel=""') AS snippet
FROM ranked
CROSS JOIN LATERAL (
    SELECT i.kind, i.id, i.number, i.title, i.state, i.repository, i.body
    FROM items_index i WHERE i.kind = ranked.kind AND i.id = ranked.id
    OFFSET 0
) c
CROSS JOIN q
ORDER BY ranked.score DESC, c.kind, c.id
LIMIT %(limit)s
"""

# The snippet of `similar` is the start of the body. The query has all the words of the source,
# so `ts_headline` would show the part with the most of them: often the template of the pull
# request ("Checklist", "Tests pass"), not its summary.
SIMILAR_SELECT_HITS = """
SELECT c.kind, c.id, c.number, c.title, c.state, c.repository, ranked.score,
       coalesce(c.body, '') AS body,
       left(coalesce(nullif(c.body, ''), c.title), 200) AS snippet
FROM ranked
CROSS JOIN LATERAL (
    SELECT i.kind, i.id, i.number, i.title, i.state, i.repository, i.body
    FROM items_index i WHERE i.kind = ranked.kind AND i.id = ranked.id
    OFFSET 0
) c
ORDER BY ranked.score DESC, c.kind, c.id
LIMIT %(limit)s
"""

SQL: dict[SearchMode, LiteralString] = {
    SearchMode.LEXICAL: f"{CANDIDATES}{QUERY}, {LEXICAL}, "
    f"ranked AS (SELECT kind, id, score FROM lexical){SELECT_HITS}",
    SearchMode.DENSE: f"{CANDIDATES}{QUERY}, {DENSE}, "
    f"ranked AS (SELECT kind, id, score FROM dense){SELECT_HITS}",
    SearchMode.HYBRID: f"{CANDIDATES}{QUERY}, {LEXICAL}, {DENSE}, {FUSED}, "
    f"ranked AS (SELECT * FROM fused){SELECT_HITS}",
}

# `similar`: the embedding of the source is the vector, and its words are not used (ADR 0017).
# A source with no embedding is found by words: the `WORDS` words that it has most often. The
# counts of `word_stats` leave out a word that only one item has, and a word that is in more than
# `MAX_SHARE` of the items of the repository. The second rule applies only if at least `WORDS`
# words stay: a small repository keeps its common words. Of two words with the same frequency,
# the rarer one comes first. With no counts for the repository, no word is left out.
# The lexemes are quoted for `to_tsquery` (a quote or a backslash in a lexeme is removed). `query`
# is NULL when the source has an embedding, so the word part then finds nothing.
WORDS = 15
MAX_SHARE = 0.2

SOURCE = """
, src AS (
    SELECT i.embedding,
           CASE WHEN i.embedding IS NULL THEN (
               SELECT to_tsquery('simple', string_agg(
                          chr(39) || translate(t.lexeme, chr(39) || chr(92), '') || chr(39),
                          ' | '))
               FROM (
                   SELECT c.lexeme
                   FROM (
                       SELECT w.lexeme, s.ndoc, cardinality(w.positions) AS frequency,
                              coalesce(s.ndoc <= n.documents * %(max_share)s, true) AS rare,
                              count(*) FILTER (WHERE s.ndoc <= n.documents * %(max_share)s)
                                  OVER () AS rare_words
                       FROM unnest(i.tsv) AS w
                       LEFT JOIN word_stats_repositories n ON n.repository_id = i.repository_id
                       LEFT JOIN word_stats s
                              ON s.repository_id = i.repository_id AND s.word = w.lexeme
                       WHERE n.documents IS NULL OR s.ndoc >= 2
                   ) c
                   WHERE c.rare OR c.rare_words < %(words)s
                   ORDER BY c.frequency DESC, c.ndoc, c.lexeme
                   LIMIT %(words)s
               ) t
           ) END AS query
    FROM items_index i
    WHERE i.kind = %(source_kind)s AND i.id = %(source)s
),
q AS (SELECT query FROM src)
"""

NOT_SOURCE: LiteralString = "NOT (c.kind = %(source_kind)s AND c.id = %(source)s)"

SIMILAR_LEXICAL = f"""
lexical AS (
    SELECT c.kind, c.id, ts_rank_cd(c.tsv, q.query)::float8 AS score
    FROM candidates c, q
    WHERE c.tsv @@ (SELECT query FROM q) AND {NOT_SOURCE}
    ORDER BY score DESC, c.kind, c.id
    LIMIT %(limit)s
)
"""

SIMILAR_DENSE = f"""
approx AS MATERIALIZED (
    SELECT e.kind, e.id, (1 - (e.embedding <=> (SELECT embedding FROM src)))::float8 AS score
    FROM item_embeddings e
    WHERE (SELECT embedding FROM src) IS NOT NULL
      AND NOT (e.kind = %(source_kind)s AND e.id = %(source)s) {DENSE_FILTERS}
    ORDER BY e.embedding <=> (SELECT embedding FROM src)
    LIMIT %(limit)s
),
dense AS (
    SELECT kind, id, score FROM approx ORDER BY score DESC, kind, id
)
"""

# Only one of the two parts has results.
SIMILAR_SQL: LiteralString = (
    f"{CANDIDATES}{SOURCE}, {SIMILAR_DENSE}, {SIMILAR_LEXICAL}, "
    f"ranked AS (SELECT * FROM dense UNION ALL SELECT * FROM lexical){SIMILAR_SELECT_HITS}"
)

LABEL_IDS_SQL = """
SELECT name, array_agg(id ORDER BY id) FROM labels WHERE name = ANY(%s) GROUP BY name
"""

REPOSITORY_ID_SQL = """
SELECT r.id FROM repositories r JOIN repository_owners o ON o.id = r.owner_id
WHERE o.name || '/' || r.name = %s
"""

GET_FROM = """
SELECT i.kind, i.id, i.number, i.title, i.state, i.repository,
       0.0::float8 AS score, i.title AS snippet, coalesce(i.body, '') AS body
FROM items_index i
"""
GET_SQL = GET_FROM + "WHERE i.repository = %(repository)s AND i.number = %(number)s"
GET_BY_ID_SQL = GET_FROM + "WHERE i.kind = %(kind)s AND i.id = %(id)s"


def to_hit(row: dict[str, Any]) -> SearchHit:
    return SearchHit(**{**row, "kind": ItemKind(row["kind"])})


class SearchBackendPostgresAdapter:
    """Searches the view `items_index`: the issues and the pull requests.

    - **lexical:** `websearch_to_tsquery` and `ts_rank_cd` on the `tsv` columns (title weight A,
      body weight B). This is not BM25: the rank has no inverse document frequency.
    - **dense:** the cosine similarity of the embedding (`1 - (embedding <=> query)`).
    - **hybrid:** the best results of both, fused with reciprocal rank fusion (RRF), in one
      statement.

    `similar` uses the dense part, and the score is the cosine similarity. For a source with no
    embedding it uses the word part, and the score is that of `ts_rank_cd`.

    The lexical part runs on the candidates that the filters leave. The dense part reads the table
    `item_embeddings` with its HNSW index, so it is approximate (ADR 0018).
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
            "kind": None if filters.kind is None else filters.kind.value,
            "labels": list(filters.labels),
            "limit": limit,
            "k": max(limit, MIN_CANDIDATES),
            "rrf_k": RRF_K,
        }
        return await self._run(SQL[mode], params, params["k"])

    async def _run(
        self, statement: LiteralString, params: dict[str, Any], wanted: int
    ) -> list[SearchHit]:
        """Run a search with the settings of the HNSW scan, in one transaction.

        `ef_search` must be more than the number of results that the scan gives: at 40 and 50
        results, the recall of the benchmark was 0.78. A custom plan for each request keeps the
        index in use: a generic plan for `%(repository)s IS NULL OR ...` cannot choose it.
        """
        ef_search = min(max(EF_SEARCH, 2 * wanted), EF_SEARCH_MAX)
        async with self._pool.connection() as connection, connection.transaction():
            repository_id = None
            if params["repository"] is not None:
                cursor = await connection.execute(REPOSITORY_ID_SQL, (params["repository"],))
                row = await cursor.fetchone()
                if row is None:
                    return []  # no such repository, so no item
                repository_id = row[0]
            params = {**params, "repository_id": repository_id}
            query: Query = statement
            if LABELS_TOKEN in statement:  # a dense part: it tests the label IDs of the table
                names = tuple(dict.fromkeys(params["labels"]))
                label_ids: dict[str, list[int]] = {}
                if names:
                    cursor = await connection.execute(LABEL_IDS_SQL, (list(names),))
                    label_ids = {name: ids for name, ids in await cursor.fetchall()}
                    if len(label_ids) < len(names):
                        return []  # a label that does not exist: no item has it
                tests = [
                    sql.SQL(" AND e.label_ids && ")
                    + sql.Placeholder(f"label_ids_{n}")
                    + sql.SQL("::bigint[]")
                    for n in range(len(names))
                ]
                for n, name in enumerate(names):
                    params[f"label_ids_{n}"] = label_ids[name]
                head, _, tail = statement.partition(LABELS_TOKEN)
                query = sql.SQL(head) + sql.Composed(tests) + sql.SQL(tail)
            await connection.execute(
                "SELECT set_config('hnsw.ef_search', %s, true),"
                " set_config('hnsw.iterative_scan', 'relaxed_order', true),"
                " set_config('plan_cache_mode', 'force_custom_plan', true)",
                (str(ef_search),),
            )
            cursor = await connection.cursor(row_factory=dict_row).execute(query, params)
            rows = await cursor.fetchall()
        return [to_hit(row) for row in rows]

    async def get(self, repository: str, number: int) -> SearchHit | None:
        async with self._pool.connection() as connection:
            cursor = await connection.cursor(row_factory=dict_row).execute(
                GET_SQL, {"repository": repository, "number": number}
            )
            row = await cursor.fetchone()
        return None if row is None else to_hit(row)

    async def get_by_id(self, kind: ItemKind, item_id: int) -> SearchHit | None:
        async with self._pool.connection() as connection:
            cursor = await connection.cursor(row_factory=dict_row).execute(
                GET_BY_ID_SQL, {"kind": kind.value, "id": item_id}
            )
            row = await cursor.fetchone()
        return None if row is None else to_hit(row)

    async def similar(
        self, kind: ItemKind, item_id: int, *, filters: SearchFilters, limit: int
    ) -> list[SearchHit]:
        params = {
            "source_kind": kind.value,
            "source": item_id,
            "kind": None if filters.kind is None else filters.kind.value,
            "repository": filters.repository,
            "state": filters.state,
            "labels": list(filters.labels),
            "limit": limit,
            "words": WORDS,
            "max_share": MAX_SHARE,
        }
        return await self._run(SIMILAR_SQL, params, limit)
