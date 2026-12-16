# 0011. Related pull requests are computed in a job, when the title or the body changes

- Status: Superseded by [0014](0014-related-lists-cover-both-kinds-and-are-refreshed.md)
- Date: 2026-12-15

## Context

`/find-related` finds the pull requests that are like one pull request. It searches for candidates (the stored embedding and the words of the pull request), and a reranker puts the candidates in order ([0010](0010-reranking-is-opt-in-for-search.md)). The search takes about 0.1 second. The reranker takes about 4 seconds for 20 candidates, and the first call loads the model. A client should not wait for this each time, and the answer for a pull request does not change until its text changes.

The service already has the data to know when the text changes. `pull_request_search.content_hash` is the SHA-256 of the title and the body that were embedded, and `PullRequestSearchIndex.stale_for` compares it with the current text. A webhook for a label, a state, a review, or a second delivery of the same text does not change it ([0007](0007-jobs-in-postgres-and-projection-in-the-job.md)).

## Decision

- **A second kind of job, `related`.** The key is the ID of the pull request. The job of the first kind (`pull_request`) adds a `related` job for each pull request that it embedded, and only for those. So a related list is computed only when the title or the body is new or changed. A separate job keeps the slow reranker, and its failures and retries, apart from the projection and the embedding. The queue already runs one job at a time for each key, and it merges the jobs of a key ([0008](0008-job-order-and-batching-by-key.md)).
- **The list is stored with its hash.** The header is two columns of `pull_request_search`: `related_content_hash` and `related_computed_at`. It is not on `pull_requests`: a rebuild of that table deletes all its rows, and a list is slow to make again. The items are in `pull_request_related_items` (rank, related ID, score, rerank score). A hash with no items means "computed, and nothing is related". The job does nothing when the stored hash is the hash of the current text.
- **Only IDs and scores are stored.** The title and the state of a related pull request change after the list is computed. The route reads them from `pull_requests` each time, so they are current.
- **The store serves only the default request.** The repository of the pull request, no `state`, `rerank=true`, the default 20 candidates, and at most 10 results. The route also checks that the stored hash is the hash of the current text. Any other request is computed at once. The response has a `cached` field.
- **A port for the store.** `RelatedPullRequestsStore` is a port ([0001](0001-hexagonal-architecture-with-protocol-ports.md)), with a Postgres adapter and an in-memory fake.
- **A script repairs and refreshes.** `scripts/compute-related.py` makes the lists that are missing or old, and `--rebuild` makes all of them again.

## Consequences

- A default `/find-related` request takes about 0.1 second after the job ran, and it shows which path answered.
- An edit of the title or the body costs one reranker run (a few seconds) in a worker, not in a request. A label or a state change costs nothing.
- The list of pull request A is not computed again when another pull request B changes, even if B would now belong in the list of A. Only the list of the changed pull request is recomputed. `scripts/compute-related.py --rebuild` refreshes all the lists. The lists can be a little old for the pull requests that did not change themselves.
- If the job cannot be added after the embedding was saved, the error is logged and the list is missing until the script runs. The first job is not tried again for this, because it has nothing left to embed.
- A rebuild of `pull_request_search` (`index-pull-requests.py --rebuild`) deletes the lists too. This is right: new embeddings need new lists.
- The service has two rerankers in memory when both `/search` (with `rerank`) and `/find-related` are used: they have different tasks. The jobs share the reranker of `/find-related`.

## Alternatives

- **Compute in the request.** Simple, but each request takes seconds, and the same work repeats.
- **Compute in the first job, after the embedding.** One job kind less, but a slow reranker holds the projection of the next pull requests, and a failure of the reranker would fail the embedding job and try it again.
- **Store the full hits (title, state, snippet).** One read, but the title and the state can be old, and nothing would recompute the list when only the related pull request changed.
- **A header on `pull_requests`.** Its rows are deleted and written again by a rebuild, so every list would be computed again.
- **Compute the lists of all the pull requests when one changes.** The lists are always current, but one edit costs many reranker runs.

## Revisit when

The reranker is fast enough (a faster model or a GPU) to compute the answer in the request, or the old lists are a problem for the users. Then we can drop the store, or add a job that computes the other lists when a pull request changes.
