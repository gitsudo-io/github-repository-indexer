# 0016. The dispatcher claims jobs only for a free worker

- Status: Accepted
- Date: 2026-12-16

## Context

In [0009](0009-pykka-actors-behind-a-port.md), the dispatcher sends a key to the worker `hash(key) % N`, and it claims until no key is left. The batches then wait in the mailboxes of the workers. The lease of a job ([0007](0007-jobs-in-postgres-and-projection-in-the-job.md)) starts at the claim. With thousands of jobs, the leases end while the jobs wait. The jobs are claimed again, and after the maximum of attempts they are `failed`, even if no worker started them.

## Decision

This replaces the routing of [0009](0009-pykka-actors-behind-a-port.md). Its other decisions stay.

- The dispatcher claims only when a worker is free. It gives the whole claim (up to `max_keys` keys) to that worker.
- A worker tells the dispatcher when its batch is finished.
- A key can go to any worker. The order and the exclusion of a key come from the claim rules in [0008](0008-job-order-and-batching-by-key.md): a key that runs is not claimed again.

## Consequences

- The jobs that wait stay `pending` in the table. A lease is only as long as the work of one batch.
- At most `N` batches are claimed, so the service stops and reloads after the current batches.
- A batch that is longer than the lease is still claimed again, and `max_keys` must stay small enough. Another free worker can take it, so two workers can then do the same keys at the same time. The check of the update time in the projection ([0003](0003-idempotent-upserts-for-projections.md)) keeps the data correct, but the work is done twice.

## Alternatives

- **Keep the routing by hash and claim when all the workers are free.** A slow worker then stops the others.
- **A longer lease, or a lease that the worker renews.** A longer lease only moves the limit. A renewal is more code, and the mailboxes still hold thousands of jobs.
