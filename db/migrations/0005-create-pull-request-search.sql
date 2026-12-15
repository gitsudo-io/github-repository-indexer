-- The search data of the pull requests. This table is a projection of `pull_requests`, like
-- `pull_requests` is a projection of the events in `webhook_events`. So the chain is: events,
-- then `pull_requests`, then this table. We can delete this table and make it again from
-- `pull_requests` at any time: scripts/index-pull-requests.py --rebuild does it.
-- A rebuild of `pull_requests` (scripts/rebuild-tables.py) does not delete these rows. It writes
-- the same pull requests again, and the checks of the foreign key wait until the end of its
-- transaction. Embedding a text is slow, so the script (without --rebuild) embeds only the pull
-- requests that have no row, or whose title or body changed.
--
-- `title` and `body` are a copy of the text that was indexed. If they differ from the title and
-- the body of the pull request, the row is out of date. `content_hash` is the SHA-256 of the
-- search text (the title, a blank line, and the body).
-- `tsv` is for the lexical search. The title has the weight A and the body has the weight B,
-- so a word in the title ranks higher than the same word in the body. The database fills it.
-- `embedding` is for the semantic search. The model Qwen3-Embedding-0.6B makes 1024 numbers.
-- It is NULL until the text is embedded. The unit of the distance is cosine.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE pull_request_search (
    pull_request_id bigint PRIMARY KEY REFERENCES pull_requests (id) DEFERRABLE INITIALLY IMMEDIATE,
    title           text NOT NULL,
    body            text,
    content_hash    text NOT NULL,
    embedding       vector(1024),
    tsv             tsvector GENERATED ALWAYS AS (
                        setweight(to_tsvector('english', coalesce(title, '')), 'A')
                        || setweight(to_tsvector('english', coalesce(body, '')), 'B')
                    ) STORED,
    indexed_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX pull_request_search_tsv_idx ON pull_request_search USING gin (tsv);
CREATE INDEX pull_request_search_embedding_idx
    ON pull_request_search USING hnsw (embedding vector_cosine_ops);
