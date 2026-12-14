"""FastAPI application factory."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from psycopg_pool import AsyncConnectionPool

from indexer import __version__
from indexer.adapters.outbound.delivery_store_filesystem_adapter import (
    DeliveryStoreFileSystemAdapter,
)
from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryStorePostgresAdapter,
)
from indexer.adapters.outbound.delivery_store_with_copies_adapter import (
    DeliveryStoreWithCopiesAdapter,
)
from indexer.adapters.outbound.postgres_readiness_check import PostgresReadinessCheck
from indexer.adapters.outbound.pull_request_projection_postgres_adapter import (
    PullRequestProjectionPostgresAdapter,
)
from indexer.config import Settings, get_settings
from indexer.health import ReadinessCheck
from indexer.health import router as health_router
from indexer.logs import configure_logging
from indexer.ports.delivery_store import DeliveryStore
from indexer.services.delivery_projector import DeliveryProjector
from indexer.webhooks import router as webhooks_router


class MissingWebhookSecretError(RuntimeError):
    """The webhook secret is not set (or empty), so the service must not start."""


def require_webhook_secret(settings: Settings) -> None:
    """Raise if `INDEXER_GITHUB_WEBHOOK_SECRET` is not set or is empty.

    An empty secret is the same as no secret: an empty key lets anyone sign a delivery.
    """
    secret = settings.github_webhook_secret
    if secret is None or not secret.get_secret_value():
        raise MissingWebhookSecretError(
            "INDEXER_GITHUB_WEBHOOK_SECRET is not set. "
            "Set it (see docs/development.md, section 6.1) and start the service again."
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Stop the start-up of the service when the settings are not valid."""
    require_webhook_secret(app.state.settings)
    pool: AsyncConnectionPool | None = app.state.database_pool
    if app.state.delivery_store is None:
        app.state.delivery_store = make_delivery_store(app.state.settings, pool)
    if app.state.projector is None and pool is not None:
        app.state.projector = DeliveryProjector(PullRequestProjectionPostgresAdapter(pool))
    if pool is not None:
        # Do not wait for Postgres: the service starts and `/readyz` shows the state.
        await pool.open()
    try:
        yield
    finally:
        if pool is not None:
            await pool.close()


def make_database_pool(settings: Settings) -> AsyncConnectionPool | None:
    """Make the shared connection pool, or None when `INDEXER_DATABASE_URL` is not set.

    The pool is closed here and opened in `lifespan`. The Postgres adapters share it.
    """
    if settings.database_url is None:
        return None
    return AsyncConnectionPool(settings.database_url.get_secret_value(), open=False)


class MissingDatabaseUrlError(RuntimeError):
    """The database URL is not set, so the service has nowhere to keep the deliveries."""


def make_delivery_store(settings: Settings, pool: AsyncConnectionPool | None) -> DeliveryStore:
    """Make the `DeliveryStore`: Postgres, and the files in `INDEXER_TMP_DIR` as an option.

    With `INDEXER_SAVE_DELIVERY_FILES=true`, each delivery is also saved as files. Postgres
    stays the main store.
    """
    if pool is None:
        raise MissingDatabaseUrlError(
            "INDEXER_DATABASE_URL is not set. "
            "Set it (see docs/development.md, section 8) and start the service again."
        )
    postgres = DeliveryStorePostgresAdapter(pool)
    if settings.save_delivery_files:
        return DeliveryStoreWithCopiesAdapter(
            postgres, [DeliveryStoreFileSystemAdapter(settings.tmp_dir)]
        )
    return postgres


def create_app(
    settings: Settings | None = None,
    readiness_checks: dict[str, ReadinessCheck] | None = None,
    delivery_store: DeliveryStore | None = None,
    projector: DeliveryProjector | None = None,
) -> FastAPI:
    """Build the application. This is the composition root: it picks the adapters.

    `delivery_store` is the adapter of the `DeliveryStore` port. The default is Postgres, and
    the service does not start without `INDEXER_DATABASE_URL`. With
    `INDEXER_SAVE_DELIVERY_FILES=true`, it also saves the files in `INDEXER_TMP_DIR`.

    `projector` updates the tables of the data model when a delivery arrives. The default uses
    Postgres (it needs the pool, so there is none without `INDEXER_DATABASE_URL`).

    `readiness_checks` maps a dependency name to an async check. `/readyz` runs them all.
    When `INDEXER_DATABASE_URL` is set, a `postgres` check is added. Qdrant comes later.
    """
    app = FastAPI(title="GitHub repository indexer", version=__version__, lifespan=lifespan)
    app.state.settings = settings or get_settings()
    configure_logging(app.state.settings.log_level)
    app.state.database_pool = make_database_pool(app.state.settings)
    app.state.delivery_store = delivery_store  # None: `lifespan` makes the default store
    app.state.projector = projector  # None: `lifespan` makes the default projector
    app.state.readiness_checks = dict(readiness_checks or {})
    if app.state.database_pool is not None:
        app.state.readiness_checks.setdefault(
            "postgres", PostgresReadinessCheck(app.state.database_pool)
        )
    app.include_router(health_router)
    app.include_router(webhooks_router)
    return app


app = create_app()
