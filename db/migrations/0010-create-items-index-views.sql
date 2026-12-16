-- Two views that show the pull requests and the issues as one set of items.
--
-- `items_index` has one row for each pull request and each issue, with its search data. The key
-- of an item is (`kind`, `id`): `kind` is `pull_request` or `issue`, and the two kinds have
-- separate ID spaces, so `id` alone is not unique. The `number` is unique in a repository,
-- because GitHub gives pull requests and issues one sequence of numbers.
-- An item that is not indexed yet is in the view too, with a NULL `embedding`.
-- The columns that only one kind has (`draft`, `merged_at`, `state_reason` and so on) are not
-- in the view.
--
-- `item_labels` links an item, by (`kind`, `id`), to its labels in `labels`.
--
-- A view keeps no data. The tables stay the source.

CREATE VIEW items_index AS
WITH items AS (
    SELECT 'pull_request' AS kind, p.id, p.repository_id, p.number, p.title, p.body,
           p.state, p.updated_at, p.tsv, s.content_hash, s.embedding, s.indexed_at
    FROM pull_requests p
    LEFT JOIN pull_request_search s ON s.pull_request_id = p.id

    UNION ALL

    SELECT 'issue', i.id, i.repository_id, i.number, i.title, i.body,
           i.state, i.updated_at, i.tsv, s.content_hash, s.embedding, s.indexed_at
    FROM issues i
    LEFT JOIN issue_search s ON s.issue_id = i.id
)
SELECT items.*, o.name || '/' || r.name AS repository
FROM items
JOIN repositories r ON r.id = items.repository_id
JOIN repository_owners o ON o.id = r.owner_id;

CREATE VIEW item_labels AS
SELECT 'pull_request' AS kind, pull_request_id AS id, label_id FROM pull_request_labels
UNION ALL
SELECT 'issue', issue_id, label_id FROM issue_labels;
