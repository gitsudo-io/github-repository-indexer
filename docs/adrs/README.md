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
| [0001](0001-hexagonal-architecture-with-protocol-ports.md) | Hexagonal architecture: ports are `Protocol`s | Draft |
| [0002](0002-events-are-the-source-of-truth.md) | Events are the source of truth; tables are projections | Draft |
| [0003](0003-order-independent-pull-request-projection.md) | The pull request projection does not depend on the order of the events | Draft |
| [0004](0004-postgres-for-event-store-and-search.md) | Postgres for the event store and the search | Draft |
| [0005](0005-plain-sql-migrations.md) | Plain SQL migrations, edited in place while we can reset | Draft |
| [0006](0006-webhook-handling-rules.md) | Webhook handling rules | Draft |
