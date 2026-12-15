-- The queue of jobs that the worker runs.
--
-- The webhook saves each `pull_request` event in `webhook_events` and one job in this table, in
-- one transaction. The worker does the projection and the indexing of the job. The database
-- decides which job runs, and when: see the claim rules in the `JobQueue` port.
--
-- `key` is the ID of the pull request. Jobs with the same key never run at the same time.
-- `delivery_id` is the event of the job. It is not a foreign key: a job does not need to
-- belong to a stored event (for example, a job that a script adds).
-- `status` is `pending`, `running`, `done` or `failed`. `attempts` counts the claims. A job that
-- is `running` after `lease_until` is the job of a worker that crashed, and it can be claimed
-- again. `run_after` is the earliest time a job can be claimed (a retry waits here).

CREATE TABLE jobs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    key         bigint NOT NULL,
    delivery_id text NOT NULL,
    status      text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'done', 'failed')),
    attempts    integer NOT NULL DEFAULT 0,
    run_after   timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Only the open jobs are searched. Jobs that are done or failed stay in the table.
CREATE INDEX jobs_open_idx ON jobs (key, id) WHERE status IN ('pending', 'running');
