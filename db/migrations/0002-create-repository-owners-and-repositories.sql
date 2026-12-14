-- The owners of repositories on GitHub, and their repositories.
-- The `id` columns are the numeric IDs that GitHub gives. They do not change when an owner or
-- a repository is renamed, so they are the keys.

CREATE TABLE repository_owners (
    id   bigint PRIMARY KEY,
    name text NOT NULL,   -- the login, for example "gitsudo-io"
    type text NOT NULL    -- GitHub's owner type: "User", "Organization", ...
);

CREATE TABLE repositories (
    id          bigint PRIMARY KEY,
    owner_id    bigint NOT NULL REFERENCES repository_owners (id),
    name        text NOT NULL,   -- the short name, for example "github-repository-indexer"
    description text,            -- GitHub allows no description
    visibility  text NOT NULL CHECK (visibility IN ('public', 'private', 'internal'))
);

CREATE INDEX repositories_owner_name_idx ON repositories (owner_id, name);
