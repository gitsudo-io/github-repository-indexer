"""`IssueProjection` adapter that writes to Postgres."""

from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.issue_sql import (
    DELETE_ISSUE_LABELS,
    INSERT_ISSUE_LABEL,
    SYNC_ISSUE_EMBEDDING,
    UPSERT_ISSUE,
    issue_label_params,
    issue_params,
)
from indexer.adapters.outbound.repository_sql import (
    UPSERT_LABEL,
    UPSERT_OWNER,
    UPSERT_REPOSITORY,
    label_params,
    owner_params,
    repository_params,
)
from indexer.domain.issue_snapshot import IssueSnapshot


class IssueProjectionPostgresAdapter:
    """Writes the owner, the repository, the labels and the issue of a snapshot.

    All the writes are in one transaction. Each upsert changes its row only if the time of the
    snapshot is not older than the time of the row (see `repository_sql.py` and `issue_sql.py`).
    The labels of the issue (`issue_labels`) are replaced by the list of the snapshot, but only
    when the issue itself was changed. So the result does not depend on the order of the events,
    and an old event cannot undo a newer rename of a repository that other issues share. A
    rebuild (`scripts/rebuild-tables.py`) uses the same SQL and gives the same rows.

    `apply` returns False when the issue in the table is newer than the snapshot.
    """

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def apply(self, snapshot: IssueSnapshot) -> bool:
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute(UPSERT_OWNER, owner_params(snapshot))
            await connection.execute(UPSERT_REPOSITORY, repository_params(snapshot))
            for label in snapshot.labels:
                await connection.execute(UPSERT_LABEL, label_params(snapshot, label))
            cursor = await connection.execute(UPSERT_ISSUE, issue_params(snapshot))
            if cursor.rowcount == 0:
                return False
            await connection.execute(DELETE_ISSUE_LABELS, (snapshot.issue_id,))
            for label in snapshot.labels:
                await connection.execute(INSERT_ISSUE_LABEL, issue_label_params(snapshot, label))
            await connection.execute(SYNC_ISSUE_EMBEDDING, (snapshot.issue_id,))
            return True
