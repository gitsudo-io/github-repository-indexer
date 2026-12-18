"""The SQL that writes a `PullRequestSnapshot` to the tables of the data model.

The job (through `PullRequestProjectionPostgresAdapter`) and the rebuild script
(`scripts/rebuild-tables.py`) both use it, so they write the same rows.
"""

from indexer.domain.event_fields import LabelSnapshot
from indexer.domain.pull_request_snapshot import PullRequestSnapshot

# The upsert has the same rule as the ones in `repository_sql.py`: a row changes only if the time
# of the event is not older than the time of the row. The row count is 0 when the event was older.
UPSERT_PULL_REQUEST = """
INSERT INTO pull_requests
    (id, repository_id, number, title, body, state, created_at, updated_at, draft, author_login,
     merged_at, closed_at, base_ref, head_ref, html_url)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    repository_id = EXCLUDED.repository_id,
    number = EXCLUDED.number,
    title = EXCLUDED.title,
    body = EXCLUDED.body,
    state = EXCLUDED.state,
    created_at = EXCLUDED.created_at,
    updated_at = EXCLUDED.updated_at,
    draft = EXCLUDED.draft,
    author_login = EXCLUDED.author_login,
    merged_at = EXCLUDED.merged_at,
    closed_at = EXCLUDED.closed_at,
    base_ref = EXCLUDED.base_ref,
    head_ref = EXCLUDED.head_ref,
    html_url = EXCLUDED.html_url
WHERE EXCLUDED.updated_at >= pull_requests.updated_at
"""

# The labels of a pull request are replaced as a whole: the event has the full list. Do this
# only when the pull request upsert changed its row (the event is not older).
DELETE_PULL_REQUEST_LABELS = "DELETE FROM pull_request_labels WHERE pull_request_id = %s"

INSERT_PULL_REQUEST_LABEL = """
INSERT INTO pull_request_labels (pull_request_id, label_id) VALUES (%s, %s)
ON CONFLICT DO NOTHING
"""


# The sorted IDs of the labels of a pull request `p`: the value of `item_embeddings.label_ids`.
PULL_REQUEST_LABEL_IDS = """coalesce((SELECT array_agg(pl.label_id ORDER BY pl.label_id)
                 FROM pull_request_labels pl WHERE pl.pull_request_id = p.id), '{}')"""

# `item_embeddings` has the repository, the state and the labels of the item, so that a filtered
# search reads one table (ADR 0018). This statement copies them from the tables of the pull
# request, after the pull request and its labels are written. It runs when the upsert changed the
# row, so an event that is not newer cannot undo a newer state. It changes a row only if a value
# is different, so an event that changes the title only writes nothing. A pull request that is not
# embedded yet has no row, and nothing changes.
SYNC_PULL_REQUEST_EMBEDDING = f"""
UPDATE item_embeddings e
SET repository_id = n.repository_id, state = n.state, label_ids = n.label_ids
FROM (
    SELECT p.id, p.repository_id, p.state, {PULL_REQUEST_LABEL_IDS} AS label_ids
    FROM pull_requests p
    WHERE p.id = %s
) n
WHERE e.kind = 'pull_request' AND e.id = n.id
  AND (e.repository_id, e.state, e.label_ids)
      IS DISTINCT FROM (n.repository_id, n.state, n.label_ids)
"""


def pull_request_label_params(snapshot: PullRequestSnapshot, label: LabelSnapshot) -> tuple:
    return (snapshot.pull_request_id, label.id)


def pull_request_params(snapshot: PullRequestSnapshot) -> tuple:
    return (
        snapshot.pull_request_id,
        snapshot.repository_id,
        snapshot.number,
        snapshot.title,
        snapshot.body,
        snapshot.state,
        snapshot.created_at,
        snapshot.updated_at,
        snapshot.draft,
        snapshot.author_login,
        snapshot.merged_at,
        snapshot.closed_at,
        snapshot.base_ref,
        snapshot.head_ref,
        snapshot.html_url,
    )
