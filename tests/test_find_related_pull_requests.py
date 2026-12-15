"""`FindRelatedPullRequests`, with a fake backend and a fake reranker."""

import asyncio
from collections.abc import Sequence

from fakes import FakeReranker, HashEmbedder, InMemorySearchBackend, SearchDocument

from indexer.domain.search import SearchFilters, SearchHit
from indexer.services.find_related_pull_requests import FindRelatedPullRequests

EMBEDDER = HashEmbedder(64)


def doc(id_: int, title: str, body: str | None = None, repository: str = "a/one") -> SearchDocument:
    [vector] = asyncio.run(EMBEDDER.embed_documents([title]))
    return SearchDocument(id_, id_, title, body, "open", repository, (), vector)


DOCUMENTS = [
    doc(1, "Retry the webhook handler", "It retries when the save fails"),
    doc(2, "Update the build image", "Newer base image"),
    doc(3, "Add retry logic to the webhook handler", "It retries when the save fails"),
    doc(4, "Retry the webhook", "retry", repository="b/two"),
]


def find(
    service: FindRelatedPullRequests, number: int = 1, **kwargs: object
) -> list[SearchHit] | None:
    return asyncio.run(service.find("a/one", number, **kwargs))  # pyright: ignore[reportArgumentType]


def numbers(hits: list[SearchHit] | None) -> list[int]:
    assert hits is not None
    return [hit.number for hit in hits]


class RecordingReranker(FakeReranker):
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.sizes: list[int] = []

    async def score(self, query: str, documents: Sequence[str]) -> list[float]:
        self.queries.append(query)
        self.sizes.append(len(documents))
        return await super().score(query, documents)


def test_an_unknown_pull_request_gives_none() -> None:
    service = FindRelatedPullRequests(InMemorySearchBackend(DOCUMENTS), FakeReranker())

    assert find(service, 99) is None


def test_it_searches_the_repository_of_the_pull_request_by_default() -> None:
    service = FindRelatedPullRequests(InMemorySearchBackend(DOCUMENTS))

    assert 4 not in numbers(find(service))
    assert 4 in numbers(find(service, any_repository=True))
    assert numbers(find(service, filters=SearchFilters(repository="b/two"))) == [4]


def test_it_never_gives_the_pull_request_itself() -> None:
    service = FindRelatedPullRequests(InMemorySearchBackend(DOCUMENTS), FakeReranker())

    assert 1 not in numbers(find(service))


def test_without_a_reranker_the_order_of_the_search_stays() -> None:
    service = FindRelatedPullRequests(InMemorySearchBackend(DOCUMENTS))

    hits = find(service)

    assert hits is not None
    assert numbers(hits)[0] == 3
    assert all(hit.rerank_score is None for hit in hits)
    assert numbers(
        find(
            FindRelatedPullRequests(InMemorySearchBackend(DOCUMENTS), FakeReranker()), rerank=False
        )
    ) == numbers(hits)


def test_the_reranker_sorts_the_candidates_and_sets_the_rerank_score() -> None:
    reranker = RecordingReranker()
    service = FindRelatedPullRequests(InMemorySearchBackend(DOCUMENTS), reranker)

    hits = find(service)

    assert hits is not None
    assert all(hit.rerank_score is not None for hit in hits)
    scores = [hit.rerank_score or 0.0 for hit in hits]
    assert scores == sorted(scores, reverse=True)
    assert numbers(hits)[0] == 3
    assert reranker.queries[0].startswith("Retry the webhook handler")  # the text of the source


def test_the_limit_and_the_candidates_are_honoured() -> None:
    reranker = RecordingReranker()
    service = FindRelatedPullRequests(InMemorySearchBackend(DOCUMENTS), reranker)

    hits = find(service, limit=1, candidates=2)

    assert len(hits or []) == 1
    assert reranker.sizes == [2]
