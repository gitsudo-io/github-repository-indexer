"""The SQL that writes a `PullRequestSnapshot` to the tables of the data model.

The live projector (`PullRequestProjectionPostgresAdapter`) and the rebuild script
(`scripts/rebuild-tables.py`) both use it, so they write the same rows.
"""

from indexer.domain.pull_request_snapshot import PullRequestSnapshot

# Each upsert has the same rule: a row changes only if the time of the event is not older than
# the time of the row. Then the result does not depend on the order of the events, and no lock
# is needed. The row count is 0 when the event was older.
UPSERT_OWNER = """
INSERT INTO repository_owners (id, name, type, updated_at) VALUES (%s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    name = EXCLUDED.name,
    type = EXCLUDED.type,
    updated_at = EXCLUDED.updated_at
WHERE EXCLUDED.updated_at >= repository_owners.updated_at
"""

UPSERT_REPOSITORY = """
INSERT INTO repositories (id, owner_id, name, description, visibility, updated_at)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    owner_id = EXCLUDED.owner_id,
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    visibility = EXCLUDED.visibility,
    updated_at = EXCLUDED.updated_at
WHERE EXCLUDED.updated_at >= repositories.updated_at
"""

UPSERT_PULL_REQUEST = """
INSERT INTO pull_requests
    (id, repository_id, number, title, body, state, created_at, updated_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (id) DO UPDATE SET
    repository_id = EXCLUDED.repository_id,
    number = EXCLUDED.number,
    title = EXCLUDED.title,
    body = EXCLUDED.body,
    state = EXCLUDED.state,
    created_at = EXCLUDED.created_at,
    updated_at = EXCLUDED.updated_at
WHERE EXCLUDED.updated_at >= pull_requests.updated_at
"""


def owner_params(snapshot: PullRequestSnapshot) -> tuple:
    return (snapshot.owner_id, snapshot.owner_name, snapshot.owner_type, snapshot.updated_at)


def repository_params(snapshot: PullRequestSnapshot) -> tuple:
    return (
        snapshot.repository_id,
        snapshot.owner_id,
        snapshot.repository_name,
        snapshot.repository_description,
        snapshot.repository_visibility,
        snapshot.updated_at,
    )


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
    )
