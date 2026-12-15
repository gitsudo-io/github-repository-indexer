-- The queue of jobs that the worker runs.
--
-- The table is not only for pull requests. A job has a `kind` (what to do) and a `key` (the ID of
-- the thing it works on). The kind `pull_request` is the only one today: the webhook saves each
-- `pull_request` event in `webhook_events` and one job in this table, in one transaction, and the
-- worker does the projection and the indexing. The database decides which job runs, and when:
-- see the claim rules in the `JobQueue` port.
--
-- Jobs with the same `kind` and `key` never run at the same time. Jobs of different kinds do not
-- block each other, so the IDs of two kinds can never clash.
-- `delivery_id` is the event of the job, if it has one. It is not a foreign key: a job does not
-- need to belong to a stored event. `payload` has the data of a job that has no event.
-- `status` is `pending`, `running`, `done` or `failed`. `attempts` counts the claims. A job that
-- is `running` after `lease_until` is the job of a worker that crashed, and it can be claimed
-- again. `run_after` is the earliest time a job can be claimed (a retry waits here).

CREATE TABLE jobs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind        text NOT NULL,
    key         bigint NOT NULL,
    delivery_id text,
    payload     jsonb,
    status      text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'done', 'failed')),
    attempts    integer NOT NULL DEFAULT 0,
    run_after   timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Only the open jobs are searched. Jobs that are done or failed stay in the table.
CREATE INDEX jobs_open_idx ON jobs (kind, key, id) WHERE status IN ('pending', 'running');
