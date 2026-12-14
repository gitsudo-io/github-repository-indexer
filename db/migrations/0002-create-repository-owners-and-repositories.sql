-- The owners of repositories on GitHub, and their repositories.
-- The `id` columns are the numeric IDs that GitHub gives. They do not change when an owner or
-- a repository is renamed, so they are the keys.
-- These tables are projections of the events in `webhook_events`. `updated_at` is the time of
-- the newest event that wrote the row (the `updated_at` of the pull request in the event). A
-- projection applies an event only if its time is not older, so the order in which the events
-- arrive does not matter. Several pull requests share one repository, so the repository needs
-- its own time: the guard on the pull request is not enough.
-- The check of each foreign key can wait until the end of a transaction (DEFERRABLE). The
-- script scripts/rebuild-tables.py needs this: it can rebuild one table alone, and the check
-- then runs at the commit.

CREATE TABLE repository_owners (
    id   bigint PRIMARY KEY,
    name text NOT NULL,   -- the login, for example "gitsudo-io"
    type text NOT NULL,   -- GitHub's owner type: "User", "Organization", ...
    updated_at timestamptz NOT NULL
);

CREATE TABLE repositories (
    id          bigint PRIMARY KEY,
    owner_id    bigint NOT NULL REFERENCES repository_owners (id) DEFERRABLE INITIALLY IMMEDIATE,
    name        text NOT NULL,   -- the short name, for example "github-repository-indexer"
    description text,            -- GitHub allows no description
    visibility  text NOT NULL CHECK (visibility IN ('public', 'private', 'internal')),
    updated_at  timestamptz NOT NULL
);

CREATE INDEX repositories_owner_name_idx ON repositories (owner_id, name);
