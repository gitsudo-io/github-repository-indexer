"""FastAPI application factory."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import LiteralString

import psycopg
from fastapi import FastAPI
from psycopg_pool import AsyncConnectionPool, ConnectionPool

from indexer import __version__
from indexer.adapters.outbound.delivery_store_filesystem_adapter import (
    DeliveryStoreFileSystemAdapter,
)
from indexer.adapters.outbound.delivery_store_postgres_adapter import (
    DeliveryReaderPostgresAdapter,
    DeliveryStorePostgresAdapter,
)
from indexer.adapters.outbound.delivery_store_with_copies_adapter import (
    DeliveryStoreWithCopiesAdapter,
)
from indexer.adapters.outbound.issue_projection_postgres_adapter import (
    IssueProjectionPostgresAdapter,
)
from indexer.adapters.outbound.issue_search_index_postgres_adapter import (
    IssueSearchIndexPostgresAdapter,
)
from indexer.adapters.outbound.item_links_postgres_adapter import ItemLinksPostgresAdapter
from indexer.adapters.outbound.job_queue_postgres_adapter import JobQueuePostgresAdapter
from indexer.adapters.outbound.job_runner_pykka_adapter import JobRunnerPykkaAdapter
from indexer.adapters.outbound.link_projection_postgres_adapter import (
    LinkProjectionPostgresAdapter,
)
from indexer.adapters.outbound.models import make_embedder, make_reranker
from indexer.adapters.outbound.postgres_readiness_check import PostgresReadinessCheck
from indexer.adapters.outbound.pull_request_projection_postgres_adapter import (
    PullRequestProjectionPostgresAdapter,
)
from indexer.adapters.outbound.pull_request_search_index_postgres_adapter import (
    PullRequestSearchIndexPostgresAdapter,
)
from indexer.adapters.outbound.related_items_store_postgres_adapter import (
    RelatedItemsStorePostgresAdapter,
)
from indexer.adapters.outbound.reranker_qwen3_adapter import SEARCH_TASK
from indexer.adapters.outbound.search_backend_postgres_adapter import (
    SearchBackendPostgresAdapter,
)
from indexer.config import Settings, get_settings
from indexer.domain.job import (
    ISSUE_JOB,
    ISSUE_RELATED_JOB,
    LINKS_JOB,
    PULL_REQUEST_JOB,
    RELATED_JOB,
)
from indexer.domain.search import ItemKind
from indexer.find_related import router as find_related_router
from indexer.health import ReadinessCheck
from indexer.health import router as health_router
from indexer.logs import configure_logging, errors_to_file
from indexer.ports.delivery_store import DeliveryStore, DeliveryStoreWithJobs
from indexer.ports.embedder import Embedder
from indexer.ports.job_handler import JobHandlers
from indexer.ports.job_runner import JobRunner, JobRunnerSettings
from indexer.ports.reranker import Reranker
from indexer.search import router as search_router
from indexer.services.compute_related_items import ComputeRelatedItems
from indexer.services.find_related_items import FindRelatedItems
from indexer.services.process_issue_events import ProcessIssueEvents
from indexer.services.process_link_events import ProcessLinkEvents
from indexer.services.process_pull_request_events import ProcessPullRequestEvents
from indexer.services.reranking_search_backend import RerankingSearchBackend
from indexer.services.search_items import SearchItems
from indexer.webhooks import router as webhooks_router

logger = logging.getLogger("indexer.app")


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


class MissingVectorExtensionError(RuntimeError):
    """The `vector` extension (pgvector) is not available, installed or usable in Postgres."""


CONNECT_TIMEOUT_SECONDS = 3

AVAILABLE = "SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector')"
INSTALLED = "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
USABLE = "SELECT '[1,2,3]'::vector <=> '[1,2,4]'::vector"
"""A cosine distance of two vectors: it fails if the type or the operator does not work."""


async def require_vector_extension(url: str) -> None:
    """Raise if pgvector is not ready in Postgres. Search and indexing need it.

    It checks three things, in this order, so the error says what to do:

    1. **Available:** Postgres has the files of the extension. Stock Postgres does not. Use the
       image `pgvector/pgvector` (`docker-compose.yml`) or install pgvector.
    2. **Installed:** the database has the extension. Migration `0005` creates it, so run
       `scripts/migrate-db.py`. A database that is not migrated yet does not pass.
    3. **Usable:** a query with the `vector` type and the cosine operator works.

    If Postgres is not reachable, this only logs a warning. The service starts without the
    database, and `/readyz` shows the state.
    """
    try:
        async with await psycopg.AsyncConnection.connect(
            url, connect_timeout=CONNECT_TIMEOUT_SECONDS
        ) as connection:
            if not await _is_true(connection, AVAILABLE):
                raise MissingVectorExtensionError(
                    "The `vector` extension (pgvector) is not available in Postgres. "
                    "Use the image pgvector/pgvector (see docker-compose.yml), or install pgvector "
                    "in your Postgres (see docs/development.md, section 8), "
                    "and start the service again."
                )
            if not await _is_true(connection, INSTALLED):
                raise MissingVectorExtensionError(
                    "The `vector` extension (pgvector) is not installed in this database. "
                    "Run `uv run scripts/migrate-db.py` (migration 0005 creates it), "
                    "and start the service again."
                )
            try:
                await connection.execute(USABLE)
            except psycopg.Error as error:
                raise MissingVectorExtensionError(
                    f"The `vector` extension (pgvector) is installed but does not work: {error}"
                ) from error
    except psycopg.OperationalError as error:
        logger.warning("Cannot check pgvector: Postgres is not reachable: %s", error)


async def _is_true(connection: psycopg.AsyncConnection, query: LiteralString) -> bool:
    cursor = await connection.execute(query)
    row = await cursor.fetchone()
    return bool(row and row[0])


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Stop the start-up of the service when the settings are not valid, and run the workers."""
    settings: Settings = app.state.settings
    require_webhook_secret(settings)
    pool: AsyncConnectionPool | None = app.state.database_pool
    if settings.database_url is not None:
        await require_vector_extension(settings.database_url.get_secret_value())
    if app.state.delivery_store is None:
        app.state.delivery_store = make_delivery_store(settings, pool)
    embedder: Embedder | None = app.state.embedder
    if embedder is None and pool is not None:
        # The model loads on the first use, so this costs nothing at start-up. The jobs and the
        # search share this one embedder.
        embedder = make_embedder()
        app.state.embedder = embedder
    if app.state.search is None and pool is not None and embedder is not None:
        # The reranker loads its model on the first search with `rerank`, like the embedder.
        app.state.reranker = app.state.reranker or make_reranker(task=SEARCH_TASK)
        backend = SearchBackendPostgresAdapter(pool)
        app.state.search = SearchItems(
            backend, embedder, RerankingSearchBackend(backend, app.state.reranker)
        )
    related_reranker: Reranker | None = app.state.related_reranker
    if related_reranker is None and pool is not None:
        # This reranker has the task "related item", so it is not the one of the search.
        # The route and the `related` jobs share it: it has a thread lock.
        related_reranker = make_reranker()
    if app.state.find_related is None and pool is not None:
        app.state.find_related = FindRelatedItems(
            SearchBackendPostgresAdapter(pool),
            related_reranker,
            RelatedItemsStorePostgresAdapter(pool),
            ItemLinksPostgresAdapter(pool),
        )
    queue_pool: ConnectionPool | None = None
    runner: JobRunner | None = app.state.job_runner
    if runner is None:
        if pool is None:
            raise MissingDatabaseUrlError(
                "The service runs its jobs, and it has no database for the queue. "
                "Set INDEXER_DATABASE_URL (see docs/development.md, section 8), "
                "or give `create_app` a `job_runner`."
            )
        assert embedder is not None  # Set above: there is a pool.
        queue_pool = make_queue_pool(settings)
        assert related_reranker is not None
        runner = make_job_runner(settings, queue_pool, embedder, related_reranker)
        app.state.job_runner = runner
    if not isinstance(app.state.delivery_store, DeliveryStoreWithJobs):
        raise JobsNeedAJobStoreError(
            "The service runs jobs, but its delivery store cannot save a job with an event."
        )
    if pool is not None:
        # Do not wait for Postgres: the service starts and `/readyz` shows the state.
        await pool.open()
    if queue_pool is not None:
        queue_pool.open()
    # The file is open while the jobs run, so it gets the errors of the last batch too.
    with errors_to_file(settings.tmp_dir):
        runner.start()
        try:
            yield
        finally:
            # `stop` waits for the batch that a worker is doing, so it must not block the loop.
            await asyncio.to_thread(runner.stop)
        if queue_pool is not None:
            queue_pool.close()
        if pool is not None:
            await pool.close()


def make_database_pool(settings: Settings) -> AsyncConnectionPool | None:
    """Make the shared connection pool, or None when `INDEXER_DATABASE_URL` is not set.

    The pool is closed here and opened in `lifespan`. The Postgres adapters share it.
    """
    if settings.database_url is None:
        return None
    return AsyncConnectionPool(settings.database_url.get_secret_value(), open=False)


class JobsNeedAJobStoreError(RuntimeError):
    """The delivery store cannot save a job with an event: events would never be projected."""


class MissingDatabaseUrlError(RuntimeError):
    """The database URL is not set, so the service has nowhere to keep the deliveries."""


def make_queue_pool(settings: Settings) -> ConnectionPool:
    """Make the sync pool that the queue uses, from the worker threads. `lifespan` opens it."""
    assert settings.database_url is not None  # The jobs run only when there is a database.
    return ConnectionPool(settings.database_url.get_secret_value(), open=False)


def make_job_runner(
    settings: Settings, queue_pool: ConnectionPool, embedder: Embedder, reranker: Reranker
) -> JobRunnerPykkaAdapter:
    """Make the runner that does the jobs of the queue (see ADR 0007 to ADR 0009).

    Each worker thread makes its own handler, with its own async pool, in its own event loop.
    All the workers share the one embedder and the one reranker: they have a thread lock.
    There are five kinds of job: `pull_request` and `issue` (project and index the item, and add a
    related job when its text is new or changed), and `related` and `issue_related` (the related
    items of a pull request and of an issue). `links` records the links that GitHub reports.
    """
    assert settings.database_url is not None
    url = settings.database_url.get_secret_value()
    queue = JobQueuePostgresAdapter(queue_pool)
    # With no queue, a handler adds no `related` job and no refresh job.
    related_queue = queue if settings.job_related else None

    @asynccontextmanager
    async def make_handlers() -> AsyncGenerator[JobHandlers]:
        pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False, min_size=1, max_size=2)
        await pool.open()
        backend = SearchBackendPostgresAdapter(pool)
        store = RelatedItemsStorePostgresAdapter(pool)
        finder = FindRelatedItems(backend, reranker)
        try:
            yield {
                PULL_REQUEST_JOB: ProcessPullRequestEvents(
                    DeliveryReaderPostgresAdapter(pool),
                    PullRequestProjectionPostgresAdapter(pool),
                    PullRequestSearchIndexPostgresAdapter(pool),
                    embedder,
                    related_queue,
                ),
                ISSUE_JOB: ProcessIssueEvents(
                    DeliveryReaderPostgresAdapter(pool),
                    IssueProjectionPostgresAdapter(pool),
                    IssueSearchIndexPostgresAdapter(pool),
                    embedder,
                    related_queue,
                ),
                LINKS_JOB: ProcessLinkEvents(
                    DeliveryReaderPostgresAdapter(pool),
                    LinkProjectionPostgresAdapter(pool),
                ),
                RELATED_JOB: ComputeRelatedItems(
                    ItemKind.PULL_REQUEST, backend, store, finder, related_queue
                ),
                ISSUE_RELATED_JOB: ComputeRelatedItems(
                    ItemKind.ISSUE, backend, store, finder, related_queue
                ),
            }
        finally:
            await pool.close()

    return JobRunnerPykkaAdapter(
        queue,
        make_handlers,
        JobRunnerSettings(
            workers=settings.job_workers,
            max_keys=settings.job_max_keys,
            debounce=timedelta(milliseconds=settings.job_debounce_ms),
        ),
    )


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
    job_runner: JobRunner | None = None,
    embedder: Embedder | None = None,
    search: SearchItems | None = None,
    reranker: Reranker | None = None,
    find_related: FindRelatedItems | None = None,
    related_reranker: Reranker | None = None,
) -> FastAPI:
    """Build the application. This is the composition root: it picks the adapters.

    `delivery_store` is the adapter of the `DeliveryStore` port. The default is Postgres, and
    the service does not start without `INDEXER_DATABASE_URL`. With
    `INDEXER_SAVE_DELIVERY_FILES=true`, it also saves the files in `INDEXER_TMP_DIR`.

    `job_runner` runs the jobs. The default is a Pykka runner that runs in this process, in
    worker threads, when there is a database. A pull request event saves a job, and the job
    projects the event and indexes the pull request.
    `embedder` is the one that the default runner and the search use; the default is the Qwen3
    adapter.

    `search` is the use case behind `/search`. The default searches Postgres (it needs the pool).
    `reranker` is the one that the default search uses when a request has `rerank` (the default);
    the default is the Qwen3 adapter.

    `find_related` is the use case behind `/find-related`. The default uses Postgres and the Qwen3
    reranker with the task "judge whether this other pull request is related" (it needs the pool).

    `related_reranker` is the one that the default `find_related` and the `related` jobs share;
    the default is the Qwen3 adapter.

    `readiness_checks` maps a dependency name to an async check. `/readyz` runs them all.
    When `INDEXER_DATABASE_URL` is set, a `postgres` check is added. Qdrant comes later.
    """
    app = FastAPI(title="GitHub repository indexer", version=__version__, lifespan=lifespan)
    app.state.settings = settings or get_settings()
    configure_logging(app.state.settings.log_level)
    app.state.database_pool = make_database_pool(app.state.settings)
    app.state.delivery_store = delivery_store  # None: `lifespan` makes the default store
    app.state.job_runner = job_runner  # None: `lifespan` makes a default one
    app.state.embedder = embedder
    app.state.reranker = reranker
    app.state.search = search  # None: `lifespan` makes a default one
    app.state.find_related = find_related  # None: `lifespan` makes a default one
    app.state.related_reranker = related_reranker
    app.state.readiness_checks = dict(readiness_checks or {})
    if app.state.database_pool is not None:
        app.state.readiness_checks.setdefault(
            "postgres", PostgresReadinessCheck(app.state.database_pool)
        )
    app.include_router(health_router)
    app.include_router(webhooks_router)
    app.include_router(search_router)
    app.include_router(find_related_router)
    return app


app = create_app()
