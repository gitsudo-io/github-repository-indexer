-- The search data of the pull requests.
--
-- Lexical search: `pull_requests.tsv` is a column that the database makes from `title` (weight
-- A) and `body` (weight B), with the `english` configuration. A word in the title ranks higher
-- than the same word in the body. It is cheap to make, so it is part of the row. A GIN index
-- serves it.
--
-- Semantic search: `pull_request_search` has the embedding of each pull request. This table is a
-- projection of `pull_requests`, like `pull_requests` is a projection of the events in
-- `webhook_events`. So the chain is: events, then `pull_requests`, then this table. We can delete
-- this table and make it again from `pull_requests` at any time: scripts/index-pull-requests.py
-- --rebuild does it. A rebuild of `pull_requests` (scripts/rebuild-tables.py) does not delete
-- these rows. It writes the same pull requests again, and the checks of the foreign key wait
-- until the end of its transaction. Embedding a text is slow, so the script (without --rebuild)
-- embeds only the pull requests that have no row, or whose text changed.
--
-- `content_hash` is the SHA-256 (in hexadecimal) of the text that was embedded: the title, a blank
-- line, and the body (only the title if the body is empty). If the hash of the current text of a
-- pull request is not the same, the row is out of date.
-- `embedding` has 1024 numbers (the model Qwen3-Embedding-0.6B). It is NULL until the text is
-- embedded. The unit of the distance is cosine.

CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE pull_requests ADD COLUMN tsv tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('english', coalesce(title, '')), 'A')
    || setweight(to_tsvector('english', coalesce(body, '')), 'B')
) STORED;

CREATE INDEX pull_requests_tsv_idx ON pull_requests USING gin (tsv);

CREATE TABLE pull_request_search (
    pull_request_id bigint PRIMARY KEY REFERENCES pull_requests (id) DEFERRABLE INITIALLY IMMEDIATE,
    content_hash    text NOT NULL,
    embedding       vector(1024),
    indexed_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX pull_request_search_embedding_idx
    ON pull_request_search USING hnsw (embedding vector_cosine_ops);
