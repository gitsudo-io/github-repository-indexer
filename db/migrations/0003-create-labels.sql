-- The labels of the repositories. A label belongs to one repository, and a repository can have
-- many labels. `id` is the numeric ID that GitHub gives to the label. `name` is unique in one
-- repository. `color` is the six hexadecimal digits of GitHub, without the `#`.
-- The first projection will fill this table only from the `labels` list of the `pull_request`
-- events. Each of these events has the full list, and the `updated_at` of the pull request
-- guards it, so the order of arrival does not matter. The events of the type `label` have no
-- time of their own: they are saved, but nothing projects them yet. For this reason this table
-- has no `updated_at`.

CREATE TABLE labels (
    id            bigint PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES repositories (id),
    name          text NOT NULL,
    color         text NOT NULL,
    description   text,   -- GitHub allows no description
    UNIQUE (repository_id, name)
);
