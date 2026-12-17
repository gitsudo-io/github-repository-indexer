# 0015. Recorded links come first in find-related

- Status: Accepted
- Date: 2026-12-16

## Context

`/find-related` ranks by similarity ([0014](0014-related-lists-cover-both-kinds-and-are-refreshed.md)). Sometimes we know that two items are related: GitHub records that a pull request closes an issue (from a closing keyword, or a link made by hand), and that two issues "relate to" each other. Similarity can miss such a pair.

## Decision

- **The links are a projection of events** ([0002](0002-events-are-the-source-of-truth.md)), in the table `item_links`. A link names its items by repository and number, so the two items can arrive in any order.
- **Closing keywords are read from the body** of the pull request, when it targets the default branch. This needs no GitHub token and no request. Links that only GitHub knows are read from GitHub and saved as events.
- **The links are added when the list is read.** Linked items come first and have a `link` field. The stored lists keep the similarity only, so a link that changes needs no reranker run.

## Consequences

- A recorded link always shows, whatever its similarity, and it is current.
- A linked item has no score if the search did not find it.
- The parser is our copy of the rules of GitHub, and can differ from it.

## Alternatives

- **Write the links into the stored lists.** A job would have to run for each change of a link, and the list would be old until it ran.
- **Ask GitHub for each pull request event.** It has the hand-made links too, but the service would need a token and a request for each event.
