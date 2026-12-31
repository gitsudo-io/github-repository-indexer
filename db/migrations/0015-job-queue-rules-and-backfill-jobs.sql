-- Rules of the job queue (ADR 0020), and the queue of backfill jobs.
--
-- `jobs`: a done job is now deleted, so only pending, running and failed rows are added. Old
-- `done` rows stay. A failed try keeps its error in `last_error`. Two pending jobs that are
-- identical (kind, key, delivery and payload) are one job.

ALTER TABLE jobs ADD COLUMN last_error text;

DELETE FROM jobs a USING jobs b
WHERE a.status = 'pending' AND b.status = 'pending' AND a.id > b.id
  AND a.kind = b.kind AND a.key = b.key
  AND a.delivery_id IS NOT DISTINCT FROM b.delivery_id
  AND a.payload IS NOT DISTINCT FROM b.payload;

CREATE UNIQUE INDEX jobs_pending_once_idx ON jobs (kind, key, delivery_id, payload)
    NULLS NOT DISTINCT WHERE status = 'pending';

-- A backfill job reads the issues and pull requests of one repository, page by page, and queues
-- each one (a synthetic event and a row in `jobs`). The row is the run: its progress is on it.
-- `progress_kind` and `progress_cursor` say which page to read next (a NULL cursor is the first
-- page). `claim` counts the claims, so that a worker with an old claim cannot change the row.
-- `failures` counts the failed tries since the last saved page. A done job is deleted.

CREATE TABLE backfill_jobs (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner           text NOT NULL,
    name            text NOT NULL,
    issues          boolean NOT NULL,
    pull_requests   boolean NOT NULL,
    since           timestamptz,
    item_limit      integer CHECK (item_limit > 0),  -- of each kind
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'running', 'failed')),
    claim           integer NOT NULL DEFAULT 0,
    failures        integer NOT NULL DEFAULT 0,
    last_error      text,
    run_after       timestamptz NOT NULL DEFAULT now(),
    lease_until     timestamptz,
    progress_kind   text CHECK (progress_kind IN ('issues', 'pulls')),
    progress_cursor text,
    progress_queued integer NOT NULL DEFAULT 0,  -- of the kind in progress
    created_at      timestamptz NOT NULL DEFAULT now(),
    CHECK (issues OR pull_requests)
);

CREATE UNIQUE INDEX backfill_jobs_open_once_idx
    ON backfill_jobs (lower(owner), lower(name), issues, pull_requests, since, item_limit)
    NULLS NOT DISTINCT WHERE status IN ('pending', 'running');
