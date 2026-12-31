# Architecture decision records

Short records of the design decisions that are hard to change, or that a new reader would question. An ADR says why. The code and `docs/architecture.md` say how. An ADR links to them and does not copy them. An ADR does not refer to the build plan: the plan changes, and an ADR must stay true without it.

## Format

- **Name:** `NNNN-short-title.md`. `NNNN` is the next four-digit number. A number is never used again.
- **Parts:** the title, then `Status` and `Date`, then `Context`, `Decision` and `Consequences`. When it helps, add `Alternatives` and `Revisit when`. Keep an ADR to about one page.
- **Status:** `Draft` (not agreed yet), `Accepted`, `Superseded by NNNN`, or `Rejected`.
- **Links:** an ADR refers only to earlier ADRs, never to later ones. A later ADR can refer back.
- **Change:** we do not edit the decision of an `Accepted` ADR. We write a new ADR that supersedes it, and we change the status of the old one. We can fix typos and add links.
- **Draft:** a `Draft` ADR can change in the branch where we write it. Before we push or merge a pull request, we look for `Draft` ADRs and decide if they become `Accepted`. An `Accepted` ADR on `main` is not edited (see Change).
- **Review:** an ADR goes through a pull request, like code. A pull request that makes a decision of this kind has its ADR in the same pull request.

## Index

| ADR | Title | Status |
| :-- | :-- | :-- |
| [0001](0001-hexagonal-architecture-with-protocol-ports.md) | Hexagonal architecture: ports are `Protocol`s | Accepted |
| [0002](0002-events-are-the-source-of-truth.md) | Events are the source of truth; tables are projections | Accepted |
| [0003](0003-order-independent-pull-request-projection.md) | The pull request projection does not depend on the order of the events | Accepted |
| [0004](0004-postgres-for-event-store-and-search.md) | Postgres for the event store and the search | Accepted |
| [0005](0005-plain-sql-migrations.md) | Plain SQL migrations, append-only | Accepted |
| [0006](0006-webhook-handling-rules.md) | Webhook handling rules | Superseded by 0007 |
| [0007](0007-jobs-in-postgres-and-projection-in-the-job.md) | Jobs in a Postgres table; the projection and the indexing run in a job | Accepted |
| [0008](0008-job-order-and-batching-by-key.md) | The database orders the jobs by key, and a worker takes them in batches | Accepted |
| [0009](0009-pykka-actors-behind-a-port.md) | Pykka actors run the jobs, behind a port | Accepted |
| [0010](0010-reranking-is-opt-in-for-search.md) | Reranking is an option of the search, and it is off by default | Accepted |
| [0011](0011-related-pull-requests-are-computed-in-a-job.md) | Related pull requests are computed in a job, when the title or the body changes | Superseded by 0014 |
| [0012](0012-issues-have-their-own-tables-and-share-the-infrastructure.md) | Issues have their own tables and services, and share the infrastructure | Accepted |
| [0013](0013-one-search-for-issues-and-pull-requests.md) | One search for issues and pull requests, over a view | Accepted (the dense part is replaced by 0018) |
| [0014](0014-related-lists-cover-both-kinds-and-are-refreshed.md) | Related lists cover both kinds, and a change refreshes its neighbours | Accepted |
| [0015](0015-recorded-links-come-first-in-find-related.md) | Recorded links come first in find-related | Accepted |
| [0016](0016-claim-jobs-only-for-a-free-worker.md) | The dispatcher claims jobs only for a free worker | Accepted |
| [0017](0017-related-items-come-from-the-embedding-only.md) | The candidates of related items come from the embedding only | Accepted |
| [0018](0018-dense-search-uses-one-hnsw-index.md) | The dense search uses one HNSW index, over a table of the embeddings | Accepted |
| [0019](0019-local-inference-uses-mlx-on-apple-hardware.md) | Local inference uses MLX on Apple hardware | Accepted |
| [0020](0020-backfill-jobs-and-job-queue-rules.md) | Backfill jobs have their own queue, and the job queue has stricter rules | Accepted |
