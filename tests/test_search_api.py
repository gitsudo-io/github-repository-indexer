"""Tests of `/search` and of the use case behind it, with the fakes."""

import asyncio

import pytest
from fakes import (
    HashEmbedder,
    InMemoryDeliveryStore,
    InMemorySearchBackend,
    RecordingRunner,
    SearchDocument,
)
from fastapi.testclient import TestClient
from pydantic import SecretStr

from indexer.app import create_app
from indexer.config import Settings
from indexer.domain.search import ItemKind, SearchFilters, SearchMode
from indexer.services.search_items import SearchItems

EMBEDDER = HashEmbedder(64)


def document(id_: int, title: str, **kwargs: object) -> SearchDocument:
    vector = asyncio.run(EMBEDDER.embed_documents([title]))[0]
    values: dict[str, object] = {
        "number": id_,
        "body": None,
        "state": "open",
        "repository": "gitsudo-io/indexer",
        "vector": vector,
    }
    return SearchDocument(id_, title=title, **{**values, **kwargs})  # pyright: ignore[reportArgumentType]


class CountingEmbedder(HashEmbedder):
    def __init__(self) -> None:
        super().__init__(64)
        self.queries: list[str] = []

    async def embed_queries(self, texts):  # type: ignore[no-untyped-def]
        self.queries.extend(texts)
        return await super().embed_queries(texts)


# ---- the use case ----


def test_the_use_case_embeds_the_query_unless_the_mode_is_lexical() -> None:
    embedder = CountingEmbedder()
    backend = InMemorySearchBackend([document(1, "Add a webhook")])
    use_case = SearchItems(backend, embedder)

    asyncio.run(use_case.search("webhook", mode=SearchMode.LEXICAL))
    assert embedder.queries == []

    hits = asyncio.run(use_case.search("webhook", mode=SearchMode.HYBRID))
    assert embedder.queries == ["webhook"]
    assert [hit.id for hit in hits] == [1]


def test_the_use_case_passes_the_filters_and_the_limit() -> None:
    backend = InMemorySearchBackend(
        [document(i, "Add a webhook", state="closed" if i % 2 else "open") for i in range(1, 7)]
    )
    use_case = SearchItems(backend, EMBEDDER)

    hits = asyncio.run(use_case.search("webhook", filters=SearchFilters(state="closed"), limit=2))

    assert len(hits) == 2
    assert {hit.state for hit in hits} == {"closed"}


# ---- the endpoint ----


@pytest.fixture
def client() -> TestClient:
    backend = InMemorySearchBackend(
        [
            document(1, "Add a webhook", labels=("bug",)),
            document(2, "Fix the cache", state="closed", repository="gitsudo-io/other"),
        ]
    )
    app = create_app(
        Settings(github_webhook_secret=SecretStr("s"), database_url=None),
        delivery_store=object(),  # pyright: ignore[reportArgumentType]
        search=SearchItems(backend, EMBEDDER),
    )
    return TestClient(app)


def test_post_search_gives_the_hits(client: TestClient) -> None:
    response = client.post("/search", json={"query": "webhook", "mode": "lexical"})

    assert response.status_code == 200
    [result] = response.json()["results"]
    assert result["id"] == 1
    assert result["title"] == "Add a webhook"
    assert result["url"] == "https://github.com/gitsudo-io/indexer/pull/1"
    assert result["repository"] == "gitsudo-io/indexer"
    assert result["score"] > 0
    assert "snippet" in result


def test_post_search_uses_hybrid_mode_and_the_filters(client: TestClient) -> None:
    response = client.post(
        "/search",
        json={"query": "fix the cache", "state": "closed", "repository": "gitsudo-io/other"},
    )

    assert [r["id"] for r in response.json()["results"]] == [2]


def test_get_search_takes_repeated_labels(client: TestClient) -> None:
    ok = client.get("/search", params={"query": "webhook", "label": ["bug"], "mode": "lexical"})
    none = client.get(
        "/search", params={"query": "webhook", "label": ["bug", "docs"], "mode": "lexical"}
    )

    assert [r["id"] for r in ok.json()["results"]] == [1]
    assert none.json()["results"] == []


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 51},
        {"query": "x", "mode": "magic"},
        {"query": "x", "state": "merged"},
        {"query": "x", "repository": "no-slash"},
    ],
)
def test_post_search_rejects_a_bad_request(client: TestClient, body: dict) -> None:
    assert client.post("/search", json=body).status_code == 422


def test_search_says_503_when_there_is_no_database() -> None:
    app = create_app(
        Settings(github_webhook_secret=SecretStr("s"), database_url=None),
        delivery_store=InMemoryDeliveryStore(),
        job_runner=RecordingRunner(),
    )

    with TestClient(app) as client:
        assert client.post("/search", json={"query": "x"}).status_code == 503


def test_search_covers_issues_by_default_and_kind_filters() -> None:
    backend = InMemorySearchBackend(
        [
            document(1, "Add a webhook"),
            document(2, "The webhook fails", kind=ItemKind.ISSUE),
        ]
    )
    app = create_app(
        Settings(github_webhook_secret=SecretStr("s"), database_url=None),
        delivery_store=object(),  # pyright: ignore[reportArgumentType]
        search=SearchItems(backend, EMBEDDER),
    )
    client = TestClient(app)

    def results(**body: str) -> list[tuple[str, str]]:
        response = client.post("/search", json={"query": "webhook", "mode": "lexical", **body})
        assert response.status_code == 200
        return sorted((r["kind"], r["url"]) for r in response.json()["results"])

    issue = ("issue", "https://github.com/gitsudo-io/indexer/issues/2")
    pull_request = ("pull_request", "https://github.com/gitsudo-io/indexer/pull/1")
    assert results() == [issue, pull_request]
    assert results(kind="issue") == [issue]
    assert results(kind="pull_request") == [pull_request]
    got = client.get("/search", params={"query": "webhook", "mode": "lexical", "kind": "issue"})
    assert [r["kind"] for r in got.json()["results"]] == ["issue"]
    assert client.post("/search", json={"query": "x", "kind": "commit"}).status_code == 422
