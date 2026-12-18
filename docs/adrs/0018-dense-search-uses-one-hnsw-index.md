# 0018. The dense search uses one HNSW index, over a table of the embeddings

- Status: Accepted
- Date: 2026-12-17

This ADR replaces the decision "the dense part compares all the candidates" of [0013](0013-one-search-for-issues-and-pull-requests.md). The other decisions of 0013 stay.

## Context

The dense part of `/search` and of `/find-related` ordered the items by cosine distance over the view `items_index`. A query that orders by distance over a view cannot use an HNSW index, so it read every vector. With 24,038 items, one query took 62 ms or more, and the service did 16 to 28 requests each second. The time grows with the number of items.

A benchmark of the same vectors showed the cost of this. With an HNSW index, pgvector found 99.7% of the exact results in about 2 ms, and did 450 requests each second for one client and 2,200 to 2,700 for 4 to 16 clients. Qdrant, with the same vectors, gave about the same speed at the same recall. pgvector needed enough `shared_buffers` to keep the index in memory. The setting `ef_search` must be more than the limit: at `ef_search` 40 and a limit of 50, the recall was 0.78.

## Decision

- **One table holds the embeddings.** `item_embeddings` has `kind`, `id`, `repository_id` and `embedding`, with the primary key (`kind`, `id`). It has one HNSW index (`vector_cosine_ops`, `m = 16`, `ef_construction = 100`) and a btree index on (`repository_id`, `kind`). It has no foreign key, because `id` points to one of two tables.
- **It is a projection, and the indexers write it.** `save()` of each search index writes the search row and the embedding in one transaction. The embedding moved out of `pull_request_search` and `issue_search`. These tables keep `content_hash`, so the check for old rows does not change. The view `items_index` reads the embedding from the new table.
- **The table has only what never changes for an item**: its kind and its repository. The state and the labels change with events that the indexers do not see, so the query reads them from the item tables, after the index scan.
- **The dense query reads the table, not the view.** It orders by distance and takes the best `k`. The repository name becomes an ID first, in a separate query, so that the planner knows the size of the repository and chooses the HNSW index or the btree index. The final join to `items_index` uses the key only.
- **Each search sets the scan.** In one transaction, `hnsw.ef_search` is the bigger of 100 and twice the number of results, up to 1,000. `hnsw.iterative_scan` is `relaxed_order`, so a filter does not leave too few results. `plan_cache_mode` is `force_custom_plan`, because a generic plan does not use the index. A `MATERIALIZED` CTE holds the scan, and the outer query sorts the results again, because `relaxed_order` is not exactly in order.
- **The results are approximate.** They can differ a little from the exact top `k`.

## Consequences

- On 100 stored items, the new query had a recall of 0.987 to 0.995 against the exact query, for limits 10 and 50, with no filter, with a repository, with a kind and with a state. The time of a query was about 14 to 21 ms at the median in all these cases. The old query took more than 60 ms.
- The time of the dense part now grows slowly with the number of items.
- A very selective filter can make the scan stop early: `hnsw.max_scan_tuples` is 20,000. The planner then chooses the btree index or a full scan for a small repository, and the result is exact.
- A check on a copy of the schema showed that a filter on labels does a full scan with an exact result, about 55 ms. We did not measure it again with the final query.
- A migration moves the embeddings. A restore needs a dump of the two search tables from before it.
- The indexers write one more table. A rebuild of the search rows (`--rebuild`) must also delete the rows of `item_embeddings` for its kind.
- The index uses memory. Postgres with the default `shared_buffers` (128 MB) is slower with a high `ef_search` than with 2 GB.

## Alternatives

- **Keep the exact search over the view.** Simple and exact, but it is slow, and slower for each new item.
- **A materialized view of the embeddings.** It can have an HNSW index. But a refresh runs the whole query and builds the index again (31 seconds for 24,037 vectors), it is not incremental, new items are missing until the next refresh, and it keeps a second copy of the vectors.
- **Search each search table and merge.** It uses the HNSW indexes, but each query is longer and has the filters twice.
- **Qdrant.** The benchmark showed no gain that is worth a second service: about the same speed at the same recall, and Qdrant was faster only for an exact search and for a small repository under load. A second store also needs its own writes and its own backup.

## Revisit when

The number of items is 100 times bigger, or a filter on state or labels is common and slow. Then keep `state` in `item_embeddings`, or add a partial index.
