-- The embeddings of the pull requests and the issues, in one table with one HNSW index.
--
-- The dense search compares the embeddings by cosine distance. An order by distance over the
-- view `items_index` cannot use an HNSW index, so the search read every vector. A table that
-- has all the embeddings can use one index. `item_embeddings` is a projection: the indexers
-- write it with the search row, in the same transaction.
--
-- An item is (`kind`, `id`), as in `items_index`. The table has only what never changes for an
-- item: its kind and its repository. The state and the labels change with events that the
-- indexer does not see, so a query reads them from the item tables.
-- There is no foreign key, because `id` points to one of two tables, and a rebuild of the
-- tables must not be blocked.
--
-- The embeddings move here from `pull_request_search` and `issue_search`: this migration
-- copies them, drops their `embedding` columns (and with them the old HNSW indexes), and makes
-- the view `items_index` again with the embedding from this table. The columns of the view stay
-- the same. The index has `ef_construction = 100` (the default is 64).

CREATE TABLE item_embeddings (
    kind          text   NOT NULL CHECK (kind IN ('pull_request', 'issue')),
    id            bigint NOT NULL,
    repository_id bigint NOT NULL,
    embedding     vector(1024) NOT NULL,
    PRIMARY KEY (kind, id)
);

INSERT INTO item_embeddings (kind, id, repository_id, embedding)
SELECT 'pull_request', p.id, p.repository_id, s.embedding
FROM pull_request_search s
JOIN pull_requests p ON p.id = s.pull_request_id
WHERE s.embedding IS NOT NULL;

INSERT INTO item_embeddings (kind, id, repository_id, embedding)
SELECT 'issue', i.id, i.repository_id, s.embedding
FROM issue_search s
JOIN issues i ON i.id = s.issue_id
WHERE s.embedding IS NOT NULL;

CREATE INDEX item_embeddings_embedding_idx
    ON item_embeddings USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 100);
CREATE INDEX item_embeddings_repository_idx ON item_embeddings (repository_id, kind);

DROP VIEW items_index;

ALTER TABLE pull_request_search DROP COLUMN embedding;
ALTER TABLE issue_search DROP COLUMN embedding;

CREATE VIEW items_index AS
WITH items AS (
    SELECT 'pull_request' AS kind, p.id, p.repository_id, p.number, p.title, p.body,
           p.state, p.updated_at, p.tsv, s.content_hash, e.embedding, s.indexed_at
    FROM pull_requests p
    LEFT JOIN pull_request_search s ON s.pull_request_id = p.id
    LEFT JOIN item_embeddings e ON e.kind = 'pull_request' AND e.id = p.id

    UNION ALL

    SELECT 'issue', i.id, i.repository_id, i.number, i.title, i.body,
           i.state, i.updated_at, i.tsv, s.content_hash, e.embedding, s.indexed_at
    FROM issues i
    LEFT JOIN issue_search s ON s.issue_id = i.id
    LEFT JOIN item_embeddings e ON e.kind = 'issue' AND e.id = i.id
)
SELECT items.*, o.name || '/' || r.name AS repository
FROM items
JOIN repositories r ON r.id = items.repository_id
JOIN repository_owners o ON o.id = r.owner_id;
