# 0010. Reranking is an option of the search, and it is off by default

- Status: Accepted
- Date: 2026-12-15

## Context

The search ([0004](0004-postgres-for-event-store-and-search.md)) finds candidates fast: the lexical, dense and hybrid modes take a few milliseconds in the database. A reranker (Qwen3-Reranker-0.6B) can put the best candidates in a better order. It reads the query and one document together, so it needs one model run for each pair. It cannot save work in advance, as the embedder does.

We measured it on the dev data (19 pull requests, 11 labelled queries, the first 3 results):

| Variant | Recall@3 | MRR | Time of a search |
| :-- | --: | --: | --: |
| hybrid | 0.848 | 0.909 | about 5 ms |
| hybrid with a reranker (10 candidates, 800 characters of body) | 0.871 | 0.955 | about 2 s |

The time is about 400 times more. The first reranked search also loads the model (about 5 to 7 seconds), and a reranked search needs the `embedding` extra, also in the `lexical` mode. The set is small and one person judged the labels, so the gain is a first signal, not a proof.

## Decision

- **An option, not a mode.** `/search` has a `rerank` field. It is `false` by default. A client that wants the better order, and accepts the time, sets it to `true`. The option works with all the modes.
- **What it does.** The search takes the best 10 results (or `limit`, if it is more), and the reranker scores them on the title and the first 800 characters of the body. The results are then in the order of `rerank_score` (0 to 1). `score` stays the score of the search, so a client can see both.
- **Where it lives.** `Reranker` is a port ([0001](0001-hexagonal-architecture-with-protocol-ports.md)). `RerankingSearchBackend` is a `SearchBackend` that wraps another one, so the evaluation harness measures it like any other variant. The use case chooses the backend for each request. If no reranker is configured, a search is never reranked.
- **The model loads on first use.** The service builds the reranker at start-up, but the model loads only when a request asks for `rerank`. A service that never reranks pays nothing.

## Consequences

- A plain search stays fast, needs no reranker model, and gives the same results as before.
- A client must ask for `rerank` to get the better order. The default can change later (see below), and a client that sets the value does not notice.
- The reranker cannot find a pull request that the first search missed. It only sorts the candidates. A better first search still matters.
- A reranked search uses the CPU or the GPU for seconds. A service with many such requests needs a limit or a queue. We do not have one.

## Alternatives

- **On by default.** The best order for all clients, but every search takes about 2 seconds, and a search without the `embedding` extra fails. We chose this first, and we changed it after we measured the time.
- **A separate endpoint or a `rerank` mode.** It keeps `/search` simple, but it repeats the filters and the other fields, and it does not combine with the three modes.
- **Rerank the whole corpus.** It is too slow: the cost grows with the number of pull requests.

## Revisit when

A larger and checked query set shows a clear gain, a faster model or a GPU brings the time near 100 ms, or the evaluation shows that clients do not set the option when they should. Then we can make `rerank` the default. A new ADR then supersedes this one.
