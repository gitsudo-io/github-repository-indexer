# 0020. Backfill jobs have their own queue, and the job queue has stricter rules

- Status: Accepted
- Date: 2026-12-31

This ADR changes parts of [0007](0007-jobs-in-postgres-and-projection-in-the-job.md) and [0008](0008-job-order-and-batching-by-key.md): the number of attempts, the delay, and what happens to a done job. The rest of both stays.

## Context

A backfill ran in `scripts/backfill.py`. A large repository takes a long time, and the reader of a rate limit, a network error or a closed terminal had to start the script again. A run had no record. The `jobs` table kept each done job, kept no error of a failed job, and added the same pending job many times (a redelivery, a rerun, or many refresh jobs of one item). A worker whose lease had ended could still complete or release a job that another worker had claimed. The `repobud` project, which does the same kind of work, uses a queue table for backfills and one for indexing.

## Decision

- **A second queue, `backfill_jobs`.** A job is one repository: what to read, `since` and a limit. The row is also the run: it has the list and the page to read next. There is no table of runs.
- **A separate process does them** (`scripts/backfiller.py`). It reads the issues and then the pull requests, one page at a time, and queues each item as a synthetic event with a job ([0002](0002-events-are-the-source-of-truth.md)). It saves the progress after each page. `scripts/backfill.py --queue` adds a job.
- **One running job for each repository.** The same request that is pending or running is not added again.
- **Claims are counted.** A change of a claimed job names its claim, so an old worker changes nothing. This is true for both queues (in `jobs`, the count is `attempts`).
- **Retries.** A failed job waits 1 minute, doubled for each failure, at most 1 hour. It becomes `failed` after 8 tries. A backfill job counts the tries since its last saved page. A repository that GitHub does not show (401, 403 without a rate limit, 404) fails at once. The error is kept in `last_error`.
- **A done job is deleted.**
- **An identical pending job is added once.** Identical means the same kind, key, delivery and payload. `repobud` keeps one pending job for each item. We cannot: our jobs name events, and two events of one item can carry different data. A claim already takes all the jobs of a key in one batch.

## Consequences

- A backfill continues at the saved page after a stop, a crash or a long rate limit, with no person.
- Someone must run the backfiller.
- The `jobs` table holds only the work to do and the failed jobs. There is no history of done work.
- A job that cannot work is tried for about 2 hours before it is `failed`, not for 1 minute.
- A queued backfill reads no links and uses no ETags. `scripts/backfill.py` without `--queue` still does both.
- There is no priority: a large backfill still delays the webhooks that arrive during it.

## Alternatives

- **One table for both queues.** A backfill job has progress and runs for a long time; an item job is one of a batch. The columns and the claim rules differ.
- **Run the backfill in the service.** A restart of the service (also `--reload`) would stop it each time.
- **One pending job for each item, with a list of deliveries.** It merges more, but changes the job, the port and each handler.

## Revisit when

A backfill delays webhooks too much (then a priority), or a person needs the history of done jobs.
