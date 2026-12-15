"""Tests of the delivery store and its reader with a fresh database (needs the compose Postgres)."""

import asyncio
from collections.abc import Generator

import pytest
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryReaderPostgresAdapter,
    DeliveryStorePostgresAdapter,
)
from indexer.domain.delivery import Delivery

pytestmark = needs_postgres


@pytest.fixture
def url() -> Generator[str]:
    with fresh_database() as database_url:
        apply_migrations(database_url)
        yield database_url


def test_a_saved_delivery_is_read_back_with_its_headers_and_exact_body(url: str) -> None:
    body = b'{"action": "opened",  "x": 1}\n'  # the spaces and the newline must stay
    headers = {
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "d-1",
        "X-GitHub-Hook-Installation-Target-ID": "10",
    }

    async def run() -> tuple[Delivery | None, Delivery | None]:
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
        async with pool:
            await pool.open()
            await DeliveryStorePostgresAdapter(pool).save(Delivery(headers=headers, body=body))
            reader = DeliveryReaderPostgresAdapter(pool)
            return await reader.get("d-1"), await reader.get("unknown")

    found, missing = asyncio.run(run())

    assert found is not None
    assert found.body == body
    assert found.delivery_id == "d-1"
    assert found.event == "pull_request"
    assert found.target_id == "10"
    assert missing is None
