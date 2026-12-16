# 0014. Related lists cover both kinds, and a change refreshes its neighbours

- Status: Accepted
- Date: 2026-12-16

This ADR supersedes [0011](0011-related-pull-requests-are-computed-in-a-job.md).

## Context

`/find-related` answers for issues and pull requests, with candidates of both kinds ([0013](0013-one-search-for-issues-and-pull-requests.md)). The reranker takes about 4 seconds for 20 candidates, so the default list is computed before the request. A list was computed again only when the text of its own item changed. So the list of an issue would never show a pull request that fixes it and comes later.

## Decision

- **The default list has both kinds.** The repository of the source, 20 candidates, reranked, the best 10. A target is (`kind`, `id`), in the table `related_items`. The header stays on the search table of each kind.
- **A related job for each kind.** `related` for a pull request and `issue_related` for an issue. The job of the item is added when the item was embedded.
- **A change refreshes its neighbours.** When the job of an item computed a list for a new or changed text, it adds a refresh job (`{"refresh": true}`) for each item in the old and the new list.
- **A refresh job computes a current list again, and adds no more jobs.** It leaves an item with no current list to the job of that item.
- **As before:** only IDs and scores are stored; the titles and the states are read when the list is read; the store answers only the default request, and only when the stored hash is the hash of the current text; `scripts/compute-related.py` makes the lists that are missing or old.

## Consequences

- A new pull request shows in the list of an issue, if the issue is in the list of the pull request. Similarity is not the same in both directions, so some lists are not updated.
- One new item can cause about 10 to 20 more computations in the workers. They use the reranker that live requests also use. A backfill costs more. The jobs of one item merge ([0008](0008-job-order-and-batching-by-key.md)).
- The old table `pull_request_related_items` stays, unused, so that older code still runs. A later migration can drop it.

## Alternatives

- **Compute a mixed list in each request.** Always current, but each default request takes seconds.
- **Store a list of the same kind only.** No refresh is necessary for the main case, but the default answer does not show a fix for an issue.
- **Compute all the lists when one item changes.** Always current, but one edit costs many reranker runs.

## Revisit when

The links that GitHub records between issues and pull requests (for example "closes") are stored. Then they can say which lists to refresh.
