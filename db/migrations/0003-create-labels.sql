-- The labels of the repositories. A label belongs to one repository, and a repository can have
-- many labels. `id` is the numeric ID that GitHub gives to the label. `color` is the six
-- hexadecimal digits of GitHub, without the `#`.
-- This table is a projection of the events in `webhook_events`: scripts/rebuild-tables.py can
-- empty it and fill it again from them. It is filled from the `labels` list of the
-- `pull_request` events. Each of these events has the full list. `updated_at` is the
-- `updated_at` of the pull request in the newest event that wrote the row. A projection applies
-- an event only if its time is not older than the one in the row, so the order of arrival does
-- not matter. The events of the type `label` have no time of their own: they are saved, but
-- nothing projects them yet.
-- `name` is not unique. When a label is deleted and made again with the same name, it has a new
-- ID, and the old row stays until a later stage deletes it. The index is for the search by name.

CREATE TABLE labels (
    id            bigint PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES repositories (id) DEFERRABLE INITIALLY IMMEDIATE,
    name          text NOT NULL,
    color         text NOT NULL,
    description   text,   -- GitHub allows no description
    updated_at    timestamptz NOT NULL
);

CREATE INDEX labels_repository_id_name_idx ON labels (repository_id, name);
