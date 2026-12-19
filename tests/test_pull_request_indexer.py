"""Tests of the `PullRequestIndexer` use case, with the fakes (no database, no model)."""

import asyncio
from dataclasses import replace

from fakes import HashEmbedder, InMemoryPullRequestSearchIndex

from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.services.pull_request_indexer import PullRequestIndexer


def make() -> tuple[InMemoryPullRequestSearchIndex, PullRequestIndexer]:
    index = InMemoryPullRequestSearchIndex()
    index.pull_requests = {
        1: IndexablePullRequest(1, "Fix the login bug", "The OAuth token is stale."),
        2: IndexablePullRequest(2, "Add dark mode", None),
        3: IndexablePullRequest(3, "Update the docs", ""),
    }
    return index, PullRequestIndexer(index, HashEmbedder())


def test_all_new_pull_requests_are_indexed_in_batches() -> None:
    index, indexer = make()
    assert asyncio.run(indexer.run(batch_size=2)) == 3
    assert sorted(index.indexed) == [1, 2, 3]


def test_the_vector_is_the_vector_of_the_text() -> None:
    index, indexer = make()
    asyncio.run(indexer.run())
    expected = asyncio.run(HashEmbedder().embed_documents([index.pull_requests[1].text]))[0]
    assert index.indexed[1][1] == expected


def test_a_second_run_does_nothing() -> None:
    _, indexer = make()
    asyncio.run(indexer.run())
    assert asyncio.run(indexer.run()) == 0


def test_a_changed_title_or_body_is_indexed_again() -> None:
    index, indexer = make()
    asyncio.run(indexer.run())
    index.pull_requests[1] = replace(index.pull_requests[1], title="Fix the logout bug")
    index.pull_requests[2] = replace(index.pull_requests[2], body="Dark colors.")
    assert asyncio.run(indexer.run()) == 2
    assert index.indexed[1][0].title == "Fix the logout bug"


def test_the_text_is_the_title_then_the_body() -> None:
    item = IndexablePullRequest(1, "Title", "Body")
    assert item.text == "Title\n\nBody"
    assert IndexablePullRequest(1, "Title", None).text == "Title"
    assert IndexablePullRequest(1, "Title", "").text == "Title"


def test_the_hash_changes_with_the_text() -> None:
    a = IndexablePullRequest(1, "Title", "Body")
    assert a.content_hash == IndexablePullRequest(2, "Title", "Body").content_hash
    assert a.content_hash != IndexablePullRequest(1, "Title", "Other").content_hash


def test_run_for_indexes_only_the_listed_pull_requests_in_batches() -> None:
    index, indexer = make()

    assert asyncio.run(indexer.run_for([3, 1], batch_size=1)) == 2
    assert sorted(index.indexed) == [1, 3]
    assert asyncio.run(indexer.run()) == 1
    assert sorted(index.indexed) == [1, 2, 3]


def test_run_for_leaves_alone_a_current_pull_request_and_an_unknown_id() -> None:
    index, indexer = make()
    asyncio.run(indexer.run_for([1]))
    vector = index.indexed[1][1]

    assert asyncio.run(indexer.run_for([1, 99])) == 0
    assert index.indexed[1][1] == vector
    assert asyncio.run(indexer.run_for([])) == 0
