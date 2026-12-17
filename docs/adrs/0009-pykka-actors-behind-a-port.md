# 0009. Pykka actors run the jobs, behind a port

- Status: Accepted (the routing of keys is superseded by [0016](0016-claim-jobs-only-for-a-free-worker.md))
- Date: 2026-12-14

## Context

The worker needs concurrency. A dispatcher wakes up on a timer or on a signal, claims jobs, and gives them to workers. A worker runs for a long time (the embedding model) and must not block the web server. The code is plain Python with threads for the blocking parts (the model, the sync database pool). We want a small framework, not a large one, and we want the rest of the code to stay free of it (see [0001](0001-hexagonal-architecture-with-protocol-ports.md)).

## Decision

- **Pykka for the actors.** It is small and uses threads. An actor handles one message at a time. We use one `Dispatcher` actor and N `Worker` actors (a setting; the default is 2).
- **Routing.** The dispatcher sends a key to the worker `hash(key) % N`. The same key always goes to the same worker. This keeps the order inside one process. The guarantee of order across processes comes from the claim rules in [0008](0008-job-order-and-batching-by-key.md), not from the actors.
- **Wake-up.** The webhook handler sends a `tell` to the runner. It never waits for an actor. A timer also wakes the dispatcher, so a missed signal or a job that was released is not lost.
- **Behind a port.** `JobRunner` has `start`, `notify` and `stop`. `JobRunnerPykkaAdapter` is the only module that imports Pykka. The domain and the services do not know about actors. A synchronous `InlineJobRunner` runs the jobs in the tests, with no threads.
- **The use case is plain.** `ProcessPullRequestEvents` takes a batch and uses ports. It runs the same with Pykka, with the inline runner, or in a script.
- **Threads and event loops.** Pykka uses threads. The queue is a sync port, and the actors call it from their own threads with a sync psycopg pool. The use case and the other ports are async, so each worker thread has its own event loop and makes its own handler in it (with its own async pool). A handler can then hold things that belong to one loop. The embedder is shared by all the workers, so it uses a thread lock, not an asyncio lock. The web handlers keep their own async pool.
- **Where it runs.** `python -m indexer.worker` runs the actors in their own process. The app can also start them, as a setting.

## Consequences

- We can replace Pykka (with threads, a process pool or asyncio) by writing one adapter. No other code changes.
- The actors keep no data that we cannot lose. All the state is in `jobs`, so a crash loses nothing but the work in progress.
- The embedder is shared by the workers, and it has its own lock (see the adapter). The model, not the actors, limits the speed, so N stays small.
- We add one dependency. Pykka is small and has been stable for years.
- Actor mailboxes are not durable and not ordered across processes. We do not rely on them for either.

## Alternatives

- **A thread pool and a loop (no framework).** Less code to depend on. We would write the mailbox and the routing ourselves.
- **asyncio tasks.** The model call blocks, so we would need an executor anyway. It also mixes the worker with the web server loop.
- **Celery, RQ or Dramatiq.** They need a broker, and they own the queue that we keep in Postgres (see [0007](0007-jobs-in-postgres-and-projection-in-the-job.md)).

## Revisit when

We need more than one machine for the workers with shared routing, or Pykka stops being maintained.
