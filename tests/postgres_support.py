"""Helpers for the tests that need the compose Postgres (`podman compose up -d`)."""

import os
import uuid
from collections.abc import Generator
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

LOCAL_URL = os.environ.get(
    "INDEXER_TEST_DATABASE_URL", "postgresql://indexer:indexer@127.0.0.1:5432/indexer"
)


def postgres_is_up() -> bool:
    try:
        psycopg.connect(LOCAL_URL, connect_timeout=2).close()
    except psycopg.Error:
        return False
    return True


needs_postgres = pytest.mark.skipif(not postgres_is_up(), reason="Postgres is not running")


@contextmanager
def fresh_database() -> Generator[str]:
    """Make an empty database, give its URL, and drop it at the end."""
    name = f"test_{uuid.uuid4().hex}"
    with psycopg.connect(LOCAL_URL, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(LOCAL_URL, dbname=name)
    finally:
        with psycopg.connect(LOCAL_URL, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
