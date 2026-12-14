# Architecture

This page describes the code as it is now. The plan for later stages is in the build plan.
The service has one job today: it receives GitHub webhooks, checks them, and saves them.

The code follows the hexagonal architecture (ports and adapters). The core does not know about
FastAPI, files or databases. It talks to the outside through ports, which are
`typing.Protocol` classes. An adapter is a class that implements a port.

## Overview

```
GitHub ──POST──▶ ngrok tunnel (development) ──▶ webhooks.py ──▶ DeliveryStore (port)
                                                 inbound           │
                                                 adapter           ▼
                                                    DeliveryStorePostgresAdapter ──▶ webhook_events
                                                           │
                                          (only with INDEXER_SAVE_DELIVERY_FILES=true,
                                           through DeliveryStoreWithCopiesAdapter)
                                                           ▼
                                           DeliveryStoreFileSystemAdapter
                                                           │
                                                           ▼
                                          tmp/{target id}/deliveries/{kind}/[{action}/]{ms}[.json]
```

| Part | Kind | Where |
| :---- | :---- | :---- |
| `webhooks.py` | Inbound adapter (HTTP) | `src/indexer/webhooks.py` |
| `Delivery`, `Organization`, `Repository` | Domain model | `src/indexer/domain/` |
| `DeliveryStore` | Port (outbound) | `src/indexer/ports/delivery_store.py` |
| `DeliveryStorePostgresAdapter` | Adapter (outbound), the main store | `src/indexer/adapters/outbound/delivery_store_postgres_adapter.py` |
| `DeliveryStoreFileSystemAdapter` | Adapter (outbound), optional copy | `src/indexer/adapters/outbound/delivery_store_filesystem_adapter.py` |
| `DeliveryStoreWithCopiesAdapter` | Adapter (outbound), saves to one store and then to copies | `src/indexer/adapters/outbound/delivery_store_with_copies_adapter.py` |
| `create_app` | Composition root | `src/indexer/app.py` |

Dependencies point inwards. The domain imports nothing from the other parts. A port imports
the domain only. An adapter imports the domain, and it may import its port. Only `create_app`
names an adapter class.

## The webhook listener

`POST /webhooks/github` is an inbound adapter. It turns an HTTP request into a call on the
core, and it turns the result into an HTTP response. For each request it does these steps, in
this order:

1. Read the raw body.
2. If `INDEXER_GITHUB_WEBHOOK_SECRET` is not set or is empty, answer **503**. This cannot
   happen in normal use: the service does not start without the secret (see "Composition root").
3. Check `X-Hub-Signature-256`. It must be the HMAC-SHA256 of the raw body, with the secret as
   the key. The check uses a constant-time compare. If the signature is missing or wrong,
   answer **401**. The service saves nothing for such a request.
4. Build a `Delivery` from the headers and the body. If an ID header is missing or not safe,
   answer **400**.
5. Call `DeliveryStore.save`.
6. Parse the body as JSON. If it is not a JSON object, answer **400**. The delivery is already
   saved at this point.
7. Write one line to the log: the event, the action, the delivery ID, the repository and where
   the delivery is saved. The log has no payload.
8. Answer **202**. A `ping` event gets `{"status": "pong"}`.

The listener never writes to a file. It only calls the port.

## The domain model

The domain types are frozen dataclasses. They do no I/O.

| Type | Meaning |
| :---- | :---- |
| `Delivery` | One verified webhook delivery. It has the `headers` and the `body` (bytes), as received. |
| `Organization` | The owner of repositories: `id` (the permanent GitHub ID) and `login` (the current name). A user account that owns a repository is also an `Organization`. |
| `Repository` | `id` (the permanent GitHub ID), `owner` (an `Organization`) and `name`. `full_name` is `{owner.login}/{name}`. |

`Delivery`:

- The names of the headers are in lower case, and the mapping is read-only.
- `delivery_id` is `X-GitHub-Delivery`. `target_id` is `X-GitHub-Hook-Installation-Target-ID`
  (for a repository webhook, the repository ID). `event` is `X-GitHub-Event`.
- A `Delivery` checks its two IDs when it is created. An ID must match `[A-Za-z0-9_-]{1,100}`,
  or the constructor raises `InvalidDeliveryError`. The IDs become folder and file names, and
  anyone who can sign a body controls them. This rule means that an adapter can never receive a
  value such as `../x`.
- `Delivery` is a base class. A later change can add a subclass for each event type (for
  example for `issues`) that reads its own fields from the body.

`Organization` and `Repository` are placeholders today. Nothing uses them yet. `id` is the key
for both, because a name can change when an account or a repository is renamed or moved.

## The delivery store

`DeliveryStore` is the port. It has one method:

```python
class DeliveryStore(Protocol):
    async def save(self, delivery: Delivery) -> list[str]: ...
```

- `save` returns where the delivery is now. The listener puts it in the log.
- GitHub sends a redelivery with the same `X-GitHub-Delivery` ID. What `save` does with it is a
  choice of the adapter. The file adapter and the in-memory fake add another entry. The Postgres
  adapter is idempotent: it keeps the first row and returns the same location.
- An adapter matches the port by its shape. It does not inherit from it.

There are three adapters. `DeliveryStoreFileSystemAdapter(root)` saves a delivery to
`{root}/{target id}/deliveries/`, in a folder for its kind (see below). `{ms}` is the time of
the save, in milliseconds since the Unix epoch. The delivery ID is in the `x-github-delivery` header of the first file. If a file
with that millisecond exists, the adapter uses the next millisecond. A redelivery therefore
gets its own files:

| Body | Files |
| :---- | :---- |
| JSON | `{ms}` has the headers, one `name: value` line each. `{ms}.json` has the body, pretty printed. |
| Not JSON | `{ms}` has the headers, a blank line, and the body as received. |

The kind comes from the `X-GitHub-Event` header. A pull request also uses the `"action"` of the
payload (`Delivery.action`, which is None when the body is not a JSON object, has no action, or
has a name that is not safe for a folder):

| Event | Folder |
| :---- | :---- |
| `pull_request` | `deliveries/pull_requests/{action}/`, or `deliveries/pull_requests/` without a usable action |
| `push` | `deliveries/push/` (a push has no `action`) |
| any other | `deliveries/other/` |

This is a first, simple classification. The Postgres adapter does not use it yet.

`root` is `INDEXER_TMP_DIR` (default `tmp`, relative to where the app runs). The `tmp/` folder is
git-ignored. The file adapter is for development: it is a copy, and it is off by default.

`DeliveryStorePostgresAdapter(pool)` saves a delivery as one row of the table `webhook_events`
(migration `0001-create-webhook-events.sql`). `delivery_id` is the primary key, and the insert
uses `ON CONFLICT DO NOTHING`, so a redelivery changes nothing. The columns:

| Column | Contents |
| :---- | :---- |
| `delivery_id` | `X-GitHub-Delivery` (primary key) |
| `target_id` | `X-GitHub-Hook-Installation-Target-ID` (the repository ID for a repository webhook) |
| `event`, `action` | `X-GitHub-Event`, and `action` from the payload when there is one |
| `headers` | All the headers as `jsonb`, names in lower case |
| `body` | The body as received (`bytea`) |
| `payload` | The body as `jsonb`. It is NULL when the body is not JSON, or has the character U+0000 (`jsonb` cannot hold it) |
| `received_at`, `status` | `now()` and `received`. `status` is `received`, `processed` or `failed` (the last two are for stage 3) |

`DeliveryStoreWithCopiesAdapter(primary, copies)` saves to `primary` and then to each store in
`copies`. The primary store is the one that counts: if it fails, `save` fails, and GitHub can send
the delivery again. If a copy fails, the adapter logs the error and goes on. `save` returns the
locations of the primary store first, then those of the copies that worked.

## Composition root

`create_app(settings, readiness_checks, delivery_store)` in `app.py` builds the application. It
is the one place that picks the adapters. If you do not give it a `delivery_store`, the
`lifespan` hook makes the default at start-up: `DeliveryStorePostgresAdapter` on the shared pool.
With `INDEXER_SAVE_DELIVERY_FILES=true`, it wraps it in a `DeliveryStoreWithCopiesAdapter` that
also saves the files of `INDEXER_TMP_DIR`. The listener reads the store from
`app.state.delivery_store`, so it does not know which adapter it uses.

The application also has start-up checks. A `lifespan` hook calls `require_webhook_secret`, and
it raises `MissingWebhookSecretError` if `INDEXER_GITHUB_WEBHOOK_SECRET` is not set or is empty.
It raises `MissingDatabaseUrlError` if there is no store to make because `INDEXER_DATABASE_URL`
is not set. A test that gives its own `delivery_store` does not need a database URL. The server
then stops with "Application startup failed". An empty secret is the same as no
secret, because an empty key lets anyone sign a delivery.

## Tests

| Test | What it checks |
| :---- | :---- |
| `tests/test_webhooks.py` | The listener: signatures, status codes, the files that it makes through the real adapter, and one test with a fake store |
| `tests/test_delivery_store.py` | The contract of the `DeliveryStore` port. The same tests run against `InMemoryDeliveryStore`, the file adapter and the Postgres adapter (skipped without Postgres). It also tests the file layout. |
| `tests/test_delivery_store_postgres.py` | The Postgres adapter: rows, idempotence, bodies that are not JSON, the default store, and the optional files |
| `tests/test_delivery_store_with_copies.py` | `DeliveryStoreWithCopiesAdapter`: the order, the locations, a failing copy and a failing primary store |
| `tests/test_domain.py` | The domain types |
| `tests/fakes.py` | `InMemoryDeliveryStore`, a fake of the port for tests |

To add an adapter for a port, add it to the fixture in `tests/test_delivery_store.py`. It then
runs the same contract tests.

## Postgres

`INDEXER_DATABASE_URL` is required. `create_app` makes one `AsyncConnectionPool` (psycopg 3). The `lifespan` hook opens it without waiting, and closes it at shutdown. The service starts even when Postgres is down. The adapter `PostgresReadinessCheck` is a `ReadinessCheck`: it runs `SELECT 1` and returns False on any error, so `/readyz` shows `postgres: false`. `DeliveryStorePostgresAdapter` and the readiness check share the pool, and Postgres adapters of other ports will share it too.

## What is not here yet

- No use case or service layer. The listener calls the port directly. A `ReceiveDelivery` use
  case is planned.
- No check that the domain does not import a framework (the plan names import-linter).
- Only one table exists (`webhook_events`). Nothing reads it yet, and `status` never changes from `received`. The job queue and the worker come in stage 3.
- No job queue and no search. They come in later stages.
