-- The search data of the issues. It is the same as for the pull requests (migration 0005), in
-- tables of the issues: an issue is not a pull request, so nothing here points to the pull
-- request tables.
--
-- Lexical search: `issues.tsv` is a column that the database makes from `title` (weight A) and
-- `body` (weight B), with the `english` configuration, as for `pull_requests.tsv`. A GIN index
-- serves it.
--
-- Semantic search: `issue_search` has the embedding of each issue. This table is a projection
-- of `issues`. We can delete it and make it again at any time: scripts/index-issues.py --rebuild
-- does it. A rebuild of `issues` (scripts/rebuild-tables.py) does not delete these rows.
--
-- `content_hash` is the SHA-256 (in hexadecimal) of the text that was embedded: the title, a
-- blank line, and the body (only the title if the body is empty). It is the same rule as for the
-- pull requests. If the hash of the current text of an issue is not the same, the row is out of
-- date. A change of state or labels does not change the hash.
-- `embedding` has 1024 numbers (the model Qwen3-Embedding-0.6B). The unit of the distance is
-- cosine.
--
-- The columns for the related issues are not here: they come with the search of related items.

ALTER TABLE issues ADD COLUMN tsv tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('english', coalesce(title, '')), 'A')
    || setweight(to_tsvector('english', coalesce(body, '')), 'B')
) STORED;

CREATE INDEX issues_tsv_idx ON issues USING gin (tsv);

CREATE TABLE issue_search (
    issue_id     bigint PRIMARY KEY REFERENCES issues (id) DEFERRABLE INITIALLY IMMEDIATE,
    content_hash text NOT NULL,
    embedding    vector(1024),
    indexed_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX issue_search_embedding_idx
    ON issue_search USING hnsw (embedding vector_cosine_ops);
