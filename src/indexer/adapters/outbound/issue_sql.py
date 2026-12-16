"""The SQL that writes an `IssueSnapshot` to the tables of the data model.

The job (through `IssueProjectionPostgresAdapter`) and the rebuild script
(`scripts/rebuild-tables.py`) both use it, so they write the same rows. The owner, the
repository and the labels use the statements of `repository_sql.py`.
"""

from indexer.domain.event_fields import LabelSnapshot
from indexer.domain.issue_snapshot import IssueSnapshot

# The upsert has the same rule as the ones in `repository_sql.py`: a row changes only if the time
# of the event is not older than the time of the row. The row count is 0 when the event was older.
UPSERT_ISSUE = """
INSERT INTO issues
    (id, repository_id, number, title, body, state, state_reason, created_at, updated_at,
     author_login, closed_at, html_url)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    repository_id = EXCLUDED.repository_id,
    number = EXCLUDED.number,
    title = EXCLUDED.title,
    body = EXCLUDED.body,
    state = EXCLUDED.state,
    state_reason = EXCLUDED.state_reason,
    created_at = EXCLUDED.created_at,
    updated_at = EXCLUDED.updated_at,
    author_login = EXCLUDED.author_login,
    closed_at = EXCLUDED.closed_at,
    html_url = EXCLUDED.html_url
WHERE EXCLUDED.updated_at >= issues.updated_at
"""

# The labels of an issue are replaced as a whole: the event has the full list. Do this only when
# the issue upsert changed its row (the event is not older).
DELETE_ISSUE_LABELS = "DELETE FROM issue_labels WHERE issue_id = %s"

INSERT_ISSUE_LABEL = """
INSERT INTO issue_labels (issue_id, label_id) VALUES (%s, %s)
ON CONFLICT DO NOTHING
"""


def issue_label_params(snapshot: IssueSnapshot, label: LabelSnapshot) -> tuple:
    return (snapshot.issue_id, label.id)


def issue_params(snapshot: IssueSnapshot) -> tuple:
    return (
        snapshot.issue_id,
        snapshot.repository_id,
        snapshot.number,
        snapshot.title,
        snapshot.body,
        snapshot.state,
        snapshot.state_reason,
        snapshot.created_at,
        snapshot.updated_at,
        snapshot.author_login,
        snapshot.closed_at,
        snapshot.html_url,
    )
