# 0012. Issues have their own tables and services, and share the infrastructure

- Status: Accepted
- Date: 2026-12-15

## Context

The service indexes pull requests. We add issues. An issue and a pull request share one sequence of numbers in a repository, and they are alike: a title, a body, a state, labels, an author, and the same search. But they are two kinds of thing. They have different IDs (the ID of an issue is not the ID of the pull request with the same number), different fields (a pull request has a branch, a draft flag and a merge time; an issue has a reason for its close), and different events (`issues` and `pull_request`).

The infrastructure for pull requests is already generic in what it does: the job queue and its runner ([0007](0007-jobs-in-postgres-and-projection-in-the-job.md), [0008](0008-job-order-and-batching-by-key.md), [0009](0009-pykka-actors-behind-a-port.md)), the embedder, the reranker ([0010](0010-reranking-is-opt-in-for-search.md)), the delivery stores, and the tables of the owners, the repositories and the labels.

## Decision

- **Separate domain objects, services, tables and migrations for issues.** `IssueSnapshot`, `IssueProjection`, `ProcessIssueEvents`, the tables `issues` and `issue_labels` (and later `issue_search`), each with its own migrations. We copy the shape of the pull request code, and we do not make the pull request code generic. The code that reads or writes a pull request is not changed to handle an issue.
- **Shared infrastructure.** The `jobs` table and the runner (an issue job is a new kind, `issue`, with its own handler), the `Embedder`, the `Reranker`, `Delivery`, the delivery stores and readers, the GitHub client, and the tables `repository_owners`, `repositories` and `labels`. An issue and a pull request of one repository write the same repository row and the same label rows, with the same rule as before: a row changes only if the event is not older ([0003](0003-order-independent-pull-request-projection.md)).
- **The events are still the source of truth** ([0002](0002-events-are-the-source-of-truth.md)). The tables of issues are projections of the `issues` events. A delivery of an `issues` event is saved in its own folder, `deliveries/issues/{action}/`.
- **No check across the two kinds.** GitHub never gives one number to an issue and a pull request of the same repository. The database checks that a number is unique inside each table, and not across the two.
- **Shared code is moved out only where the two kinds really are the same.** The readers for the owner, the repository, the labels and the times (`domain/event_fields.py`), and the SQL for the owner, the repository and the labels (`repository_sql.py`).

## Consequences

- Each kind of item can change on its own. A new field of pull requests does not touch issues.
- Some code is the same twice (the parser, the projection, the indexing service). A fix in one must be made in the other. Tests that run on both kinds, and a test that the Python hash and the SQL hash of the text agree for both, limit the risk.
- A search or a related list that mixes the two kinds needs a query over two tables, and the list of related items needs a way to name the kind of an item. That work is for later stages.
- The key of a job is the ID of its issue. The queue is unique for each kind and key, so an issue job and a pull request job never meet.

## Alternatives

- **One table for both, with a `kind` column.** One code path and a simple mixed search, but the fields that only one kind has become nullable columns, the IDs of the two kinds can clash, and every query needs a filter.
- **Make the pull request code generic by kind first.** Less code in the end, but one large change to code that works, before any issue works.

## Revisit when

The two kinds grow more alike than different, or the copied code is a burden. Then we can extract the shared parts, one at a time, and keep the tables.
