-- Links between issues and pull requests: `closes` (a pull request closes an issue) and
-- `relates_to` (two issues).
--
-- A link uses numbers, not IDs: the source is a repository and a number, and the target is
-- `owner/name` (in lower case) and a number. So the two items can arrive in any order, and a
-- link to an item that we do not have is kept. The IDs are found when the links are read. For
-- the same reason there is no foreign key.
--
-- `origin` is `body` (a closing keyword in the body of a pull request) or `github` (a link that
-- GitHub records). `removed` keeps a removed link, so that an older event cannot add it again.
--
-- This table is a projection of the events. `scripts/rebuild-tables.py --table links` makes it
-- again.

CREATE TABLE item_links (
    repository_id     bigint NOT NULL,
    number            integer NOT NULL,
    type              text NOT NULL CHECK (type IN ('closes', 'relates_to')),
    target_repository text NOT NULL,
    target_number     integer NOT NULL,
    origin            text NOT NULL CHECK (origin IN ('body', 'github')),
    updated_at        timestamptz NOT NULL,
    removed           boolean NOT NULL DEFAULT false,
    PRIMARY KEY (repository_id, number, type, target_repository, target_number, origin)
);

CREATE INDEX item_links_target_idx ON item_links (target_repository, target_number);
