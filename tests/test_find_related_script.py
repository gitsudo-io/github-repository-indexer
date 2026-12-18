"""`scripts/find-related.py`, with fakes."""

import asyncio

from fakes import FakeReranker, InMemorySearchBackend, SearchDocument
from postgres_support import load_script

from indexer.domain.search import SearchFilters

script = load_script("find-related.py")

DOCUMENTS = [
    SearchDocument(
        1, 1, "Retry the webhook handler", "Retries", "open", "a/one", vector=[1.0, 0.0]
    ),
    SearchDocument(2, 2, "Retry webhook", "Retries again", "open", "a/one", vector=[1.0, 0.0]),
]


def run(number: int, reranker: object | None) -> tuple[bool, list[str]]:
    lines: list[str] = []
    ok = asyncio.run(
        script.run(
            InMemorySearchBackend(DOCUMENTS),
            reranker,
            "a/one",
            number,
            filters=SearchFilters(),
            any_repository=False,
            limit=5,
            candidates=5,
            write=lines.append,
        )
    )
    return ok, lines


def test_it_prints_the_search_order_and_the_reranked_order() -> None:
    ok, lines = run(1, FakeReranker())

    text = "\n".join(lines)
    assert ok
    assert "search order" in text and "reranked order" in text
    assert text.count("a/one#2") == 2


def test_without_a_reranker_it_prints_only_the_search_order() -> None:
    ok, lines = run(1, None)

    assert ok
    assert "reranked order" not in "\n".join(lines)


def test_an_unknown_pull_request_is_an_error() -> None:
    ok, lines = run(9, FakeReranker())

    assert not ok
    assert "not indexed" in lines[0]


def test_the_reference_must_have_a_number() -> None:
    assert script.reference("a/one#7") == ("a/one", 7)
    try:
        script.reference("a/one")
    except Exception as error:
        assert "owner/name#number" in str(error)
    else:
        raise AssertionError("no error")
