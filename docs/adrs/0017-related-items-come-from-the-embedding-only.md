# 0017. The candidates of related items come from the embedding only

- Status: Accepted
- Date: 2026-12-17

## Context

`SearchBackend.similar` gives the candidates of `/find-related` ([0014](0014-related-lists-cover-both-kinds-and-are-refreshed.md)). It fused two lists: the cosine similarity of the embeddings, and a word search with all the words of the source joined with OR. In a repository of 23,646 items, that word query matched about 22,000 of them, and one search took about 3 seconds.

We measured 100 recorded `closes` links of `astral-sh/uv` (200 directions), with no reranker:

| Candidates from | Recall@10 | Recall@50 | MRR@10 | Seconds for each search |
| --- | --- | --- | --- | --- |
| All words and embedding | 0.730 | 0.860 | 0.244 | 2.88 |
| 15 words by TF-IDF and embedding | 0.730 | 0.870 | 0.363 | 0.93 |
| 15 words, none in more than 20% of the items, and embedding | 0.745 | 0.870 | 0.396 | 1.07 |
| Embedding only | 0.805 | 0.880 | 0.509 | 0.72 |

## Decision

`similar` compares only the embeddings. The score is the cosine similarity. `/search` does not change.

A source with no embedding is found by words instead: the 15 words that it has most often. The counts in `word_stats` leave out a word that only one item has, and a word that is in more than 20% of the items of the repository. The 20% rule applies only if at least 15 words stay, so that a small repository keeps its words.

## Consequences

- The search is faster, and in this measurement the linked item is higher in the list.
- A source with no embedding has candidates from words. The counts are a snapshot: a new word is left out until the next refresh. This word choice was not measured: the table above ranks the words by TF-IDF. Without counts, the words that the source has most are used.
- An exact term that only the two items have, such as an error code, no longer brings them together. A term after the first 1,024 tokens is not seen.
- The stored lists keep the candidates of the old search until they are computed again.
- We did not measure with the reranker, or on `relates_to` links, or on other large repositories.

## Alternatives

- **Choose the words by TF-IDF.** Better than all the words, but not better than no words, in the measurement.
- **BM25.** It needs an extension of Postgres. We did not measure it.
