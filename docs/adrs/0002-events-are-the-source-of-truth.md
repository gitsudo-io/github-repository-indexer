# 0002. Events are the source of truth; tables are projections

- Status: Accepted
- Date: 2026-12-14

## Context

The service receives GitHub webhooks and keeps a picture of the repository (owners, repositories, labels, pull requests) in Postgres. A webhook payload has the whole pull request, but GitHub does not send events in a promised order, can send one again, and keeps the old deliveries for only about three days. We also expect to change what we store as the model grows (for example, new columns that search needs). If the tables were the only copy of the data, each change of the model would lose information, and a bug in the code would damage the data with no way back.

## Decision

The raw deliveries are the source of truth. The other tables are projections, and we can delete and recreate them at any time.

- **`webhook_events`** has one row for each verified delivery: the headers, the body exactly as received (`bytea`), and the body as JSON (`payload`). The primary key is the delivery ID, so the store is idempotent: a redelivery does not make a second row. We never edit or delete these rows in normal work.
- **Projections** (`repository_owners`, `repositories`, `labels`, `pull_requests`, `pull_request_labels`) are written from the events by one SQL module, `pull_request_sql.py`. Two things use it, so they write the same rows:
  - the **live projector**, after the webhook saves a delivery;
  - the **rebuild script**, `scripts/rebuild-tables.py`, which empties tables and replays all the events in the order of the `updated_at` of each pull request.
- **A failing projection never loses an event.** The delivery is saved first, and the rebuild repairs the table later.
- **Data that has no event is not a projection.** A backfill of old pull requests, if we add one, must save a synthetic event for each one. Then a rebuild keeps them.

## Consequences

- A new column or a changed rule needs only a migration and a rebuild. We do not write one-time data fixes.
- We can reset the database during the prototype. The files of the file store, loaded with `scripts/local-redelivery.py`, bring the events back.
- **Missed events are lost.** If the service is not running when GitHub sends an event, and nobody redelivers it within about three days, a table stays wrong (for example, a pull request stays `open` after it was merged). The live projection and the rebuild cannot fix this.
- The events grow without limit. This is fine for now. A later stage may need to compact or archive old events.
- A projection is only as good as the event. Some data is not in any event (for example, the changed file paths). It needs the GitHub API, and then it needs its own rule.
- `webhook_events.status` is not used yet: it stays `received`.

## Alternatives

- **Tables as the source of truth, written by the webhook handler.** It is simpler, but a bug or a model change damages the only copy.
- **A message broker or an event store product.** More to run, and Postgres does what we need at this size.

## Revisit when

The size of `webhook_events` becomes a problem, or we need a source of data that has no events and that we cannot make events for.
