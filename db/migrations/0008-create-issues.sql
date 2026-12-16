-- The issues of the repositories. Like `pull_requests`, this table is a projection of the events
-- in `webhook_events` (the `issues` events): scripts/rebuild-tables.py can empty it and fill it
-- again from them. An issue is not a pull request, so it has its own tables, and nothing here
-- points to `pull_requests`.
--
-- `id` is the numeric ID that GitHub gives to the issue. It is not the ID of a pull request.
-- `number` is the number that people see (#8). An issue and a pull request of a repository share
-- one sequence of numbers, and GitHub never gives the same number to both. We do not check this
-- across the two tables: `UNIQUE (repository_id, number)` is only for the issues.
-- `state_reason` says why an issue was closed (`completed`, `not_planned`, `reopened`, or nothing).
-- It has no check: GitHub can add values.
-- `created_at` and `updated_at` are the times from the issue on GitHub. A projection applies an
-- event only if its `updated_at` is not older than the one in the row, so the order in which the
-- events arrive does not matter.

CREATE TABLE issues (
    id            bigint PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES repositories (id) DEFERRABLE INITIALLY IMMEDIATE,
    number        integer NOT NULL,
    title         text NOT NULL,
    body          text,   -- GitHub allows no body
    state         text NOT NULL CHECK (state IN ('open', 'closed')),
    state_reason  text,
    created_at    timestamptz NOT NULL,
    updated_at    timestamptz NOT NULL,
    author_login  text,          -- the login of the author; GitHub can send no user for a deleted account
    closed_at     timestamptz,   -- NULL if the issue is open
    html_url      text,          -- the address of the issue on github.com
    UNIQUE (repository_id, number)
);

-- The labels of the issues: a many-to-many association, like `pull_request_labels`. The labels
-- are the rows of the table `labels` that pull requests use too. The projection of an issue
-- replaces its rows here with the `labels` list of the event.
CREATE TABLE issue_labels (
    issue_id bigint NOT NULL REFERENCES issues (id) DEFERRABLE INITIALLY IMMEDIATE,
    label_id bigint NOT NULL REFERENCES labels (id) DEFERRABLE INITIALLY IMMEDIATE,
    PRIMARY KEY (issue_id, label_id)
);

CREATE INDEX issue_labels_label_id_idx ON issue_labels (label_id);
