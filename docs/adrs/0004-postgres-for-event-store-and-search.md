# 0004. Postgres for the event store and the search

- Status: Accepted
- Date: 2026-12-14

## Context

The service needs an event store and a search index with two kinds of search: full text and dense vectors. A common design uses a separate engine for the search, for example Qdrant for the vectors. For a prototype we have one developer, a few repositories, and a corpus of thousands of pull requests, not millions. Each extra service must be run, backed up, kept in step with the others, and started in the tests.

## Decision

Postgres is the event store and the search index, for the prototype.

- **Event store and projections:** built (see [0002](0002-events-are-the-source-of-truth.md)).
- **Search:** one derived table, `pull_request_search`, with a generated `tsvector` column and a GIN index (lexical search), and a pgvector `vector(1024)` column with an HNSW index (dense search). A hybrid query joins the two result lists with reciprocal rank fusion (RRF). We do not use a dedicated search engine (decided 2026-12-14). **Not built yet.**
- **The search sits behind a port:** `SearchBackend` (see [0001](0001-hexagonal-architecture-with-protocol-ports.md)). A benchmark harness (not built yet) runs the same queries against each adapter. So a decision to move to another engine is a measurement, not an argument.
- **Docker image:** the compose Postgres must be an image with the pgvector extension (for example `pgvector/pgvector:pg17`; check the tag when we make the change). CI uses the same image. This comes with the search: the compose file has a plain Postgres today.

## Consequences

- One database to run, to reset and to test. A search result and the data that it shows come from one transaction, and filters (repository, state, labels) are SQL joins. The search table keeps no copy of names, state or labels.
- **The lexical ranking is not BM25.** Postgres full-text ranking (`ts_rank_cd`) has no inverse document frequency over the whole corpus. It is good enough for a prototype. A BM25 extension for Postgres is a candidate for the benchmark.
- pgvector limits: an HNSW index supports up to 2000 dimensions, and our model has 1024. The index uses memory and takes time to build on a large table.
- Search and writes share one server. A heavy backfill or a slow query can slow the webhook endpoint. We accept this for now.

## Alternatives

- **Qdrant (or another vector engine) plus Postgres.** Better vector performance at scale, built-in hybrid search in some engines. It adds a service, and a second copy of the data that can go out of step. We do not have the scale that needs it.
- **SQLite.** We considered it at the start and chose Postgres, with plain SQL migrations.
- **A hosted search service.** Cost and a new dependency, with no gain at this size.

## Revisit when

A benchmark shows that Postgres misses a target for recall or latency, the corpus grows by about two orders of magnitude, or search load slows the webhook endpoint.
