# 0008. The database orders the jobs by key, and a worker takes them in batches

- Status: Accepted
- Date: 2026-12-14

## Context

Webhooks arrive in parallel and in any order. A pull request can get two events in a short time (for example `opened`, then `ready_for_review`). Two workers must not process one pull request at the same time. A worker that handles the two events one by one would embed the same text twice. The order of arrival at a worker is not the order of the events, so a mailbox or an in-memory queue cannot give the order (see [0003](0003-order-independent-pull-request-projection.md)).

## Decision

The jobs table gives the exclusion, and the projection guard gives the order. A worker never depends on the order in which jobs reach it.

- **Key.** A key is a `kind` and a `key` together. For the kind `pull_request`, the `key` is the ID of the pull request. The same number in two kinds is two keys, so the IDs of two kinds never block each other.
- **One key, one worker.** A claim takes a key only if no job with that key is `running`. The claims run one at a time: each claim first takes a Postgres advisory lock (`pg_advisory_xact_lock`) for the length of its transaction. `FOR UPDATE SKIP LOCKED` alone is not enough, because it locks rows and not keys: two claims could lock different jobs of one key, and both would take the key. The exclusion that lasts while a job runs comes from the `running` status and the lease in the table, not from the lock. Two processes never work on one key at the same time.
- **Per-key batch.** A claim takes all the pending jobs of each key it chooses, and sets them to `running` with a lease.
- **Newest event only.** For each key, the worker projects the newest event (by the `updated_at` of the pull request, then `received_at`). The older events in the batch change nothing, because of the guard in 0003. A rebuild from all events gives the same rows.
- **Cross-key batch.** One claim takes up to `max_keys` different keys (a setting). The worker embeds the new or changed texts of all the keys in one call, and then saves them. A key whose text has the same `content_hash` is not embedded.
- **Debounce.** After a wake-up, the dispatcher waits a short time before it claims, so a burst of events lands in one batch. The default is 100 ms, and it is a setting.
- **Complete by ID.** A worker completes the jobs it claimed, not "all jobs with this key". A job that arrives while its key runs stays `pending`, and the next claim takes it.
- **Failure.** If a batch fails, the worker retries each key alone, so one bad text does not stop the others. A failed key gets one more attempt and a later run time (backoff). After the maximum it is `failed`. A failed key does not block later jobs of the same key, because the guard makes a later job safe. A `running` job whose lease ended (a crash) is released.

## Consequences

- Order and exclusion hold with many processes, not only inside one.
- A burst of events for one pull request makes one embedding.
- Many pull requests at once (a backfill) make full batches, which is much faster on the model.
- A batch that fails costs a retry of each key alone. This is slower but isolates the bad input.
- A job for a key can run before an older job of the same key has finished its retry. This is safe only because of the guard in 0003. A new kind of projection must have the same property, or it needs strict order.

## Alternatives

- **One job at a time (no batching).** Simple, but it embeds the same pull request again for each event, and it wastes the model on small calls.
- **An advisory lock for each key.** The lock ends with the transaction of the claim, but the job runs for much longer, so it cannot give the exclusion.
- **A table with one row for each key, locked with `SKIP LOCKED`.** Claims can then run at the same time, but it is one more table to keep in step.
- **Strict order for each key, with blocking on failure.** It is safe for any projection, but one bad job stops all later jobs of its key.

## Revisit when

A projection cannot use the guard of 0003, the batches are too big for the memory of the model, or the claims are so many that the one lock slows them. Then a table with one row for each key is the next step.
