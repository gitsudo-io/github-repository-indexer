-- The pull requests of the repositories. This table is a projection of the events in
-- `webhook_events`: scripts/rebuild-tables.py can empty it and fill it again from them.
-- `id` is the numeric ID that GitHub gives to the pull request. `number` is the number that
-- people see (#8). It is only unique in one repository.
-- `created_at` and `updated_at` are the times from the pull request on GitHub. A projection
-- applies an event only if its `updated_at` is not older than the one in the row, so the order
-- in which the events arrive does not matter.

CREATE TABLE pull_requests (
    id            bigint PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES repositories (id) DEFERRABLE INITIALLY IMMEDIATE,
    number        integer NOT NULL,
    title         text NOT NULL,
    body          text,   -- GitHub allows no body
    state         text NOT NULL CHECK (state IN ('open', 'closed')),
    created_at    timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL,
    draft         boolean NOT NULL DEFAULT false,   -- a draft pull request is not ready for review
    author_login  text,          -- the login of the author; GitHub can send no user for a deleted account
    merged_at     timestamptz,   -- NULL if the pull request is not merged
    closed_at     timestamptz,   -- NULL if the pull request is open
    base_ref      text,          -- the branch that the pull request merges into
    head_ref      text,          -- the branch that has the changes
    html_url      text,          -- the address of the pull request on github.com
    UNIQUE (repository_id, number)
);

-- The labels of the pull requests: a many-to-many association. A pull request has many labels,
-- and a label is on many pull requests. The projection of a pull request replaces its rows here
-- with the `labels` list of the event. The primary key finds the labels of a pull request. The
-- index finds the pull requests of a label.
-- The checks of the foreign keys can wait until the end of a transaction (DEFERRABLE), for the
-- rebuild of a table alone (see 0002).
CREATE TABLE pull_request_labels (
    pull_request_id bigint NOT NULL REFERENCES pull_requests (id) DEFERRABLE INITIALLY IMMEDIATE,
    label_id        bigint NOT NULL REFERENCES labels (id) DEFERRABLE INITIALLY IMMEDIATE,
    PRIMARY KEY (pull_request_id, label_id)
);

CREATE INDEX pull_request_labels_label_id_idx ON pull_request_labels (label_id);
