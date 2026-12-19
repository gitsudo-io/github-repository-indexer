# 0013. One search for issues and pull requests, over a view

- Status: Accepted. The decision "the dense part compares all the candidates" is replaced by [0018](0018-dense-search-uses-one-hnsw-index.md).
- Date: 2026-12-16

## Context

Issues have their own tables ([0012](0012-issues-have-their-own-tables.md)). `/search` must find issues and pull requests, in one ranked list. The reciprocal rank fusion of a hybrid search needs one ranking of all the candidates.

## Decision

- **A view shows both kinds as one set.** `items_index` is a `UNION ALL` of the two kinds with their search data, and `item_labels` links their labels. The tables stay the source.
- **An item is (`kind`, `id`).** The two kinds have separate ID spaces, so the queries, the ports and the API use both.
- **`/search` searches both kinds by default.** `kind=pull_request` or `kind=issue` limits it.
- **The dense part compares all the candidates.** An order by distance over a view does not use the HNSW indexes. The result is exact, and fast enough for the number of items that we have.
- **The reranker tasks name both kinds.**

## Consequences

- The lexical part uses the GIN index of each table. The condition must be a value (a scalar subquery), not a join with the words of the query.
- The time of the dense part grows with the number of items.
- A caller that only wants pull requests must now send `kind=pull_request`.
- The new task text changed the reranked results. On the labelled queries, the recall at 3 of hybrid search with rerank went from 0.829 to 0.784, and the MRR did not change. The other variants did not change.

## Alternatives

- **Search each search table and merge.** It uses the HNSW indexes, but each query is longer and has the filters twice.
- **One table for both kinds.** See [0012](0012-issues-have-their-own-tables.md).
- **Search pull requests only by default.** No change for current callers, but a user who does not know the parameter never sees an issue.

## Revisit when

The dense part is too slow. Then search each search table separately for the nearest items, and merge.
