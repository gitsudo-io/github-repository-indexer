"""`PullRequestProjection` adapter that writes to Postgres."""

from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.link_sql import (
    DELETE_BODY_LINKS,
    INSERT_BODY_LINK,
    body_link_key,
    body_link_params,
)
from indexer.adapters.outbound.pull_request_sql import (
    DELETE_PULL_REQUEST_LABELS,
    INSERT_PULL_REQUEST_LABEL,
    SYNC_PULL_REQUEST_EMBEDDING,
    UPSERT_PULL_REQUEST,
    pull_request_label_params,
    pull_request_params,
)
from indexer.adapters.outbound.repository_sql import (
    UPSERT_LABEL,
    UPSERT_OWNER,
    UPSERT_REPOSITORY,
    label_params,
    owner_params,
    repository_params,
)
from indexer.domain.pull_request_snapshot import PullRequestSnapshot


class PullRequestProjectionPostgresAdapter:
    """Writes the owner, the repository, the labels and the pull request of a snapshot.

    All the writes are in one transaction. Each upsert changes its row only if the time of the
    snapshot is not older than the time of the row (see `pull_request_sql.py`). The labels of
    the pull request (`pull_request_labels`) are replaced by the list of the snapshot, but only
    when the pull request itself was changed. The same is true for the links that
    its body names (`item_links`). So the result does not depend on the order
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
            for label in snapshot.labels:
                await connection.execute(UPSERT_LABEL, label_params(snapshot, label))
            cursor = await connection.execute(UPSERT_PULL_REQUEST, pull_request_params(snapshot))
            if cursor.rowcount == 0:
                return False
            await connection.execute(DELETE_PULL_REQUEST_LABELS, (snapshot.pull_request_id,))
            for label in snapshot.labels:
                await connection.execute(
                    INSERT_PULL_REQUEST_LABEL, pull_request_label_params(snapshot, label)
                )
            await connection.execute(SYNC_PULL_REQUEST_EMBEDDING, (snapshot.pull_request_id,))
            await connection.execute(DELETE_BODY_LINKS, body_link_key(snapshot))
            for params in body_link_params(snapshot):
                await connection.execute(INSERT_BODY_LINK, params)
            return True
