"""A readiness check for Postgres."""

from psycopg_pool import AsyncConnectionPool


class PostgresReadinessCheck:
    """A `ReadinessCheck` that runs `SELECT 1` on a connection from the pool.

    It returns False when Postgres is not reachable. It does not wait longer than `timeout`
    seconds, so `/readyz` answers fast when Postgres is down.
    """

    def __init__(self, pool: AsyncConnectionPool, timeout: float = 2.0) -> None:
        self._pool = pool
        self._timeout = timeout

    async def __call__(self) -> bool:
        try:
            async with self._pool.connection(timeout=self._timeout) as connection:
                await connection.execute("SELECT 1")
        except Exception:
            return False
        return True
