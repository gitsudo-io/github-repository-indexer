# Architecture

This page describes the code as it is now. The plan for later stages is in the build plan. The service has one job today: it receives GitHub webhooks, checks them, and saves them.

The code follows the hexagonal architecture (ports and adapters). The core does not know about FastAPI, files or databases. It talks to the outside through ports, which are `typing.Protocol` classes. An adapter is a class that implements a port.

## Overview

```mermaid
flowchart LR
    GitHub -->|POST| ngrok["ngrok tunnel<br/>(development)"]
    ngrok --> webhooks["webhooks.py<br/>(inbound adapter)"]
    webhooks --> port{{"DeliveryStore<br/>(port)"}}
    port --> pg["DeliveryStorePostgresAdapter"]
    pg --> table[("webhook_events")]
    port -. "INDEXER_SAVE_DELIVERY_FILES=true" .-> copies["DeliveryStoreWithCopiesAdapter"]
    copies --> pg
    copies --> fs["DeliveryStoreFileSystemAdapter"]
    fs --> files["tmp/{target id}/deliveries/<br/>{kind}/{action}/{ms}[.json]"]
```

Postgres is the main store. With `INDEXER_SAVE_DELIVERY_FILES=true`, the dashed path is used: the copies adapter saves to Postgres first and then to the files.

| Part | Kind | Where |
| :-- | :-- | :-- |
| `webhooks.py` | Inbound adapter (HTTP) | `src/indexer/webhooks.py` |
| `Delivery`, `Organization`, `Repository` | Domain model | `src/indexer/domain/` |
| `DeliveryStore` | Port (outbound) | `src/indexer/ports/delivery_store.py` |
| `DeliveryStorePostgresAdapter` | Adapter (outbound), the main store | `src/indexer/adapters/outbound/delivery_store_postgres_adapter.py` |
| `DeliveryStoreFileSystemAdapter` | Adapter (outbound), optional copy | `src/indexer/adapters/outbound/delivery_store_filesystem_adapter.py` |
| `DeliveryStoreWithCopiesAdapter` | Adapter (outbound), saves to one store and then to copies | `src/indexer/adapters/outbound/delivery_store_with_copies_adapter.py` |
| `create_app` | Composition root | `src/indexer/app.py` |

Dependencies point inwards. The domain imports nothing from the other parts. A port imports the domain only. An adapter imports the domain, and it may import its port. Only `create_app` names an adapter class.

## The webhook listener

`POST /webhooks/github` is an inbound adapter. It turns an HTTP request into a call on the core, and it turns the result into an HTTP response. For each request it does these steps, in this order:

1. Read the raw body.
2. If `INDEXER_GITHUB_WEBHOOK_SECRET` is not set or is empty, answer **503**. This cannot happen in normal use: the service does not start without the secret (see "Composition root").
3. Check `X-Hub-Signature-256`. It must be the HMAC-SHA256 of the raw body, with the secret as the key. The check uses a constant-time compare. If the signature is missing or wrong, answer **401**. The service saves nothing for such a request.
4. Build a `Delivery` from the headers and the body. If an ID header is missing or not safe, answer **400**.
5. Call `DeliveryStore.save`.
6. Parse the body as JSON. If it is not a JSON object, answer **400**. The delivery is already saved at this point.
7. Write one line to the log: the event, the action, the delivery ID, the repository and where the delivery is saved. The log has no payload.
8. Answer **202**. A `ping` event gets `{"status": "pong"}`.

```mermaid
flowchart TD
    start(["POST /webhooks/github"]) --> body["Read the raw body"]
    body --> secret{"Secret set<br/>and not empty?"}
    secret -- no --> r503["503"]
    secret -- yes --> sig{"X-Hub-Signature-256<br/>valid?"}
    sig -- no --> r401["401<br/>(nothing is saved)"]
    sig -- yes --> ids{"ID headers<br/>present and safe?"}
    ids -- no --> r400a["400"]
    ids -- yes --> save["DeliveryStore.save"]
    save --> json{"Body is a<br/>JSON object?"}
    json -- no --> r400b["400<br/>(already saved)"]
    json -- yes --> log["Log one line"]
    log --> r202["202<br/>(ping: pong)"]
```

The listener never writes to a file. It only calls the port.

## The domain model

The domain types are frozen dataclasses. They do no I/O.

| Type | Meaning |
| :-- | :-- |
| `Delivery` | One verified webhook delivery. It has the `headers` and the `body` (bytes), as received. |
| `Organization` | The owner of repositories: `id` (the permanent GitHub ID) and `login` (the current name). A user account that owns a repository is also an `Organization`. |
| `Repository` | `id` (the permanent GitHub ID), `owner` (an `Organization`) and `name`. `full_name` is `{owner.login}/{name}`. |

`Delivery`:

- The names of the headers are in lower case, and the mapping is read-only.
- `delivery_id` is `X-GitHub-Delivery`. `target_id` is `X-GitHub-Hook-Installation-Target-ID` (for a repository webhook, the repository ID). `event` is `X-GitHub-Event`.
- A `Delivery` checks its two IDs when it is created. An ID must match `[A-Za-z0-9_-]{1,100}`, or the constructor raises `InvalidDeliveryError`. The IDs become folder and file names, and anyone who can sign a body controls them. This rule means that an adapter can never receive a value such as `../x`.
- `Delivery` is a base class. A later change can add a subclass for each event type (for example for `issues`) that reads its own fields from the body.

`Organization` and `Repository` are placeholders today. Nothing uses them yet. `id` is the key for both, because a name can change when an account or a repository is renamed or moved.

## The delivery store

`DeliveryStore` is the port. It has one method:

```python
class DeliveryStore(Protocol):
    async def save(self, delivery: Delivery) -> list[str]: ...
```

- `save` returns where the delivery is now. The listener puts it in the log.
- GitHub sends a redelivery with the same `X-GitHub-Delivery` ID. What `save` does with it is a choice of the adapter. The file adapter and the in-memory fake add another entry. The Postgres adapter is idempotent: it keeps the first row and returns the same location.
- An adapter matches the port by its shape. It does not inherit from it.

There are three adapters. `DeliveryStoreFileSystemAdapter(root)` saves a delivery to `{root}/{target id}/deliveries/`, in a folder for its kind (see below). `{ms}` is the time of the save, in milliseconds since the Unix epoch. The delivery ID is in the `x-github-delivery` header of the first file. If a file with that millisecond exists, the adapter uses the next millisecond. A redelivery therefore gets its own files:

| Body | Files |
| :-- | :-- |
| JSON | `{ms}` has the headers, one `name: value` line each. `{ms}.json` has the body, pretty printed. |
| Not JSON | `{ms}` has the headers, a blank line, and the body as received. |

The kind comes from the `X-GitHub-Event` header. A pull request and an issue also use the `"action"` of the payload (`Delivery.action`, which is None when the body is not a JSON object, has no action, or has a name that is not safe for a folder):

```mermaid
flowchart TD
    event{"X-GitHub-Event"} -- "pull_request or issues" --> action{"Usable<br/>action?"}
    event -- push --> push["deliveries/push/"]
    event -- label --> labels["deliveries/labels/"]
    event -- any other --> other["deliveries/other/"]
    action -- yes --> pra["deliveries/{pull_requests or issues}/{action}/"]
    action -- no --> pr["deliveries/{pull_requests or issues}/"]
```

A push has no `action`. A `label` event has one (`created`, `edited` or `deleted`), but it has no action folder: all the label events go to `deliveries/labels/`. This is a first, simple classification. The Postgres adapter does not use it yet.

`root` is `INDEXER_TMP_DIR` (default `tmp`, relative to where the app runs). The `tmp/` folder is git-ignored. The file adapter is for development: it is a copy, and it is off by default.

`DeliveryStorePostgresAdapter(pool)` saves a delivery as one row of the table `webhook_events` (migration `0001-create-webhook-events.sql`). `delivery_id` is the primary key, and the insert uses `ON CONFLICT DO NOTHING`, so a redelivery changes nothing. The columns:

| Column | Contents |
| :-- | :-- |
| `delivery_id` | `X-GitHub-Delivery` (primary key) |
| `target_id` | `X-GitHub-Hook-Installation-Target-ID` (the repository ID for a repository webhook) |
| `event`, `action` | `X-GitHub-Event`, and `action` from the payload when there is one |
| `headers` | All the headers as `jsonb`, names in lower case |
| `body` | The body as received (`bytea`) |
| `payload` | The body as `jsonb`. It is NULL when the body is not JSON, or has the character U+0000 (`jsonb` cannot hold it) |
| `received_at`, `status` | `now()` and `received`. `status` is `received`, `processed` or `failed` (the last two are for stage 3) |

`DeliveryStoreWithCopiesAdapter(primary, copies)` saves to `primary` and then to each store in `copies`. The primary store is the one that counts: if it fails, `save` fails, and GitHub can send the delivery again. If a copy fails, the adapter logs the error and goes on. `save` returns the locations of the primary store first, then those of the copies that worked.

## Composition root

`create_app(settings, readiness_checks, delivery_store)` in `app.py` builds the application. It is the one place that picks the adapters. If you do not give it a `delivery_store`, the `lifespan` hook makes the default at start-up: `DeliveryStorePostgresAdapter` on the shared pool. With `INDEXER_SAVE_DELIVERY_FILES=true`, it wraps it in a `DeliveryStoreWithCopiesAdapter` that also saves the files of `INDEXER_TMP_DIR`. The listener reads the store from `app.state.delivery_store`, so it does not know which adapter it uses.

The application also has start-up checks. A `lifespan` hook calls `require_webhook_secret`, and it raises `MissingWebhookSecretError` if `INDEXER_GITHUB_WEBHOOK_SECRET` is not set or is empty. It raises `MissingDatabaseUrlError` if there is no store to make because `INDEXER_DATABASE_URL` is not set. A test that gives its own `delivery_store` does not need a database URL. The server then stops with "Application startup failed". An empty secret is the same as no secret, because an empty key lets anyone sign a delivery.

## Tests

| Test | What it checks |
| :-- | :-- |
| `tests/test_webhooks.py` | The listener: signatures, status codes, the files that it makes through the real adapter, and one test with a fake store |
| `tests/test_delivery_store.py` | The contract of the `DeliveryStore` port. The same tests run against `InMemoryDeliveryStore`, the file adapter and the Postgres adapter (skipped without Postgres). It also tests the file layout. |
| `tests/test_delivery_store_postgres.py` | The Postgres adapter: rows, idempotence, bodies that are not JSON, the default store, and the optional files |
| `tests/test_delivery_store_with_copies.py` | `DeliveryStoreWithCopiesAdapter`: the order, the locations, a failing copy and a failing primary store |
| `tests/test_domain.py` | The domain types |
| `tests/test_delivery_projector.py` | `DeliveryProjector`, with the fake of the port and no database |
| `tests/test_pull_request_projection.py` | The contract of the `PullRequestProjection` port (the fake and the Postgres adapter), the rows that the adapter writes, and every order of the events |
| `tests/test_live_projection.py` | The live projector through the endpoint: rows, stale events, a failing projection, and the same table as the rebuild |
| `tests/fakes.py` | `InMemoryDeliveryStore` and `InMemoryPullRequestProjection`, fakes of the ports for tests |

To add an adapter for a port, add it to the fixture in `tests/test_delivery_store.py`. It then runs the same contract tests.

## Postgres

`INDEXER_DATABASE_URL` is required. `create_app` makes one `AsyncConnectionPool` (psycopg 3). The `lifespan` hook opens it without waiting, and closes it at shutdown. The service starts even when Postgres is down. The adapter `PostgresReadinessCheck` is a `ReadinessCheck`: it runs `SELECT 1` and returns False on any error, so `/readyz` shows `postgres: false`. `DeliveryStorePostgresAdapter` and the readiness check share the pool, and Postgres adapters of other ports will share it too.

## The GitHub data model in Postgres

Three tables keep the GitHub data that the service indexes. The `id` columns are the numeric IDs that GitHub gives. They do not change when something is renamed, so they are the keys. They are projections of the events (see "Projections").

```mermaid
erDiagram
    repository_owners ||--o{ repositories : owns
    repositories ||--o{ labels : has
    repositories ||--o{ pull_requests : has
    pull_requests ||--o{ pull_request_labels : has
    labels ||--o{ pull_request_labels : "is on"

    repository_owners {
        bigint id PK
        text name
        text type
        timestamptz updated_at "of the newest event"
    }
    repositories {
        bigint id PK
        bigint owner_id FK
        text name
        text description "can be NULL"
        text visibility "public, private or internal"
        timestamptz updated_at "of the newest event"
    }
    labels {
        bigint id PK
        bigint repository_id FK
        text name "unique in the repository"
        text color "six hexadecimal digits"
        text description "can be NULL"
    }
    pull_request_labels {
        bigint pull_request_id PK, FK
        bigint label_id PK, FK
    }
    pull_requests {
        bigint id PK
        bigint repository_id FK
        integer number "unique in the repository"
        text title
        text body "can be NULL"
        text state "open or closed"
        timestamptz created_at
        timestamptz updated_at "of the pull request on GitHub"
    }
```

| Table | Columns | Notes |
| :-- | :-- | :-- |
| `repository_owners` | `id`, `name`, `type`, `updated_at` | `name` is the login. `type` is GitHub's owner type (`User`, `Organization`, ...). `updated_at` is the time of the newest event that wrote the row |
| `repositories` | `id`, `owner_id`, `name`, `description`, `visibility`, `updated_at` | `owner_id` references `repository_owners`. `description` can be NULL. `visibility` is `public`, `private` or `internal` (a `CHECK`). `updated_at` is the time of the newest event that wrote the row |
| `labels` | `id`, `repository_id`, `name`, `color`, `description` | `repository_id` references `repositories`. `(repository_id, name)` is unique. `description` can be NULL. The table has no `updated_at`: an event of the type `label` has no time of its own, so the projection will use only the `labels` list of the `pull_request` events (each has the full list, and the time of the pull request guards it) |
| `pull_request_labels` | `pull_request_id`, `label_id` | The many-to-many association of pull requests and labels. `(pull_request_id, label_id)` is the primary key. Both columns are foreign keys. An index on `label_id` finds the pull requests of a label |
| `pull_requests` | `id`, `repository_id`, `number`, `title`, `body`, `state` | `repository_id` references `repositories`. `(repository_id, number)` is unique. `body` can be NULL. `state` is `open` or `closed` (a `CHECK`). `created_at` and `updated_at` are the times from GitHub |

Migrations `0002-create-repository-owners-and-repositories.sql`, `0003-create-labels.sql` and `0004-create-pull-requests.sql` make them (`0004` makes `pull_request_labels` too). There is no `ON DELETE` rule: a foreign key stops the delete of a row that others use. A pull request that was merged has the state `closed`: the `merged` flag of GitHub is not stored yet.

## Projections: tables from the events

The events in `webhook_events` are the source of truth. A table of the data model is a projection: it can be deleted and made again from the events at any time. This is event sourcing. The first projection is `pull_requests`, with the repositories and the owners that it needs. Two pieces of code write it, and they use the same SQL (`pull_request_sql.py`):

- the **live projector**, which updates the tables when a delivery arrives, and
- the **rebuild script**, which empties a table and replays all the events.

```mermaid
flowchart LR
    events[("webhook_events<br/>(source of truth)")] --> parse["parse_pull_request_event<br/>(domain)"]
    parse --> snapshot["PullRequestSnapshot"]
    snapshot --> owners[("repository_owners")]
    snapshot --> repos[("repositories")]
    snapshot --> prs[("pull_requests")]
```

Each of the three upserts changes its row only if the `updated_at` of the event is not older than the `updated_at` of the row. A pull request, a repository and an owner each have this time. A repository is shared by many pull requests, so the time of the pull request is not enough: an old event of one pull request must not undo a newer rename of the repository that another pull request caused. Because every write is "newest time wins", the result does not depend on the order of the events, and two events at the same time need no lock. If two events have the same `updated_at` (the time has a resolution of one second), the one that arrived last wins.

### The live projector

```mermaid
sequenceDiagram
    participant G as GitHub
    participant W as webhooks.py
    participant S as DeliveryStore
    participant P as DeliveryProjector
    participant A as PullRequestProjection (port)
    G->>W: POST /webhooks/github
    W->>W: check the signature
    W->>S: save(delivery)
    W->>P: project(delivery)
    alt event is pull_request and is valid
        P->>A: apply(snapshot)
        A-->>P: applied or stale
    else other event, or a payload that cannot be read
        P-->>W: ignored or invalid
    end
    W-->>G: 202
```

- The listener saves the delivery first. Then it calls `DeliveryProjector.project` (`services/delivery_projector.py`). The projector only handles `pull_request` events. It reads the payload with `parse_pull_request_event`, and it calls the port `PullRequestProjection` (`ports/pull_request_projection.py`). The adapter `PullRequestProjectionPostgresAdapter` writes the owner, the repository, the labels, the pull request and its label links in one transaction.
- `project` returns an `Outcome`: `applied`, `stale` (the table has a newer version of the pull request), `ignored` (an event that no projection uses) or `invalid` (a `pull_request` event that we cannot read). The listener logs it.
- **A failing projection never fails the webhook.** The delivery is saved already, and a new try by GitHub would not help. If the projection raises an error, the listener logs it, with the advice to run `scripts/rebuild-tables.py`, and still answers 202.
- `create_app` makes the default projector in the `lifespan` hook, when there is a database pool. A test can give its own `projector`, or none.
- The tests of the port run against `InMemoryPullRequestProjection` and the Postgres adapter. One test applies the events in every order, and another compares the live table with the rebuilt table.

### The rebuild script

`scripts/rebuild-tables.py` deletes the rows of the tables that you ask for and replays the events in one transaction, oldest `updated_at` first (see `docs/development.md`, section 10.1). The tables are `owners`, `repositories`, `labels` and `pull_requests`. You can give one table, a list of tables, or `--all`. Each table can be rebuilt alone (`pull_requests` also makes again its rows in `pull_request_labels`).

The script keeps a graph of which table needs which (`DEPENDS_ON`), and it puts the tables you ask for in the order of the graph. It reads the events once. For each event it writes the tables in that order: for example the labels, and then the pull request that uses them.

```mermaid
flowchart LR
    owners --> repositories
    repositories --> labels
    owners --> pull_requests
    repositories --> pull_requests
    labels --> pull_requests
```

The foreign keys wait until the commit, so a table that other tables point to can be rebuilt. If a foreign key fails, the script says which table to rebuild with it. It repairs a table after a missed event or a failed projection, and it makes the table again after a change to the projection code.

### Limits

- A projection can only be as complete as the events. If the service was not running when GitHub sent an event, the event is missing, and the table is wrong until the delivery is sent again.
- The `status` column of `webhook_events` does not show if a projection worked. It stays `received`. The log shows the outcome.
- The projection runs inside the request, before the answer. It is one short transaction. If it becomes slow, move it to a worker (stage 3).

## The search index

The lexical index is a column of `pull_requests`. The embeddings are in `pull_request_search`, a projection of `pull_requests`, as `pull_requests` is a projection of the events. So the chain is: events, then `pull_requests`, then `pull_request_search`. We can delete the table and make it again from `pull_requests` at any time. The issues have the same two parts (`issues.tsv` and `issue_search`). The view `items_index` shows both kinds as one set, and `/search` reads it (ADR 0013). An item is (`kind`, `id`).

| Where | Column | Notes |
| :-- | :-- | :-- |
| `pull_requests` | `tsv` | A `tsvector` that the database makes from `title` (weight A) and `body` (weight B), with the `english` configuration. A GIN index serves it. A word in the title ranks higher than the same word in the body. It is cheap, so it is a column of the row, and no text is copied |
| `pull_request_search` | `pull_request_id` | The primary key. It references `pull_requests`, with no `ON DELETE` rule |
| `pull_request_search` | `content_hash` | The SHA-256 of the text that was embedded: the title, a blank line, and the body. If the hash of the current text is not the same, the row is out of date |
| `pull_request_search` | `embedding` | `vector(1024)`, from Qwen3-Embedding-0.6B. NULL until it is embedded. An HNSW index with `vector_cosine_ops` serves the search by cosine distance (`<=>`) |

Migration `0005-create-pull-request-search.sql` adds the column `tsv`, makes the table and the extension `vector`. The Postgres image is `pgvector/pgvector:pg17`.

```mermaid
flowchart LR
    prs[("pull_requests")] --> stale["PullRequestSearchIndex.stale<br/>(no row, or a different hash)"]
    stale --> indexer["PullRequestIndexer"]
    indexer --> embedder["Embedder.embed_documents"]
    embedder --> save["PullRequestSearchIndex.save"]
    save --> search[("pull_request_search")]
```

| Part | Kind | Where |
| :-- | :-- | :-- |
| `IndexablePullRequest` | Domain | `src/indexer/domain/pull_request_search.py` |
| `PullRequestSearchIndex` | Port (outbound) | `src/indexer/ports/pull_request_search_index.py` |
| `PullRequestSearchIndexPostgresAdapter` | Adapter (outbound) | `src/indexer/adapters/outbound/pull_request_search_index_postgres_adapter.py` |
| `PullRequestIndexer` | Use case | `src/indexer/services/pull_request_indexer.py` |
| `scripts/index-pull-requests.py` | Composition root (a script) | `scripts/index-pull-requests.py` |
| `backfill_delivery`, `backfill_issue_delivery` | Domain (a synthetic `pull_request` or `issues` delivery from a REST item) | `src/indexer/domain/backfill.py` |
| `GitHubClient` | Port (outbound) | `src/indexer/ports/github_client.py` |
| `GitHubClientHttpxAdapter` | Adapter (outbound) | `src/indexer/adapters/outbound/github_client_httpx_adapter.py` |
| `BackfillPullRequests` | Use case (saves each old pull request as an event and a job) | `src/indexer/services/backfill_pull_requests.py` |
| `BackfillIssues` | Use case (saves each old issue as an event and a job) | `src/indexer/services/backfill_issues.py` |
| `scripts/backfill.py` | Composition root (a script; pull requests and issues) | `scripts/backfill.py` |
| `ItemKind`, `SearchMode`, `SearchFilters`, `SearchHit` | Domain | `src/indexer/domain/search.py` |
| `SearchBackend` | Port (outbound) | `src/indexer/ports/search_backend.py` |
| `SearchBackendPostgresAdapter` | Adapter (outbound; lexical, dense and hybrid in SQL) | `src/indexer/adapters/outbound/search_backend_postgres_adapter.py` |
| `Reranker` | Port (outbound; scores a query and documents) | `src/indexer/ports/reranker.py` |
| `RerankingSearchBackend` | A `SearchBackend` that reranks the results of another one | `src/indexer/services/reranking_search_backend.py` |
| `RerankerQwen3Adapter` | Adapter (outbound; Qwen3-Reranker, yes/no probability) | `src/indexer/adapters/outbound/reranker_qwen3_adapter.py` |
| `SearchItems` | Use case (embeds the query, asks the backend) | `src/indexer/services/search_items.py` |
| `GET` and `POST /search` | Adapter (inbound) | `src/indexer/search.py` |
| `LabelledQuery`, `VariantReport`, recall, MRR, percentiles | Domain (the measures of a search) | `src/indexer/domain/evaluation.py` |
| `EvaluateSearch`, `Variant` | Use case (runs the labelled queries on each variant) | `src/indexer/services/evaluate_search.py` |
| `scripts/evaluate-search.py` | Composition root (a script) | `scripts/evaluate-search.py` |

Related lists: `FindRelatedItems` and `ComputeRelatedItems` (`src/indexer/services/`), the port `RelatedItemsStore` and its Postgres adapter, the jobs `related` and `issue_related`, and the route `/find-related` (ADR 0014). Recorded links (`item_links`, the port `ItemLinks`) come first in its answer (ADR 0015).

A rebuild of `pull_requests` keeps the search rows, because embedding is slow. The rebuild writes the same pull requests again, and the checks of the foreign key wait until the end of its transaction. Run `scripts/index-pull-requests.py` after it, to index the pull requests whose title or body changed. Use `--rebuild` to make the whole table again.

## What is not here yet

- The service layer has one use case, `DeliveryProjector`. The listener still calls the `DeliveryStore` port directly. A `ReceiveDelivery` use case is planned.
- No check that the domain does not import a framework (the plan names import-linter).
- The `status` of `webhook_events` never changes from `received`. The job queue and the worker come in stage 3.
