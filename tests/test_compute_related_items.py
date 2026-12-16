"""`ComputeRelatedItems` and the stored lists, with fakes. No database, no model."""

import asyncio
from collections.abc import Sequence
from datetime import timedelta

from fakes import (
    FakeReranker,
    HashEmbedder,
    InMemoryJobQueue,
    InMemoryRelatedItemsStore,
    InMemorySearchBackend,
    SearchDocument,
)

from indexer.domain.job import RELATED_JOB, RELATED_JOBS, Job
from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.domain.search import ItemKind
from indexer.services.compute_related_items import ComputeRelatedItems
from indexer.services.find_related_items import (
    CACHED_CANDIDATES,
    FindRelatedItems,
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
        self.store = InMemoryRelatedItemsStore()
        self.finder = FindRelatedItems(self.backend, self.reranker, self.store)
        self.compute = ComputeRelatedItems(
            ItemKind.PULL_REQUEST, self.backend, self.store, self.finder
        )

    def run(self, *keys: int):
        jobs = [Job(i + 1, RELATED_JOB, key, None, None, 1) for i, key in enumerate(keys)]
        return asyncio.run(self.compute.process(jobs))

    def stored(self, key: int):
        return asyncio.run(self.store.get(ItemKind.PULL_REQUEST, key))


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
    finder = FindRelatedItems(Setup().backend, FakeReranker())

    assert asyncio.run(finder.cached("a/one", 1, limit=5)) is None


# ---- refresh jobs: a change of one item reaches the lists of others ----

ISSUE = ItemKind.ISSUE
PR = ItemKind.PULL_REQUEST


def issue(id_: int, title: str) -> SearchDocument:
    [vector] = asyncio.run(EMBEDDER.embed_documents([title]))
    return SearchDocument(id_, 100 + id_, title, "Retries it", "open", "a/one", (), vector, ISSUE)


class Both:
    """The handlers of both kinds, with one queue for the refresh jobs."""

    def __init__(self) -> None:
        self.backend = InMemorySearchBackend([issue(1, "Retry the webhook handler")])
        self.store = InMemoryRelatedItemsStore()
        self.queue = InMemoryJobQueue()
        finder = FindRelatedItems(self.backend, FakeReranker(), self.store)
        self.handlers = {
            kind: ComputeRelatedItems(kind, self.backend, self.store, finder, self.queue)
            for kind in ItemKind
        }

    def own_job(self, kind: ItemKind, key: int) -> None:
        job = Job(1, RELATED_JOBS[kind], key, None, None, 1)
        assert asyncio.run(self.handlers[kind].process([job])).failed == ()

    def run_queue(self) -> list[tuple[str, int]]:
        ran = []
        while jobs := self.queue.claim(100, timedelta(minutes=1)):
            for job in jobs:
                kind = next(k for k, name in RELATED_JOBS.items() if name == job.kind)
                assert job.payload == {"refresh": True}
                assert asyncio.run(self.handlers[kind].process([job])).failed == ()
                ran.append((job.kind, job.key))
            self.queue.complete([job.id for job in jobs])
        return ran

    def related(self, kind: ItemKind, key: int) -> list[tuple[ItemKind, int]]:
        stored = asyncio.run(self.store.get(kind, key))
        assert stored is not None
        return [(hit.kind, hit.id) for hit in stored.hits]


def test_a_later_pull_request_reaches_the_list_of_its_issue() -> None:
    both = Both()
    both.own_job(ISSUE, 1)
    assert both.related(ISSUE, 1) == []

    both.backend.documents.append(doc(2, "Retry the webhook handler when the save fails"))
    both.own_job(PR, 2)

    assert both.related(PR, 2) == [(ISSUE, 1)]
    assert both.run_queue() == [("issue_related", 1)]  # and the refresh adds no more jobs
    assert both.related(ISSUE, 1) == [(PR, 2)]


def test_a_second_job_for_the_same_text_adds_no_refresh_job() -> None:
    both = Both()
    both.backend.documents.append(doc(2, "Retry the webhook handler"))
    both.own_job(PR, 2)
    both.run_queue()

    both.own_job(PR, 2)

    assert both.run_queue() == []


def test_a_refresh_leaves_an_item_without_a_current_list_to_its_own_job() -> None:
    both = Both()
    both.backend.documents.append(doc(2, "Retry the webhook handler"))

    both.own_job(PR, 2)  # the issue has no list yet
    both.run_queue()

    assert asyncio.run(both.store.get(ISSUE, 1)) is None
