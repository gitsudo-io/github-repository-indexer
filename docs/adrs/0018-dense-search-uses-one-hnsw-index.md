# 0018. The dense search uses one HNSW index, over a table of the embeddings

- Status: Accepted
- Date: 2026-12-17

This ADR replaces the decision "the dense part compares all the candidates" of [0013](0013-one-search-for-issues-and-pull-requests.md). The other decisions of 0013 stay.

## Context

The dense part of `/search` and of `/find-related` ordered the items by cosine distance over the view `items_index`. A query that orders by distance over a view cannot use an HNSW index, so it read every vector. With 24,038 items, one query took 62 ms or more, and the service did 16 to 28 requests each second. The time grows with the number of items.

A benchmark of the same vectors showed the cost of this. With an HNSW index, pgvector found 99.7% of the exact results in about 2 ms, and did 450 requests each second for one client and 2,200 to 2,700 for 4 to 16 clients. Qdrant, with the same vectors, gave about the same speed at the same recall. pgvector needed enough `shared_buffers` to keep the index in memory. The setting `ef_search` must be more than the limit: at `ef_search` 40 and a limit of 50, the recall was 0.78.

A filter does not work with an HNSW index as it does with a btree index. The scan finds the nearest vectors first, and the filter removes the ones that do not match. With `hnsw.iterative_scan`, the scan goes on until enough rows pass, up to `hnsw.max_scan_tuples` (20,000). A filter that few items pass can make the scan stop early.

A first version of this decision kept the state and the labels in the item tables, and tested them for each candidate that the scan found. We measured it on 60 source items. A filter on two labels (`bug` and `performance`) gave only 93% of the results at limit 50, in 145 ms. A rare label took 42 ms at limit 50, and a label in one repository took 56 ms. The planner could not know how many items pass such a test, so it always chose the HNSW scan.

## Decision

- **One table holds the embeddings and the columns of every filter.** `item_embeddings` has `kind`, `id`, `repository_id`, `state`, `label_ids` and `embedding`, with the primary key (`kind`, `id`). It has no foreign key, because `id` points to one of two tables. `label_ids` is the sorted list of the IDs of the labels of the item. An ID does not change when a label is renamed.
- **It has three indexes.** An HNSW index (`vector_cosine_ops`, `m = 16`, `ef_construction = 100`) on `embedding`, a btree index on (`repository_id`, `kind`), and a GIN index on `label_ids`. The table has `fillfactor = 80`, so that a change of state is an update in the same page, without a new entry in the HNSW index.
- **It is a projection, and the code keeps it current.**
  - The indexers write it with the search row, in one transaction, and copy the repository, the state and the label IDs from the item tables. The embedding moved out of `pull_request_search` and `issue_search`. These tables keep `content_hash`, so the check for old rows does not change.
  - The projection of an item (the job, and `scripts/rebuild-tables.py`) copies the same three values after it writes the item and its label links. It reads them from the item tables, so an event that is not newer cannot undo a newer state. It writes a row only when a value is different.
- **The dense query reads this table only.** All the filters are conditions on its columns: `repository_id`, `kind`, `state`, and `label_ids && ids` for each label name. The adapter turns the name of the repository and the names of the labels into IDs first, in separate queries. With values in the query, the planner knows how many rows pass the filter. It uses the HNSW index when most items pass. When few pass, it uses the btree index or the GIN index and sorts those rows, so the answer is exact. A label name can belong to labels of more than one repository, so the test for one name uses all the IDs of the name. An item must pass the test of each name. A name with no label gives no result.
- **Each search sets the scan.** In one transaction, `hnsw.ef_search` is the bigger of 100 and twice the number of results, up to 1,000. `hnsw.iterative_scan` is `relaxed_order`. `plan_cache_mode` is `force_custom_plan`, because a generic plan does not use the index. A `MATERIALIZED` CTE holds the scan, and the outer query sorts the results again, because `relaxed_order` is not exactly in order. The hits are read from `items_index` by key, with `CROSS JOIN LATERAL (... WHERE kind = ranked.kind AND id = ranked.id OFFSET 0)`. A plain join made the planner build the whole view (a full scan of both item tables, 24,039 rows) and match the hits against it. `OFFSET 0` keeps the planner from flattening the subquery, so it makes one lookup by primary key for each hit.
- **The results are approximate** when the planner uses the HNSW index. They can differ a little from the exact top `k`.

## Consequences

- On 100 stored items, the recall against the exact query was 0.99 to 1.00 for limits 10 and 50, in 12 cases: no filter, a repository, state open, state closed, issues that are open, six cases with labels (a common label, a label with a state, a rare label, a label of 621 items, a label in one repository, and two labels), and a label that does not exist (no result, as the exact query). Every search gave all the results that the exact query gave. A search of similar items took 3 to 25 ms at the median in these cases (5 to 7 ms for most of them), except the label that does not exist (1 ms). The slowest are a common label at limit 50 (25 ms) and state open at limit 50 (19 ms): the planner sorts all the rows that pass the filter. The old query took more than 60 ms.
- The filters on labels are exact and take 1 to 3 ms when few items have the label, in a test on a copy of the data.
- A filter that few items pass, and that no btree or GIN index serves, can still make the HNSW scan stop at `hnsw.max_scan_tuples` and give too few results. With the columns and the indexes of this table, we did not find such a case.
- The dense part and the reading of the hits now grow slowly with the number of items. We checked this with `EXPLAIN (ANALYZE)` on the real statements of `similar` and of `/search` (22 cases): no plan scans an item table in full to read the hits. The last step took 19 to 38 ms with the plain join, and 2 to 5 ms with the lateral join. The median time of a whole statement went from 23 ms to 8 ms, in single runs. A first version of this decision used the plain join, and its text said that it read the hits by key, but it did not: the plan showed a full scan.
- A change of state or labels writes the row of `item_embeddings` too. The job does it, and the rebuild script does it. In a test of 200 one-row updates, one update took 0.5 ms with `fillfactor = 80` and 2.5 ms with the default.
- The two copies of the state and the labels can differ from the item tables if some other code writes `pull_requests`, `issues` or their label links. A test compares them after each kind of write.
- A migration moves the embeddings. A restore needs a dump of the two search tables from before it.
- The index uses memory. Postgres with the default `shared_buffers` (128 MB) is slower with a high `ef_search` than with 2 GB.

## Alternatives

- **Keep the exact search over the view.** Simple and exact, but it is slow, and slower for each new item.
- **Keep the state and the labels in the item tables, and test them for each candidate.** This was the first version. It needs no writes for a change of state, but it was slower and gave too few results for a filter that few items pass (see Context).
- **Store the names of the labels, not the IDs.** The test is simpler (`@>` with the names). But a rename of a label would leave the old name in every row until the next event of the item.
- **A materialized view of the embeddings.** It can have an HNSW index. But a refresh runs the whole query and builds the index again (31 seconds for 24,037 vectors), it is not incremental, new items are missing until the next refresh, and it keeps a second copy of the vectors.
- **Search each search table and merge.** It uses the HNSW indexes, but each query is longer and has the filters twice.
- **Qdrant.** The benchmark showed no gain that is worth a second service: about the same speed at the same recall, and Qdrant was faster only for an exact search and for a small repository under load. A second store also needs its own writes and its own backup.

## Revisit when

The number of items is 100 times bigger, or the writes of the state and the labels become a cost. Then look at a partial HNSW index, or at a separate table for the filter columns.
