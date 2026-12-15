-- The ETags that GitHub gave for the pages of a list, so that the backfill can ask "has this
-- page changed?" (a conditional request with `If-None-Match`) and get `304 Not Modified` with no
-- body. A 304 does not count against the primary rate limit.
-- `url` is the full address of the page, with its query. `etag` is the tag of the last 200
-- answer. `next_url` is the `next` link of that answer: a 304 answer has no body, and we need
-- the link to go on to the next page. It is NULL for the last page.
-- This is a cache, not a source of truth. You can delete the rows at any time: the next backfill
-- then reads every page again (scripts/backfill-pull-requests.py --no-cache does the same).

CREATE TABLE github_etags (
    url        text PRIMARY KEY,
    etag       text NOT NULL,
    next_url   text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
