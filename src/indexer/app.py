"""FastAPI application factory."""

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
    app = FastAPI(title="GitHub repository indexer", version=__version__)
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
