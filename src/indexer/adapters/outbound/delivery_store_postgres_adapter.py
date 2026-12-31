"""`DeliveryStore` adapter that saves each delivery as a row in Postgres."""

import json

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from indexer.domain.delivery import Delivery

INSERT = """
INSERT INTO webhook_events (delivery_id, target_id, event, action, headers, body, payload)
VALUES (%s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (delivery_id) DO NOTHING
"""

INSERT_JOB = """
INSERT INTO jobs (kind, key, delivery_id) VALUES (%s, %s, %s)
ON CONFLICT (kind, key, delivery_id, payload) WHERE status = 'pending'
    DO UPDATE SET run_after = now()
"""


class DeliveryStorePostgresAdapter:
    """Saves a delivery to the table `webhook_events` (see `db/migrations`).

    The store is idempotent on the delivery ID (`X-GitHub-Delivery`). GitHub sends a
    redelivery with the same ID, and `save` keeps the first row and changes nothing. It
    returns the same location both times.
    """

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def save(self, delivery: Delivery) -> list[str]:
        async with self._pool.connection() as connection:
            await connection.execute(INSERT, event_params(delivery))
        return [f"postgres:webhook_events/{delivery.delivery_id}"]

    async def save_with_job(self, delivery: Delivery, kind: str, key: int) -> list[str]:
        """Save the event and a job for it in one transaction: both rows, or none."""
        async with self._pool.connection() as connection, connection.transaction():
            await connection.execute(INSERT, event_params(delivery))
            await connection.execute(INSERT_JOB, (kind, key, delivery.delivery_id))
        return [f"postgres:webhook_events/{delivery.delivery_id}", "postgres:jobs"]


SELECT = "SELECT headers, body, received_at FROM webhook_events WHERE delivery_id = %s"


class DeliveryReaderPostgresAdapter:
    """Reads a delivery from the table `webhook_events`: its headers and its exact body."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get(self, delivery_id: str) -> Delivery | None:
        async with self._pool.connection() as connection:
            cursor = await connection.execute(SELECT, (delivery_id,))
            row = await cursor.fetchone()
        if row is None:
            return None
        headers, body, received_at = row
        return Delivery(headers=headers, body=bytes(body), received_at=received_at)


def event_params(delivery: Delivery) -> tuple[object, ...]:
    payload = parse_payload(delivery.body)
    action = payload.get("action") if isinstance(payload, dict) else None
    return (
        delivery.delivery_id,
        delivery.target_id,
        delivery.event,
        action if isinstance(action, str) else None,
        Jsonb(dict(delivery.headers)),
        delivery.body,
        None if payload is None else Jsonb(payload),
    )


def parse_payload(body: bytes) -> object | None:
    """Return the body as JSON, or None when it is not JSON.

    Postgres `jsonb` cannot hold the character U+0000, so a body that has one is kept only
    in the `body` column.
    """
    if b"\\u0000" in body:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return None
