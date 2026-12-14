-- The pull requests of the repositories. This table is a projection of the events in
-- `webhook_events`: scripts/rebuild-tables.py can empty it and fill it again from them.
-- `id` is the numeric ID that GitHub gives to the pull request. `number` is the number that
-- people see (#8). It is only unique in one repository.
-- `created_at` and `updated_at` are the times from the pull request on GitHub. A projection
-- applies an event only if its `updated_at` is not older than the one in the row, so the order
-- in which the events arrive does not matter.

CREATE TABLE pull_requests (
    id            bigint PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES repositories (id),
    number        integer NOT NULL,
    title         text NOT NULL,
    body          text,   -- GitHub allows no body
    state         text NOT NULL CHECK (state IN ('open', 'closed')),
    created_at    timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL,
    UNIQUE (repository_id, number)
);
