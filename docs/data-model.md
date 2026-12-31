# Data model

This document describes the tables and the views of the Postgres database. The schema is in `db/migrations/`. If this document and the migrations do not agree, the migrations are correct.

## Overview

The data moves in one direction. Each webhook delivery becomes a row of `webhook_events`. Jobs read the events and write the tables of repositories, pull requests, issues and links. The indexers then write the search data.

```mermaid
flowchart LR
    GH[GitHub] -->|webhooks, backfill| E[webhook_events]
    E --> J[jobs]
    J --> P["Projections<br>repository_owners, repositories, labels,<br>pull_requests, issues, item_links"]
    P --> S["Search data<br>pull_request_search, issue_search,<br>item_embeddings"]
    S --> R[related_items]
    P --> W["word_stats,<br>word_stats_repositories"]
```

The diagram below shows the relations between the tables. A solid line is a foreign key. A dotted line is a relation that the code keeps, with no foreign key.

```mermaid
erDiagram
    repository_owners ||--o{ repositories : owns
    repositories ||--o{ labels : has
    repositories ||--o{ pull_requests : has
    repositories ||--o{ issues : has

    pull_requests ||--o{ pull_request_labels : has
    labels ||--o{ pull_request_labels : on
    issues ||--o{ issue_labels : has
    labels ||--o{ issue_labels : on

    pull_requests ||--o| pull_request_search : "search data"
    issues ||--o| issue_search : "search data"
    pull_requests ||..o| item_embeddings : "kind, id"
    issues ||..o| item_embeddings : "kind, id"

    pull_requests ||..o{ related_items : "kind, id"
    issues ||..o{ related_items : "kind, id"
    repositories ||..o{ item_links : "repository_id, number"
    repositories ||..o{ word_stats : counts
    repositories ||..o| word_stats_repositories : counts

    webhook_events ||..o{ jobs : delivery_id

    pull_request_search ||--o{ pull_request_related_items : "old, not used"
    pull_requests ||--o{ pull_request_related_items : "old, not used"
```

Terms in this document:

- **Item:** a pull request or an issue. The key of an item is (`kind`, `id`), where `kind` is `pull_request` or `issue`. The two kinds have separate ID spaces.
- **Projection:** a table that we can delete and make again from another table.
- **IDs:** the `id` of an owner, a repository, a label, a pull request or an issue is the numeric ID from GitHub. It does not change when a name changes.

## Events and jobs

### `webhook_events`

One row for each delivery that the service received and verified, with the exact body. The key is `delivery_id`, so a redelivery adds no row. This table is the source of the projections.

The column `status` has the value `received` for each row. No code changes it at this time.

- **Written by:**
  - `POST /webhooks/github`.
  - `scripts/backfill.py` and `scripts/backfiller.py`, which save synthetic events.
  - `scripts/local-redelivery.py`, which loads saved delivery files.
- **Read by:**
  - The job workers.
  - `scripts/rebuild-tables.py`.

### `jobs`

The queue of the work that the workers do (ADR 0007, ADR 0008, ADR 0020). A done job is deleted, and a failed job keeps its error in `last_error`. Identical pending jobs are one job. A job has a `kind` and a `key`. Jobs with the same kind and key do not run at the same time. `delivery_id` names the event of the job, if it has one.

| `kind` | `key` | Work |
| :-- | :-- | :-- |
| `pull_request` | ID of the pull request | Project the newest event, then embed the text |
| `issue` | ID of the issue | The same, for an issue |
| `links` | ID of the repository | Record the links that GitHub reports |
| `related` | ID of the pull request | Compute the related list |
| `issue_related` | ID of the issue | The same, for an issue |

- **Written by:**
  - `POST /webhooks/github` and `scripts/backfill.py`. Each saves the event and its job in one transaction.
  - The `pull_request` and `issue` workers, which add the `related` and `issue_related` jobs.
  - The job runner, which changes the status and deletes the done jobs.
- **Read by:** the job runner.

### `backfill_jobs`

The queue of the backfills (ADR 0020). One row is one run for one repository: what to read (`issues`, `pull_requests`, `since`, `item_limit`), the status (`pending`, `running` or `failed`), and the progress (`progress_kind`, `progress_cursor`, `progress_queued`). `claim` counts the claims, and `failures` the failed tries since the last saved page. A done job is deleted.

- **Written by:** `scripts/backfill.py --queue` and `scripts/backfiller.py`.
- **Read by:** `scripts/backfiller.py`.

## Repositories and labels

### `repository_owners`

The users and organizations that own repositories.

- **Written by:** the pull request and issue projections (job workers), and `scripts/rebuild-tables.py`.
- **Read by:** the view `items_index`, the search, the related lists, `scripts/refresh-word-stats.py` and `scripts/make-benchmark-queries.py`.

### `repositories`

The repositories. Each one has an owner.

- **Written by:** the pull request and issue projections, and `scripts/rebuild-tables.py`.
- **Read by:** the same readers as `repository_owners`.

### `labels`

The labels of the repositories. `name` is not unique: a label that is deleted and made again gets a new ID, and the old row stays.

- **Written by:** the pull request and issue projections, and `scripts/rebuild-tables.py`. The `label` events of GitHub are saved, but nothing projects them.
- **Read by:** the search (label filter) and `scripts/export-labels.py`.

## Pull requests and issues

### `pull_requests`

One row for each pull request. `number` is unique in a repository. The column `tsv` is made by the database from `title` and `body`, for the lexical search.

- **Written by:** the `pull_request` worker and `scripts/rebuild-tables.py`. An event changes a row only if it is not older than the row.
- **Read by:**
  - The indexer and `scripts/index-pull-requests.py`.
  - The view `items_index`.
  - The related lists and the word counts.
  - `scripts/make-benchmark-queries.py` and `scripts/export-labels.py`.

### `pull_request_labels`

The labels of each pull request. A projection replaces all the rows of a pull request with the list in the event.

- **Written by:** the `pull_request` worker and `scripts/rebuild-tables.py`.
- **Read by:** the view `item_labels`, and the update of `item_embeddings.label_ids`.

### `issues`

One row for each issue, with its own `tsv` column. An issue and a pull request of a repository share one sequence of numbers.

- **Written by:** the `issue` worker and `scripts/rebuild-tables.py`.
- **Read by:**
  - The indexer and `scripts/index-issues.py`.
  - The view `items_index`.
  - The related lists and the word counts.
  - `scripts/export-labels.py`.

### `issue_labels`

The same as `pull_request_labels`, for issues.

- **Written by:** the `issue` worker and `scripts/rebuild-tables.py`.
- **Read by:** the view `item_labels`, and the update of `item_embeddings.label_ids`.

### `item_links`

The links between items: `closes` (a pull request closes an issue) and `relates_to` (two issues). A link uses a repository and a number, not IDs, so it can name an item that we do not have yet. `origin` is `body` (a closing keyword in the body of a pull request) or `github`. A removed link stays, with `removed` set.

- **Written by:**
  - The `pull_request` worker (the `body` links).
  - The `links` worker (the `github` links).
  - `scripts/rebuild-tables.py --table links`.
- **Read by:**
  - `GET /find-related` and `scripts/find-related.py`.
  - `scripts/backfill.py --kind links`, to find what changed.

## Search data

### `pull_request_search`

For each indexed pull request: the hash of the embedded text (`content_hash`), the time (`indexed_at`), and the header of its related list (`related_content_hash`, `related_computed_at`). The embedding is in `item_embeddings`.

- **Written by:**
  - The `pull_request` worker and `scripts/index-pull-requests.py`. With `--rebuild`, the script deletes the rows first.
  - The `related` worker and `scripts/compute-related.py` (the related header only).
- **Read by:** the view `items_index` and the related lists.

### `issue_search`

The same as `pull_request_search`, for issues.

- **Written by:** the `issue` worker, `scripts/index-issues.py`, the `issue_related` worker and `scripts/compute-related.py`.
- **Read by:** the view `items_index` and the related lists.

### `item_embeddings`

One embedding (1024 numbers) for each indexed item, with one HNSW index for both kinds (ADR 0018). It also has `repository_id`, `state` and `label_ids`, so a filtered search reads one table.

- **Written by:**
  - The indexers (workers, `scripts/index-pull-requests.py`, `scripts/index-issues.py`), with the search row, in one transaction.
  - The projections and `scripts/rebuild-tables.py`, which update `state` and `label_ids`.
  - The index scripts with `--rebuild`, which delete the rows of their kind.
- **Read by:** the dense search and the view `items_index`.

### `word_stats`

For each repository and word: the number of items that have the word (`ndoc`) and the number of times that it occurs (`nentry`). The counts are a snapshot.

- **Written by:** `scripts/refresh-word-stats.py` only. Run it by hand, for example after a backfill.
- **Read by:** the related search, for a source item with no embedding.

### `word_stats_repositories`

For each repository: the number of items that were counted and the time of the count.

- **Written by:** `scripts/refresh-word-stats.py`.
- **Read by:** the related search, with `word_stats`.

## Related items

### `related_items`

The stored list of the items that are most like an item (ADR 0014). Both the source and the target can be of either kind. `rank` 1 is the best.

- **Written by:** the `related` and `issue_related` workers, and `scripts/compute-related.py`.
- **Read by:** `GET /find-related`.

### `pull_request_related_items`

The old related lists, for pull requests only. `related_items` replaced it (migration `0011`). Nothing writes it or reads it. A later migration can drop it.

## Views

A view keeps no data.

### `items_index`

All pull requests and issues as one set: `kind`, `id`, `repository_id`, `number`, `title`, `body`, `state`, `updated_at`, `tsv`, `content_hash`, `embedding`, `indexed_at` and `repository` (`owner/name`). An item that is not indexed has a NULL `embedding`.

- **Made from:** `pull_requests`, `issues`, `pull_request_search`, `issue_search`, `item_embeddings`, `repositories` and `repository_owners`.
- **Read by:**
  - The search: `/search`, `/find-related`, `scripts/find-related.py`, `scripts/compute-related.py` and the evaluation scripts.
  - The related lists and links.
  - `scripts/export-labels.py`.

### `item_labels`

The labels of all items: `kind`, `id`, `label_id`.

- **Made from:** `pull_request_labels` and `issue_labels`.
- **Read by:** the search and `scripts/export-labels.py`.

## Migrations

### `migrations`

The list of the applied migration files, with their size and hash. `scripts/migrate-db.py` makes this table, writes it and reads it. Do not change an applied migration: add a new one.
