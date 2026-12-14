"""FastAPI application factory."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from indexer import __version__
from indexer.adapters.outbound.delivery_store_filesystem_adapter import (
    DeliveryStoreFileSystemAdapter,
)
from indexer.config import Settings, get_settings
from indexer.health import ReadinessCheck
from indexer.health import router as health_router
from indexer.logs import configure_logging
from indexer.ports.delivery_store import DeliveryStore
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
    yield


def create_app(
    settings: Settings | None = None,
    readiness_checks: dict[str, ReadinessCheck] | None = None,
    delivery_store: DeliveryStore | None = None,
) -> FastAPI:
    """Build the application. This is the composition root: it picks the adapters.

    `delivery_store` is the adapter of the `DeliveryStore` port. The default saves the
    deliveries as files in `INDEXER_TMP_DIR`.

    `readiness_checks` maps a dependency name to an async check. `/readyz` runs them all.
    There are none yet; Postgres (and later Qdrant) checks come with the services.
    """
    app = FastAPI(title="GitHub repository indexer", version=__version__, lifespan=lifespan)
    app.state.settings = settings or get_settings()
    configure_logging(app.state.settings.log_level)
    app.state.delivery_store = delivery_store or DeliveryStoreFileSystemAdapter(
        app.state.settings.tmp_dir
    )
    app.state.readiness_checks = dict(readiness_checks or {})
    app.include_router(health_router)
    app.include_router(webhooks_router)
    return app


app = create_app()
