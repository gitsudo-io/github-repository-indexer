# 0007. Jobs in a Postgres table; the projection and the indexing run in a job

- Status: Accepted
- Date: 2026-12-14

## Context

[0006](0006-webhook-handling-rules.md) puts the projection inside the webhook request and says to move it to a worker if it becomes slow. The indexing of a pull request is slow: it embeds the text with a model. It cannot run in the request. The projection and the indexing must also see the events in a safe way (see [0003](0003-order-independent-pull-request-projection.md)). It is simpler if both run in the same place.

We already have Postgres as the event store (see [0004](0004-postgres-for-event-store-and-search.md)). A separate broker (Redis, RabbitMQ, a cloud queue) adds a service to run, back up and start in the tests.

## Decision

- **A `jobs` table in Postgres is the queue.** The table is not only for pull requests. A job has a `kind` (what to do) and a `key` (the ID of the thing it works on). It has the `delivery_id` of its event, or a `payload` for a job with no event. It has a status (`pending`, `running`, `done`, `failed`), a count of attempts, a time to run after, and a lease time. The kind `pull_request` is the only one now, and the runner has one handler for each kind.
- **Save the event and the job in one transaction.** A `pull_request` delivery makes one row in `webhook_events` and one row in `jobs`, or neither. Other events are saved and get no job.
- **The job does the projection and the indexing.** The job updates the owner, repository, label and pull request tables, and then updates `pull_request_search`. The webhook request does neither. It answers `202` after it saves the event and the job.
- **This replaces rule 6 of 0006 only.** The other rules of 0006 stay: verify the signature first, save the delivery before anything else, and never lose the payload. A failing job never changes the answer to GitHub, because the event is safe in `webhook_events`.
- **Ports.** The queue is a port, `JobQueue`. The Postgres adapter is its first adapter. A fake keeps the tests free of a database (see [0001](0001-hexagonal-architecture-with-protocol-ports.md)).

## Consequences

- The request is short and does not depend on the embedding model.
- The tables and the search index are now behind the webhook by a short time. A search can miss a pull request for a moment after its event. We accept this.
- A job that fails leaves the event in the store. The rebuild scripts and a retry both fix it.
- The queue and the events share one database, one backup and one transaction. If we outgrow this, the `JobQueue` port lets us change the adapter.
- A person must run the worker. Without it, the jobs stay `pending`. `/readyz` should show this later.

## Alternatives

- **Keep the projection in the request and only index in a job.** Two places write the data, and the order of the work needs more care.
- **A broker (Redis, RabbitMQ).** More services, and the event and the job are no longer in one transaction.
- **Poll `webhook_events` for new events (no `jobs` table).** It has no place for attempts, leases or retry times.

## Revisit when

The jobs are many (thousands each minute), or we need more than one database.
