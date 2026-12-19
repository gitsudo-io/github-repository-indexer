"""Tests of the `IssueIndexer` use case and `IndexableIssue`, with the fakes (no database)."""

import asyncio
from dataclasses import replace

from fakes import HashEmbedder, InMemoryIssueSearchIndex

from indexer.domain.issue_search import IndexableIssue
from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.services.issue_indexer import IssueIndexer


def make() -> tuple[InMemoryIssueSearchIndex, IssueIndexer]:
    index = InMemoryIssueSearchIndex()
    index.issues = {
        1: IndexableIssue(1, "The parser fails on tabs", "A tab in a key is an error."),
        2: IndexableIssue(2, "Add a JSON output", None),
        3: IndexableIssue(3, "Update the docs", ""),
    }
    return index, IssueIndexer(index, HashEmbedder())


def test_all_new_issues_are_indexed_in_batches() -> None:
    index, indexer = make()
    assert asyncio.run(indexer.run(batch_size=2)) == 3
    assert sorted(index.indexed) == [1, 2, 3]


def test_a_second_run_does_nothing() -> None:
    _, indexer = make()
    asyncio.run(indexer.run())
    assert asyncio.run(indexer.run()) == 0


def test_a_changed_title_or_body_is_indexed_again() -> None:
    index, indexer = make()
    asyncio.run(indexer.run())
    index.issues[1] = replace(index.issues[1], title="The parser fails on spaces")
    index.issues[2] = replace(index.issues[2], body="Print the result as JSON.")
    assert asyncio.run(indexer.run()) == 2


def test_the_text_is_the_title_then_the_body() -> None:
    assert IndexableIssue(1, "Title", "Body").text == "Title\n\nBody"
    assert IndexableIssue(1, "Title", None).text == "Title"
    assert IndexableIssue(1, "Title", "").text == "Title"


def test_an_issue_and_a_pull_request_with_the_same_text_have_the_same_hash() -> None:
    issue = IndexableIssue(1, "Title", "Body")
    pull_request = IndexablePullRequest(1, "Title", "Body")
    assert issue.content_hash == pull_request.content_hash
    assert issue.content_hash != IndexableIssue(1, "Title", "Other").content_hash


def test_run_for_indexes_only_the_listed_issues_in_batches() -> None:
    index, indexer = make()

    assert asyncio.run(indexer.run_for([3, 1], batch_size=1)) == 2
    assert sorted(index.indexed) == [1, 3]
    assert asyncio.run(indexer.run()) == 1
    assert sorted(index.indexed) == [1, 2, 3]


def test_run_for_leaves_alone_a_current_issue_and_an_unknown_id() -> None:
    index, indexer = make()
    asyncio.run(indexer.run_for([1]))
    vector = index.indexed[1][1]

    assert asyncio.run(indexer.run_for([1, 99])) == 0
    assert index.indexed[1][1] == vector
    assert asyncio.run(indexer.run_for([])) == 0
