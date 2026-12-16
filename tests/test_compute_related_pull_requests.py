"""`ComputeRelatedPullRequests` and the stored lists, with fakes. No database, no model."""

import asyncio
from collections.abc import Sequence

from fakes import (
    FakeReranker,
    HashEmbedder,
    InMemoryRelatedPullRequestsStore,
    InMemorySearchBackend,
    SearchDocument,
)

from indexer.domain.job import RELATED_JOB, Job
from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.services.compute_related_pull_requests import ComputeRelatedPullRequests
from indexer.services.find_related_pull_requests import (
    CACHED_CANDIDATES,
    FindRelatedPullRequests,
)

EMBEDDER = HashEmbedder(64)


def doc(id_: int, title: str, body: str | None = "Retries it", repository: str = "a/one"):
    [vector] = asyncio.run(EMBEDDER.embed_documents([title]))
    return SearchDocument(id_, id_, title, body, "open", repository, (), vector)


class RecordingReranker(FakeReranker):
    def __init__(self) -> None:
        self.sizes: list[int] = []

    async def score(self, query: str, documents: Sequence[str]) -> list[float]:
        self.sizes.append(len(documents))
        return await super().score(query, documents)


class Setup:
    def __init__(self, documents: list[SearchDocument] | None = None) -> None:
        self.backend = InMemorySearchBackend(
            documents
            or [
                doc(1, "Retry the webhook handler"),
                doc(2, "Add retry to the webhook handler"),
                doc(3, "Update the build image"),
                doc(4, "Retry the webhook", repository="b/two"),
            ]
        )
        self.reranker = RecordingReranker()
        self.store = InMemoryRelatedPullRequestsStore()
        self.finder = FindRelatedPullRequests(self.backend, self.reranker, self.store)
        self.compute = ComputeRelatedPullRequests(self.backend, self.store, self.finder)

    def run(self, *keys: int):
        jobs = [Job(i + 1, RELATED_JOB, key, None, None, 1) for i, key in enumerate(keys)]
        return asyncio.run(self.compute.process(jobs))

    def stored(self, key: int):
        return asyncio.run(self.store.get(key))


def test_a_job_stores_the_reranked_list_of_the_same_repository() -> None:
    setup = Setup()

    result = setup.run(1)

    stored = setup.stored(1)
    assert result.done == (1,) and result.failed == ()
    assert stored is not None
    assert stored.hits[0].number == 2
    assert 4 not in [hit.number for hit in stored.hits]  # another repository
    assert 1 not in [hit.number for hit in stored.hits]
    assert all(hit.rerank_score is not None for hit in stored.hits)
    document = setup.backend.documents[0]
    assert (
        stored.content_hash == IndexablePullRequest(1, document.title, document.body).content_hash
    )


def test_the_reranker_reads_the_candidates_of_the_default_request() -> None:
    setup = Setup([doc(i, f"Retry the webhook handler {i}") for i in range(1, 40)])

    setup.run(1)

    assert setup.reranker.sizes == [CACHED_CANDIDATES]


def test_a_second_job_for_the_same_text_does_nothing() -> None:
    setup = Setup()
    setup.run(1)
    setup.reranker.sizes.clear()

    result = setup.run(1)

    assert result.done == (1,)
    assert setup.reranker.sizes == []


def test_a_new_title_makes_a_new_list() -> None:
    setup = Setup()
    setup.run(1)
    first = setup.stored(1)
    setup.backend.documents[0].title = "Something else about the build image"

    setup.run(1)

    second = setup.stored(1)
    assert first is not None and second is not None
    assert second.content_hash != first.content_hash
    assert setup.reranker.sizes  # the reranker ran again


def test_jobs_of_one_key_make_one_computation() -> None:
    setup = Setup()

    result = setup.run(1, 1)

    assert result.done == (1, 2)
    assert len(setup.reranker.sizes) == 1


def test_a_pull_request_that_does_not_exist_is_done() -> None:
    setup = Setup()

    result = setup.run(99)

    assert result.done == (1,) and result.failed == ()
    assert setup.stored(99) is None


def test_a_pull_request_that_is_not_indexed_fails_so_that_it_is_tried_again() -> None:
    setup = Setup()
    setup.store.indexed = set()  # no search rows

    result = setup.run(1, 2)

    assert result.failed == (1, 2) and result.done == ()


def test_cached_gives_the_stored_list_while_the_text_is_the_same() -> None:
    setup = Setup()
    setup.run(1)

    cached = asyncio.run(setup.finder.cached("a/one", 1, limit=5))

    assert cached is not None
    assert [hit.number for hit in cached] == [hit.number for hit in setup.stored(1).hits][:5]  # pyright: ignore[reportOptionalMemberAccess]


def test_cached_is_none_before_the_job_and_after_the_text_changed() -> None:
    setup = Setup()
    assert asyncio.run(setup.finder.cached("a/one", 1, limit=5)) is None
    setup.run(1)
    setup.backend.documents[0].body = "A new body"

    assert asyncio.run(setup.finder.cached("a/one", 1, limit=5)) is None
    assert asyncio.run(setup.finder.cached("a/one", 99, limit=5)) is None


def test_cached_is_none_without_a_store() -> None:
    finder = FindRelatedPullRequests(Setup().backend, FakeReranker())

    assert asyncio.run(finder.cached("a/one", 1, limit=5)) is None
