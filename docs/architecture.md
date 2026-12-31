# Architecture

This page describes the code as it is now. The plan for later stages is in the build plan. The service receives GitHub webhooks and saves them. Jobs project the pull requests and issues into tables and embed them. The service answers searches and "find related" requests. For the reasons behind the design, see the [ADRs](adrs/README.md).

The code follows the hexagonal architecture (ports and adapters). The core does not know about FastAPI, files or databases. It talks to the outside through ports, which are `typing.Protocol` classes. An adapter is a class that implements a port.

## Overview

The whole service in one picture. The sections below describe each part.

```mermaid
flowchart LR
    GitHub -->|webhook| listener["webhooks.py"]
    listener --> events[("webhook_events")]
    listener --> jobs[("jobs")]
    jobs --> workers["Dispatcher and workers<br/>(Pykka)"]
    workers --> tables[("pull_requests, issues,<br/>labels, item_links")]
    workers --> embeddings[("item_embeddings<br/>(HNSW index)")]
    workers --> related[("related_items")]
    client["API client"] --> search["/search"]
    client --> findrelated["/find-related"]
    search --> embeddings
    search --> tables
    findrelated --> related
    findrelated --> embeddings
    backfill["scripts/backfill.py"] -->|REST and GraphQL| githubapi["GitHub API"]
    backfill --> events
    backfill --> jobs
```

The listener saves the event and a job, and answers at once. The workers do the slow work. `/search` and `/find-related` only read. The next picture shows the path of a delivery in the listener and the store.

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
5. Save the delivery. For a `pull_request`, `issues` or `issue_relates_to` event, call `DeliveryStoreWithJobs.save_with_job`: it saves the event and one job in one transaction (see "Jobs"). For any other event, call `DeliveryStore.save`.
6. Parse the body as JSON. If it is not a JSON object, answer **400**. The delivery is already saved at this point.
7. Write one line to the log: the event, the action, the delivery ID, the repository and where the delivery is saved. The log has no payload. If the delivery has a job, wake the job runner.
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
| `tests/test_process_pull_request_events.py`, `tests/test_process_issue_events.py` | The job handlers, with the fakes of the ports and no database |
| `tests/test_pull_request_projection.py` | The contract of the `PullRequestProjection` port (the fake and the Postgres adapter), the rows that the adapter writes, and every order of the events |
| `tests/test_webhook_jobs.py`, `tests/test_job_queue.py`, `tests/test_job_runner.py` | The event and the job in one transaction, the claims, and the actors |
| `tests/test_search_backend.py`, `tests/test_find_related_items.py` | The contract of the search and of the related lists, on the fake and on Postgres |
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

- the **job**, which updates the tables when a delivery arrives, and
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

### The projection in the job

A worker projects the events (ADR 0007). The webhook request does not.

```mermaid
sequenceDiagram
    participant G as GitHub
    participant W as webhooks.py
    participant Q as jobs table
    participant D as Dispatcher
    participant K as Worker
    participant A as Projection (port)
    G->>W: POST /webhooks/github
    W->>W: check the signature
    W->>Q: save the event and the job (one transaction)
    W-->>G: 202
    D->>Q: claim a batch (a worker is free)
    D->>K: the batch
    K->>A: apply the newest event of each key
    K->>K: embed the new or changed texts
```

- The handlers are `ProcessPullRequestEvents` and `ProcessIssueEvents` (`services/`). For each pull request or issue (the key of the jobs), a handler reads the newest event only: each event has the whole item, and the older ones change nothing. It reads the payload with `parse_pull_request_event` (or the issue parser) and calls a projection port (`PullRequestProjection`, `IssueProjection`). The adapter writes the owner, the repository, the labels, the item and its label links in one transaction.
- A job whose event is missing or cannot be read is done: a new try would not help, and the delivery stays in the store. A job that fails with an error (for example, the database is down) runs again after 30 seconds, up to three times. After that its status is `failed`.
- The tests of the ports run against the in-memory fakes and the Postgres adapters. One test applies the events in every order.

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

- A projection can only be as complete as the events. If the service was not running when GitHub sent an event, the event is missing, and the table is wrong until the delivery is sent again (GitHub can send it again for 3 days; `scripts/backfill.py` reads the rest).
- The `status` column of `webhook_events` does not show if a job worked. The table `jobs` has the status.

## Jobs

The queue is the table `jobs` in Postgres (ADR 0007). A job has a `kind` (what to do), a `key` (the ID of the item), the `delivery_id` of its event or a `payload`, a status (`pending`, `running` or `failed`), a count of attempts, a time to run after, a lease time, and the last error. A done job is deleted. An identical pending job is added once. A failed job waits 1 minute, doubled each time up to 1 hour, and is `failed` after 8 tries (ADR 0020).

| Kind | Made by | What the job does |
| :-- | :-- | :-- |
| `pull_request` | A `pull_request` event | Projects the pull request, then embeds it if the title or the body is new or changed |
| `issue` | An `issues` event | The same, for an issue |
| `links` | An `issue_relates_to` event, or the backfill | Records the links between issues and pull requests |
| `related`, `issue_related` | A job above, after an embedding | Computes the related list of the item (ADR 0014) |

```mermaid
flowchart LR
    queue[("jobs")] -->|"claim after the debounce time,<br/>only for a free worker"| dispatcher["Dispatcher (Pykka actor)"]
    dispatcher --> w1["Worker 1"]
    dispatcher --> w2["Worker N"]
    w1 --> handler["Handler of the kind"]
    w2 --> handler
    handler -->|"done, or failed and retry"| queue
```

- `JobQueue` is the port, with the Postgres adapter `JobQueuePostgresAdapter`. A claim runs under an advisory lock. The database orders the jobs by key, and a worker takes up to `INDEXER_JOB_MAX_KEYS` keys, so the texts of one batch go to the embedder in one call (ADR 0008).
- `JobRunner` is the port for the actors. The Pykka adapter has one dispatcher and `INDEXER_JOB_WORKERS` workers (ADR 0009). The dispatcher claims jobs only when a worker is free (ADR 0016). It waits `INDEXER_JOB_DEBOUNCE_MS` after a webhook, so that events that arrive together become one batch.
- With `INDEXER_JOB_RELATED=false`, no job computes or refreshes the related lists. Use it for a large backfill.

### Backfill jobs

A queued backfill is a row of `backfill_jobs` (port `BackfillQueue`, adapter `BackfillQueuePostgresAdapter`). `scripts/backfiller.py` claims one job and runs the use case `RunBackfillJob`, which reads one page of GitHub at a time, saves each item as a synthetic event with a job, and then saves the progress (ADR 0020).

```mermaid
flowchart LR
    cli["scripts/backfill.py --queue"] --> queue[("backfill_jobs")]
    queue --> backfiller["scripts/backfiller.py<br/>(RunBackfillJob)"]
    backfiller -->|one page| github["GitHub API"]
    backfiller --> events[("webhook_events")]
    backfiller --> jobs[("jobs")]
```

## The search index

The lexical index is a column of `pull_requests`. The hash of the embedded text is in `pull_request_search`, a projection of `pull_requests`, as `pull_requests` is a projection of the events. The embeddings are in `item_embeddings`, one table for both kinds (ADR 0018). So the chain is: events, then `pull_requests`, then `pull_request_search` and `item_embeddings`. We can delete the tables and make them again from `pull_requests` at any time. The issues have the same parts (`issues.tsv` and `issue_search`). The view `items_index` shows both kinds as one set, with the embedding from `item_embeddings`, and the lexical part of `/search` reads it (ADR 0013). An item is (`kind`, `id`).

| Where | Column | Notes |
| :-- | :-- | :-- |
| `pull_requests` | `tsv` | A `tsvector` that the database makes from `title` (weight A) and `body` (weight B), with the `english` configuration. A GIN index serves it. A word in the title ranks higher than the same word in the body. It is cheap, so it is a column of the row, and no text is copied |
| `pull_request_search` | `pull_request_id` | The primary key. It references `pull_requests`, with no `ON DELETE` rule |
| `pull_request_search` | `content_hash` | The SHA-256 of the text that was embedded: the title, a blank line, and the body. If the hash of the current text is not the same, the row is out of date |
| `item_embeddings` | `kind`, `id`, `repository_id` | The key is (`kind`, `id`). It has no foreign key, because `id` points to one of two tables. A btree index on (`repository_id`, `kind`) serves the filters of the repository and the kind |
| `item_embeddings` | `state`, `label_ids` | A copy of the state of the item, and the sorted IDs of its labels (`bigint[]`, with a GIN index). With them, a filtered search reads one table. The projection of the item and the indexer keep them current (see below). The table has `fillfactor = 80`, so that a change of state is an update in the same page |
| `item_embeddings` | `embedding` | `vector(1024)`, from Qwen3-Embedding-0.6B. An HNSW index with `vector_cosine_ops` (`m = 16`, `ef_construction = 100`) serves the search by cosine distance (`<=>`). The indexer writes it in the same transaction as the search row. An item that is not embedded has no row |

The copies of the state and of the labels have two writers. The statements `SYNC_PULL_REQUEST_EMBEDDING` and `SYNC_ISSUE_EMBEDDING` (`pull_request_sql.py`, `issue_sql.py`) run in the job after the item and its label links are written, and in `scripts/rebuild-tables.py`. They read the values from the item tables, so an old event cannot undo a newer state, and they write a row only when a value is different. The indexer copies the values when it writes a new vector. Because a label is an ID, a rename of a label changes nothing here.

Migration `0005-create-pull-request-search.sql` adds the column `tsv`, makes the table and the extension `vector`. Migration `0014-create-item-embeddings.sql` moves the embeddings to `item_embeddings`. The Postgres image is `pgvector/pgvector:1.0.0-pg19`.

```mermaid
flowchart LR
    prs[("pull_requests")] --> stale["PullRequestSearchIndex.stale<br/>(no row, or a different hash)"]
    stale --> indexer["PullRequestIndexer"]
    indexer --> embedder["Embedder.embed_documents"]
    embedder --> save["PullRequestSearchIndex.save"]
    save --> search[("pull_request_search<br/>(the hash)")]
    save --> emb[("item_embeddings<br/>(the vector)")]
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
| `SearchBackendGithubAdapter` | Adapter (outbound; the semantic search of GitHub for issues, only to compare it with ours in `scripts/evaluate-search.py`; it has only `search`) | `src/indexer/adapters/outbound/search_backend_github_adapter.py` |
| `SearchBackendPostgresAdapter` | Adapter (outbound; lexical, dense and hybrid in SQL; the dense part uses the HNSW index) | `src/indexer/adapters/outbound/search_backend_postgres_adapter.py` |
| `Reranker` | Port (outbound; scores a query and documents) | `src/indexer/ports/reranker.py` |
| `RerankingSearchBackend` | A `SearchBackend` that reranks the results of another one | `src/indexer/services/reranking_search_backend.py` |
| `RerankerMlxAdapter`, `RerankerQwen3Adapter` | Adapters (outbound; Qwen3-Reranker, yes/no probability, with MLX or PyTorch, ADR 0019) | `src/indexer/adapters/outbound/reranker_mlx_adapter.py`, `reranker_qwen3_adapter.py` |
| `EmbedderMlxAdapter`, `EmbedderQwen3Adapter` | Adapters (outbound; Qwen3-Embedding, with MLX or PyTorch) | `src/indexer/adapters/outbound/embedder_mlx_adapter.py`, `embedder_qwen3_adapter.py` |
| `make_embedder`, `make_reranker` | Choose the adapters from `INDEXER_MODEL_BACKEND` | `src/indexer/adapters/outbound/models.py` |
| `SearchItems` | Use case (embeds the query, asks the backend) | `src/indexer/services/search_items.py` |
| `GET` and `POST /search` | Adapter (inbound) | `src/indexer/search.py` |
| `LabelledQuery`, `VariantReport`, recall, MRR, percentiles | Domain (the measures of a search) | `src/indexer/domain/evaluation.py` |
| `EvaluateSearch`, `Variant` | Use case (runs the labelled queries on each variant) | `src/indexer/services/evaluate_search.py` |
| `scripts/evaluate-search.py` | Composition root (a script) | `scripts/evaluate-search.py` |

### The dense search

`/search` in `dense` or `hybrid` mode, and `/find-related`, order the items by cosine distance (ADR 0018). The query works in these steps:

1. In one transaction, it sets `hnsw.ef_search` (the bigger of 100 and twice the number of results, up to 1,000), `hnsw.iterative_scan` (`relaxed_order`) and `plan_cache_mode` (`force_custom_plan`, so that the planner uses the index).
2. If the request has a repository, the adapter turns its name into an ID first. The planner then knows the size of the repository.
3. It reads `item_embeddings` with all the filters as conditions on the columns of the table: `repository_id`, `kind`, `state`, and `label_ids && ids` for each label name. The adapter turns the names of the labels into IDs first, in the same way as the name of the repository. The planner chooses the HNSW index when most items pass the filter. When few pass, it chooses the btree index or the GIN index and sorts those rows, so the answer is exact. A `MATERIALIZED` CTE holds the result.
4. It sorts the results again, because `relaxed_order` is not exactly in order. For a hybrid search, it fuses them with the lexical results (reciprocal rank fusion). Then it reads the hits from `items_index`, with one lookup by primary key for each hit (`CROSS JOIN LATERAL ... OFFSET 0`: a plain join makes the planner scan both item tables in full).

The results are approximate: about 99% of the exact top results. Without HNSW, the same search read every vector and took more than 60 ms for 24,000 items. Now it takes about 15 ms.

### Related items

`/find-related/{owner}/{repository}/{number}` returns the issues and pull requests that are like the given item (ADR 0014). `FindRelatedItems` and `ComputeRelatedItems` (`src/indexer/services/`), the port `RelatedItemsStore` and its Postgres adapter, and the jobs `related` and `issue_related` make it.

- `SearchBackend.similar` gives the candidates from the embedding only (ADR 0017). The reranker (the `Reranker` port) puts the best 20 in order, and the best 10 are the list.
- The default list is computed in a job, and stored in `related_items` with the hash of the text of the source. The route reads it, and computes a list in the request only for a different request or a missing list. A change refreshes the lists of its neighbours.
- Recorded links (`item_links`, the port `ItemLinks`) come first in the answer (ADR 0015). They come from a closing keyword in a pull request, from the links that GitHub records, and from the events `issue_relates_to`.
- `word_stats` counts how common each word is. It serves the search by words for a source that has no embedding yet.

## Backfill

`scripts/backfill.py` reads the old pull requests and issues of a repository from GitHub (`GitHubClient`, with the httpx adapter) and saves each as an event, as if GitHub had sent it (`backfill_delivery`). It adds a job for each, so the workers do the rest. `BackfillPullRequests`, `BackfillIssues` and the links backfill are the use cases. The script follows the rate limit of GitHub and works in batches (`--limit`). The `ETag` of each page keeps a second run cheap.

## Evaluation

The service has golden data, to measure the quality and the speed of the search without a guess:

| Data | Made by | Measured by |
| :-- | :-- | :-- |
| `eval/queries/*.yaml`: queries with the items that are the right answer | By hand | `scripts/evaluate-search.py` (recall@k, MRR, p50 and p95) |
| `eval/links/*.yaml`: the links that GitHub records | `scripts/export-links.py` | `scripts/evaluate-related.py` (recall@10 and MRR of the related list) |
| `eval/duplicates/*.parquet`: an item and the item that it repeats | `scripts/export-duplicates.py` | Nothing yet. It is for the later "find possible duplicates" feature |
| `eval/labels/*.sample.parquet`: a sample of items and their labels | `scripts/export-labels.py`, then `scripts/sample-labels.py` | Nothing yet. It is for a later label classifier |

`scripts/benchmark.py` measures the requests each second and the latency of `/search`.

A rebuild of `pull_requests` keeps the search rows, because embedding is slow. The rebuild writes the same pull requests again, and the checks of the foreign key wait until the end of its transaction. Run `scripts/index-pull-requests.py` after it, to index the pull requests whose title or body changed. Use `--rebuild` to make the whole table again.

## What is not here yet

- The listener still calls the `DeliveryStore` port directly. A `ReceiveDelivery` use case is planned.
- No check that the domain does not import a framework (the plan names import-linter).
- No search for possible duplicates. The golden data exists (`eval/duplicates/`), the feature does not.
- A very selective filter that the planner cannot serve with the btree or the GIN index can still make the HNSW scan stop early (`hnsw.max_scan_tuples`, 20,000), and give fewer results than the limit (ADR 0018).
