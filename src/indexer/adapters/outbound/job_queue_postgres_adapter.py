"""`JobQueue` adapter that keeps the jobs in the `jobs` table of Postgres."""

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from indexer.domain.job import MAX_ATTEMPTS, MAX_DELAY, Job

CLAIM_LOCK = 7_000_006
"""The key of the advisory lock that makes the claims one at a time (see `claim`)."""

INSERT_JOB = """
INSERT INTO jobs (kind, key, delivery_id, payload) VALUES (%s, %s, %s, %s)
ON CONFLICT (kind, key, delivery_id, payload) WHERE status = 'pending'
    DO UPDATE SET run_after = now()
RETURNING id
"""

FAIL_EXHAUSTED = """
UPDATE jobs SET status = 'failed', lease_until = NULL,
    last_error = coalesce(last_error, 'the lease ended on the last attempt')
WHERE status = 'running' AND lease_until <= now() AND attempts >= %s
"""

CLAIM = """
WITH busy AS (
    SELECT DISTINCT kind, key FROM jobs WHERE status = 'running' AND lease_until > now()
), ready AS (
    SELECT id, kind, key FROM jobs
    WHERE (status = 'pending' AND run_after <= now())
       OR (status = 'running' AND lease_until <= now())
), chosen AS (
    SELECT kind, key FROM ready
    WHERE (kind, key) NOT IN (SELECT kind, key FROM busy)
    GROUP BY kind, key ORDER BY min(id) LIMIT %s
)
UPDATE jobs SET status = 'running', attempts = attempts + 1, lease_until = now() + %s
WHERE id IN (SELECT id FROM ready WHERE (kind, key) IN (SELECT kind, key FROM chosen))
RETURNING id, kind, key, delivery_id, payload, attempts
"""

# A job is named by its ID and its attempt: a worker with an old claim changes nothing.
CLAIMED = """
(jobs.id, jobs.attempts) IN (SELECT * FROM unnest(%(ids)s::bigint[], %(attempts)s::integer[]))
AND jobs.status = 'running'
"""

COMPLETE = "DELETE FROM jobs WHERE " + CLAIMED

# An identical pending job does the work of the released one.
DROP_REPLACED = (
    "DELETE FROM jobs WHERE "
    + CLAIMED
    + """
AND EXISTS (
    SELECT 1 FROM jobs p
    WHERE p.status = 'pending' AND p.kind = jobs.kind AND p.key = jobs.key
      AND p.delivery_id IS NOT DISTINCT FROM jobs.delivery_id
      AND p.payload IS NOT DISTINCT FROM jobs.payload
)
"""
)

# The delay doubles with each attempt, up to `MAX_DELAY`.
RELEASE = (
    """
UPDATE jobs SET
    status = CASE WHEN attempts >= %(max_attempts)s THEN 'failed' ELSE 'pending' END,
    run_after = now() + least(%(delay)s * power(2, attempts - 1), %(max_delay)s),
    lease_until = NULL,
    last_error = %(error)s
WHERE """
    + CLAIMED
)


class JobQueuePostgresAdapter:
    """A queue in Postgres. Safe for many threads and many processes."""

    def __init__(self, pool: ConnectionPool, max_attempts: int = MAX_ATTEMPTS) -> None:
        self._pool = pool
        self._max_attempts = max_attempts

    def enqueue(
        self,
        kind: str,
        key: int,
        *,
        delivery_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> int:
        params = (kind, key, delivery_id, None if payload is None else Jsonb(dict(payload)))
        with self._pool.connection() as connection:
            row = connection.execute(INSERT_JOB, params).fetchone()
        assert row is not None
        return row[0]

    def claim(self, max_keys: int, lease: timedelta) -> list[Job]:
        """Take the jobs of up to `max_keys` keys.

        An advisory lock makes the claims run one at a time. `FOR UPDATE SKIP LOCKED` alone is
        not enough: two claims could each lock a different job of the same key, and both would
        take that key. A claim is short, so the lock costs little.
        """
        with self._pool.connection() as connection, connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (CLAIM_LOCK,))
            connection.execute(FAIL_EXHAUSTED, (self._max_attempts,))
            rows = connection.execute(CLAIM, (max_keys, lease)).fetchall()
        return sorted((Job(*row) for row in rows), key=lambda job: job.id)

    def complete(self, jobs: Sequence[Job]) -> None:
        with self._pool.connection() as connection:
            connection.execute(COMPLETE, _claimed(jobs))

    def release(self, jobs: Sequence[Job], delay: timedelta, error: str | None = None) -> None:
        with self._pool.connection() as connection:
            # One at a time: two identical jobs of one claim cannot both be pending.
            for job in jobs:
                params = _claimed([job]) | {
                    "max_attempts": self._max_attempts,
                    "delay": delay,
                    "max_delay": MAX_DELAY,
                    "error": error,
                }
                with connection.transaction():
                    connection.execute(DROP_REPLACED, params)
                    connection.execute(RELEASE, params)


def _claimed(jobs: Sequence[Job]) -> dict[str, Any]:
    return {"ids": [job.id for job in jobs], "attempts": [job.attempts for job in jobs]}
