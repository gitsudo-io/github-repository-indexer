-- Related pull requests: the list of the pull requests that are most like a pull request. It is
-- computed in the background (the job kind `related`) when the title or the body of a pull
-- request changes, and the route /find-related serves it for a default request.
--
-- The header is on `pull_request_search`, the table that already has the derived data of each
-- pull request. It is not on `pull_requests`: a rebuild of that table (scripts/rebuild-tables.py)
-- deletes all its rows, and a related list is slow to compute (a reranker reads each candidate).
-- `related_content_hash` is the SHA-256 of the title and the body that the list was computed
-- from (the same text as `content_hash`). NULL means "not computed". A hash and no item rows
-- means "computed, and nothing is related".
--
-- The items have only IDs and scores. The title and the state of a related pull request change
-- after the list is computed, so the route reads them from `pull_requests` each time.
--
-- Like `pull_request_search`, this is a projection: we can delete it and compute it again with
-- scripts/compute-related.py. A rebuild of `pull_request_search` (index-pull-requests.py
-- --rebuild) deletes the rows, and so the items too (CASCADE): new embeddings need new lists.

ALTER TABLE pull_request_search
    ADD COLUMN related_content_hash text,
    ADD COLUMN related_computed_at  timestamptz;

CREATE TABLE pull_request_related_items (
    pull_request_id         bigint NOT NULL
        REFERENCES pull_request_search (pull_request_id) ON DELETE CASCADE,
    rank                    integer NOT NULL,  -- 1 is the best
    related_pull_request_id bigint NOT NULL
        REFERENCES pull_requests (id) ON DELETE CASCADE,
    score                   double precision NOT NULL,  -- the score of the search
    rerank_score            double precision,           -- the score of the reranker (0 to 1)
    PRIMARY KEY (pull_request_id, rank)
);
