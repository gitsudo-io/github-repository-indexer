"""Tests of `RerankingSearchBackend`, and of `rerank` in the use case and in `/search`."""

import asyncio

from fakes import FakeReranker, HashEmbedder, InMemorySearchBackend, SearchDocument
from fastapi.testclient import TestClient
from pydantic import SecretStr

from indexer.app import create_app
from indexer.config import Settings
from indexer.domain.search import SearchFilters, SearchMode
from indexer.services.reranking_search_backend import (
    CANDIDATES,
    MAX_BODY_CHARS,
    RerankingSearchBackend,
)
from indexer.services.search_pull_requests import SearchPullRequests

EMBEDDER = HashEmbedder(64)


def document(id_: int, title: str, body: str | None = None) -> SearchDocument:
    vector = asyncio.run(EMBEDDER.embed_documents([title]))[0]
    return SearchDocument(
        id_, number=id_, title=title, body=body, state="open", repository="o/r", vector=vector
    )


def search(backend: RerankingSearchBackend, query: str, limit: int = 10):  # type: ignore[no-untyped-def]
    return asyncio.run(
        backend.search(query, None, mode=SearchMode.LEXICAL, filters=SearchFilters(), limit=limit)
    )


class RecordingReranker(FakeReranker):
    def __init__(self) -> None:
        self.documents: list[str] = []

    async def score(self, query, documents):  # type: ignore[no-untyped-def]
        self.documents = list(documents)
        return await super().score(query, documents)


def test_the_reranker_changes_the_order_and_the_score_stays() -> None:
    # The title match wins in the search. The reranker sees the words in the body of #2 too.
    inner = InMemorySearchBackend(
        [
            document(1, "cache cache", "nothing else"),
            document(2, "cache", "fix the login bug in the oauth flow"),
        ]
    )
    plain = search(RerankingSearchBackend(inner, FakeReranker()), "fix login bug cache")
    assert [hit.pull_request_id for hit in plain] == [2, 1]
    assert plain[0].rerank_score == 1.0
    assert plain[1].rerank_score == 0.25
    assert plain[0].score != plain[0].rerank_score


def test_it_gives_at_most_limit_hits_from_a_longer_list_of_candidates() -> None:
    inner = InMemorySearchBackend([document(i, f"webhook {i}") for i in range(1, 31)])
    reranker = RecordingReranker()

    hits = search(RerankingSearchBackend(inner, reranker), "webhook", limit=3)

    assert len(hits) == 3
    assert len(reranker.documents) == CANDIDATES


def test_the_reranker_reads_the_title_and_a_part_of_the_body() -> None:
    inner = InMemorySearchBackend([document(1, "A title", "x" * (MAX_BODY_CHARS + 500))])
    reranker = RecordingReranker()

    search(RerankingSearchBackend(inner, reranker), "title")

    assert reranker.documents == ["A title\n\n" + "x" * MAX_BODY_CHARS]


def test_no_hits_give_no_results() -> None:
    inner = InMemorySearchBackend([document(1, "Add a webhook")])
    assert search(RerankingSearchBackend(inner, FakeReranker()), "zzz") == []


# ---- the use case and the endpoint ----


def make_use_case() -> SearchPullRequests:
    inner = InMemorySearchBackend(
        [
            document(1, "cache cache", "nothing else"),
            document(2, "cache", "fix the login bug in the oauth flow"),
        ]
    )
    return SearchPullRequests(inner, EMBEDDER, RerankingSearchBackend(inner, FakeReranker()))


def test_the_use_case_reranks_only_when_asked() -> None:
    use_case = make_use_case()
    query = "fix login bug cache"

    reranked = asyncio.run(use_case.search(query, mode=SearchMode.LEXICAL, rerank=True))
    plain = asyncio.run(use_case.search(query, mode=SearchMode.LEXICAL))

    assert [hit.pull_request_id for hit in reranked] == [2, 1]
    assert all(hit.rerank_score is not None for hit in reranked)
    assert all(hit.rerank_score is None for hit in plain)


def test_the_use_case_without_a_reranker_never_reranks() -> None:
    inner = InMemorySearchBackend([document(1, "cache")])
    use_case = SearchPullRequests(inner, EMBEDDER)
    hits = asyncio.run(use_case.search("cache", mode=SearchMode.LEXICAL, rerank=True))
    assert [hit.rerank_score for hit in hits] == [None]


def test_the_endpoint_reranks_only_when_asked() -> None:
    app = create_app(
        Settings(github_webhook_secret=SecretStr("s"), database_url=None),
        delivery_store=object(),  # pyright: ignore[reportArgumentType]
        search=make_use_case(),
    )
    client = TestClient(app)
    body = {"query": "fix login bug cache", "mode": "lexical"}

    default = client.post("/search", json=body).json()["results"]
    on = client.post("/search", json={**body, "rerank": True}).json()["results"]
    get_default = client.get("/search", params=body).json()["results"]
    get_on = client.get("/search", params={**body, "rerank": "true"}).json()["results"]

    assert sorted(r["id"] for r in default) == [1, 2]
    assert [r["rerank_score"] for r in default] == [None, None]
    assert [r["rerank_score"] for r in get_default] == [None, None]
    assert [r["id"] for r in on] == [2, 1]
    assert [r["rerank_score"] for r in on] == [1.0, 0.25]
    assert [r["rerank_score"] for r in get_on] == [1.0, 0.25]
