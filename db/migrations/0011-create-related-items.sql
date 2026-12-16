-- Related items: the list of the issues and pull requests that are most like an issue or a pull
-- request. It replaces `pull_request_related_items` (migration 0007), which can name pull
-- requests only.
--
-- A source and a target are (`kind`, `id`). The target can be of either kind, so there is no
-- foreign key. The route reads the target from `items_index`, so a deleted item drops out.
--
-- The header (`related_content_hash`, `related_computed_at`) stays on the search table of each
-- kind. The old lists of the pull requests hold pull requests only, so their headers are cleared:
-- `scripts/compute-related.py` computes them again. The old table is not used any more. We keep
-- it, so that older code still runs against this database. A later migration can drop it.

CREATE TABLE related_items (
    source_kind  text NOT NULL CHECK (source_kind IN ('pull_request', 'issue')),
    source_id    bigint NOT NULL,
    rank         integer NOT NULL,  -- 1 is the best
    related_kind text NOT NULL CHECK (related_kind IN ('pull_request', 'issue')),
    related_id   bigint NOT NULL,
    score        double precision NOT NULL,  -- the score of the search
    rerank_score double precision,           -- the score of the reranker (0 to 1)
    PRIMARY KEY (source_kind, source_id, rank)
);

ALTER TABLE issue_search
    ADD COLUMN related_content_hash text,
    ADD COLUMN related_computed_at  timestamptz;

UPDATE pull_request_search SET related_content_hash = NULL, related_computed_at = NULL;
