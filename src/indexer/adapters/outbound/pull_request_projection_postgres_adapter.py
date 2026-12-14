"""`PullRequestProjection` adapter that writes to Postgres."""

from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.pull_request_sql import (
    UPSERT_OWNER,
    UPSERT_PULL_REQUEST,
    UPSERT_REPOSITORY,
    owner_params,
    pull_request_params,
    repository_params,
)
from indexer.domain.pull_request_snapshot import PullRequestSnapshot


class PullRequestProjectionPostgresAdapter:
    """Writes the owner, the repository and the pull request of a snapshot, in one transaction.

    Each of the three upserts changes its row only if the time of the snapshot is not older than
    the time of the row (see `pull_request_sql.py`). So the result does not depend on the order
    of the events, even when two events arrive at the same time, and an old event cannot undo a
    newer rename of a repository that other pull requests share. A rebuild
    (`scripts/rebuild-tables.py`) uses the same SQL and gives the same rows.

    `apply` returns False when the pull request in the table is newer than the snapshot.
    """

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def apply(self, snapshot: PullRequestSnapshot) -> bool:
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute(UPSERT_OWNER, owner_params(snapshot))
            await connection.execute(UPSERT_REPOSITORY, repository_params(snapshot))
            cursor = await connection.execute(UPSERT_PULL_REQUEST, pull_request_params(snapshot))
            return cursor.rowcount > 0
