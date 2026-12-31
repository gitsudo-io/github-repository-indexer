"""`BackfillQueue` adapter that keeps the jobs in the `backfill_jobs` table of Postgres."""

from dataclasses import asdict
from datetime import timedelta
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from indexer.domain.backfill_job import BackfillJob, BackfillProgress, BackfillRequest
from indexer.domain.job import MAX_ATTEMPTS, MAX_DELAY

CLAIM_LOCK = 7_000_007
"""The key of the advisory lock that makes the claims run one at a time."""

RETRY_DELAY = timedelta(minutes=1)

INSERT = """
INSERT INTO backfill_jobs (owner, name, issues, pull_requests, since, item_limit)
VALUES (%(owner)s, %(name)s, %(issues)s, %(pull_requests)s, %(since)s, %(item_limit)s)
ON CONFLICT (lower(owner), lower(name), issues, pull_requests, since, item_limit)
    WHERE status IN ('pending', 'running')
    DO NOTHING
RETURNING id
"""

FIND = """
SELECT id FROM backfill_jobs
WHERE status IN ('pending', 'running')
  AND lower(owner) = lower(%(owner)s) AND lower(name) = lower(%(name)s)
  AND issues = %(issues)s AND pull_requests = %(pull_requests)s
  AND since IS NOT DISTINCT FROM %(since)s AND item_limit IS NOT DISTINCT FROM %(item_limit)s
"""

# A lease that ended is a failure of its worker.
EXPIRE = """
UPDATE backfill_jobs SET
    status = CASE WHEN failures + 1 >= %s THEN 'failed' ELSE 'pending' END,
    failures = failures + 1,
    last_error = 'the lease ended',
    lease_until = NULL
WHERE status = 'running' AND lease_until <= now()
"""

CLAIM = """
UPDATE backfill_jobs SET status = 'running', claim = claim + 1, lease_until = now() + %s
WHERE id = (
    SELECT j.id FROM backfill_jobs j
    WHERE j.status = 'pending' AND j.run_after <= now()
      AND NOT EXISTS (
          SELECT 1 FROM backfill_jobs r
          WHERE r.status = 'running'
            AND lower(r.owner) = lower(j.owner) AND lower(r.name) = lower(j.name)
      )
    ORDER BY j.id LIMIT 1
)
RETURNING *
"""

CLAIMED = " WHERE id = %(id)s AND claim = %(claim)s AND status = 'running'"

SAVE = (
    """
UPDATE backfill_jobs SET progress_kind = %(kind)s, progress_cursor = %(cursor)s,
    progress_queued = %(queued)s, failures = 0, lease_until = now() + %(lease)s
"""
    + CLAIMED
)

COMPLETE = "DELETE FROM backfill_jobs" + CLAIMED

RELEASE = (
    """
UPDATE backfill_jobs SET
    status = CASE WHEN %(permanent)s OR failures + 1 >= %(max_attempts)s
                  THEN 'failed' ELSE 'pending' END,
    failures = failures + 1,
    run_after = now() + least(%(delay)s * power(2, failures), %(max_delay)s),
    lease_until = NULL,
    last_error = %(error)s
"""
    + CLAIMED
)

GIVE_BACK = (
    "UPDATE backfill_jobs SET status = 'pending', run_after = now(), lease_until = NULL" + CLAIMED
)


class BackfillQueuePostgresAdapter:
    """A queue in Postgres. Safe for many processes."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def add(self, request: BackfillRequest) -> tuple[int, bool]:
        params = asdict(request)
        async with self._pool.connection() as connection:
            row = await (await connection.execute(INSERT, params)).fetchone()
            if row is not None:
                return row[0], True
            row = await (await connection.execute(FIND, params)).fetchone()
        assert row is not None
        return row[0], False

    async def claim(self, lease: timedelta) -> BackfillJob | None:
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(%s)", (CLAIM_LOCK,))
            await connection.execute(EXPIRE, (MAX_ATTEMPTS,))
            cursor = connection.cursor(row_factory=dict_row)
            row = await (await cursor.execute(CLAIM, (lease,))).fetchone()
        return None if row is None else _job(row)

    async def save_progress(
        self, job: BackfillJob, progress: BackfillProgress, lease: timedelta
    ) -> bool:
        params = _claimed(job) | {
            "kind": progress.name,
            "cursor": progress.cursor,
            "queued": progress.queued,
            "lease": lease,
        }
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SAVE, params)
            return cursor.rowcount == 1

    async def complete(self, job: BackfillJob) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(COMPLETE, _claimed(job))

    async def release(self, job: BackfillJob, error: str, *, permanent: bool = False) -> None:
        params = _claimed(job) | {
            "permanent": permanent,
            "max_attempts": MAX_ATTEMPTS,
            "delay": RETRY_DELAY,
            "max_delay": MAX_DELAY,
            "error": error,
        }
        async with self._pool.connection() as connection:
            await connection.execute(RELEASE, params)

    async def give_back(self, job: BackfillJob) -> None:
        async with self._pool.connection() as connection:
            await connection.execute(GIVE_BACK, _claimed(job))


def _claimed(job: BackfillJob) -> dict[str, Any]:
    return {"id": job.id, "claim": job.claim}


def _job(row: dict[str, Any]) -> BackfillJob:
    request = BackfillRequest(
        row["owner"],
        row["name"],
        row["issues"],
        row["pull_requests"],
        row["since"],
        row["item_limit"],
    )
    progress = BackfillProgress(
        row["progress_kind"], row["progress_cursor"], row["progress_queued"]
    )
    return BackfillJob(row["id"], request, progress, row["claim"], row["failures"])
