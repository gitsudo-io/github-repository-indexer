-- The pull requests of the repositories.
-- `id` is the numeric ID that GitHub gives to the pull request. `number` is the number that
-- people see (#8). It is only unique in one repository.

CREATE TABLE pull_requests (
    id            bigint PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES repositories (id),
    number        integer NOT NULL,
    title         text NOT NULL,
    body          text,   -- GitHub allows no body
    state         text NOT NULL CHECK (state IN ('open', 'closed')),
    UNIQUE (repository_id, number)
);
