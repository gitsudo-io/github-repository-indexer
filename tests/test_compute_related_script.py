"""`scripts/compute-related.py`, with fakes."""

import asyncio

from fakes import (
    FakeReranker,
    HashEmbedder,
    InMemoryRelatedItemsStore,
    InMemorySearchBackend,
    SearchDocument,
)
from postgres_support import load_script

from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.domain.search import ItemKind

script = load_script("compute-related.py")
EMBEDDER = HashEmbedder(64)


def doc(id_: int, title: str) -> SearchDocument:
    [vector] = asyncio.run(EMBEDDER.embed_documents([title]))
    return SearchDocument(id_, id_, title, "Body", "open", "a/one", (), vector)


class Setup:
    def __init__(self) -> None:
        self.backend = InMemorySearchBackend(
            [doc(1, "Retry the webhook"), doc(2, "Retry webhook handler"), doc(3, "Build image")]
        )
        self.store = InMemoryRelatedItemsStore()
        self.store.current = {
            d.key: IndexablePullRequest(d.id, d.title, d.body).content_hash
            for d in self.backend.documents
        }
        self.lines: list[str] = []

    def run(self, *, rebuild: bool = False) -> tuple[int, int]:
        return asyncio.run(
            script.compute_all(
                self.backend, self.store, FakeReranker(), rebuild=rebuild, write=self.lines.append
            )
        )


def test_it_computes_the_lists_that_are_missing_and_then_does_nothing() -> None:
    setup = Setup()

    assert setup.run() == (3, 0)
    assert {id_ for _, id_ in setup.store.lists} == {1, 2, 3}
    assert setup.run() == (0, 0)


def test_it_computes_again_the_list_of_a_pull_request_whose_text_changed() -> None:
    setup = Setup()
    setup.run()
    setup.backend.documents[1].title = "A new title"
    setup.store.current[ItemKind.PULL_REQUEST, 2] = IndexablePullRequest(
        2, "A new title", "Body"
    ).content_hash

    assert setup.run() == (1, 0)
    assert setup.run() == (0, 0)


def test_rebuild_computes_every_list_again() -> None:
    setup = Setup()
    setup.run()

    assert setup.run(rebuild=True) == (3, 0)


def test_one_failure_does_not_stop_the_others() -> None:
    setup = Setup()
    setup.store.indexed = {
        (ItemKind.PULL_REQUEST, 1),
        (ItemKind.PULL_REQUEST, 3),
    }

    assert setup.run() == (2, 1)
    assert any("pull_request 2" in line and line.startswith("error") for line in setup.lines)
