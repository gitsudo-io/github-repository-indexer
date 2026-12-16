"""Tests of `/find-related`, with the fakes."""

import asyncio

import pytest
from fakes import (
    FakeReranker,
    HashEmbedder,
    InMemoryDeliveryStore,
    InMemoryItemLinks,
    InMemoryRelatedItemsStore,
    InMemorySearchBackend,
    RecordingRunner,
    SearchDocument,
)
from fastapi.testclient import TestClient
from pydantic import SecretStr

from indexer.app import create_app
from indexer.config import Settings
from indexer.domain.search import ItemKind
from indexer.services.compute_related_items import ComputeRelatedItems
from indexer.services.find_related_items import FindRelatedItems

EMBEDDER = HashEmbedder(64)


def document(
    id_: int, title: str, *, state: str = "open", repository: str = "gitsudo-io/indexer"
) -> SearchDocument:
    [vector] = asyncio.run(EMBEDDER.embed_documents([title]))
    return SearchDocument(id_, id_, title, "Retries it", state, repository, (), vector)


@pytest.fixture
def client() -> TestClient:
    backend = InMemorySearchBackend(
        [
            document(1, "Retry the webhook handler"),
            document(2, "Add retry to the webhook handler", state="closed"),
            document(3, "Retry the webhook", repository="gitsudo-io/other"),
            document(4, "Update the build image"),
        ]
    )
    app = create_app(
        Settings(github_webhook_secret=SecretStr("s"), database_url=None),
        delivery_store=object(),  # pyright: ignore[reportArgumentType]
        find_related=FindRelatedItems(backend, FakeReranker()),
    )
    return TestClient(app)


def numbers(response) -> list[int]:  # type: ignore[no-untyped-def]
    return [result["number"] for result in response.json()["results"]]


def test_it_gives_the_related_pull_requests_of_the_same_repository(client: TestClient) -> None:
    response = client.get("/find-related/gitsudo-io/indexer/1")

    assert response.status_code == 200
    assert numbers(response)[0] == 2
    assert 1 not in numbers(response)
    assert 3 not in numbers(response)  # another repository
    [first, *_] = response.json()["results"]
    assert first["url"] == "https://github.com/gitsudo-io/indexer/pull/2"
    assert first["rerank_score"] is not None


def test_any_repository_state_rerank_and_limit(client: TestClient) -> None:
    assert 3 in numbers(client.get("/find-related/gitsudo-io/indexer/1?any_repository=true"))
    assert numbers(client.get("/find-related/gitsudo-io/indexer/1?state=open")) == [4]
    assert len(numbers(client.get("/find-related/gitsudo-io/indexer/1?limit=1"))) == 1
    plain = client.get("/find-related/gitsudo-io/indexer/1?rerank=false").json()["results"]
    assert all(result["rerank_score"] is None for result in plain)


def test_an_unknown_pull_request_is_404(client: TestClient) -> None:
    assert client.get("/find-related/gitsudo-io/indexer/99").status_code == 404
    assert client.get("/find-related/nobody/nothing/1").status_code == 404


@pytest.mark.parametrize(
    "query", ["limit=0", "limit=51", "candidates=0", "candidates=51", "state=merged"]
)
def test_a_bad_request_is_422(client: TestClient, query: str) -> None:
    assert client.get(f"/find-related/gitsudo-io/indexer/1?{query}").status_code == 422


def test_it_says_503_when_there_is_no_database() -> None:
    app = create_app(
        Settings(github_webhook_secret=SecretStr("s"), database_url=None),
        delivery_store=InMemoryDeliveryStore(),
        job_runner=RecordingRunner(),
    )

    with TestClient(app) as client:
        assert client.get("/find-related/a/b/1").status_code == 503


# ---- the stored lists ----


def cached_client() -> tuple[TestClient, FindRelatedItems, InMemorySearchBackend]:
    backend = InMemorySearchBackend(
        [
            document(1, "Retry the webhook handler"),
            document(2, "Add retry to the webhook handler", state="closed"),
            document(3, "Retry the webhook", repository="gitsudo-io/other"),
            document(4, "Update the build image"),
        ]
    )
    store = InMemoryRelatedItemsStore()
    service = FindRelatedItems(backend, FakeReranker(), store)
    app = create_app(
        Settings(github_webhook_secret=SecretStr("s"), database_url=None),
        delivery_store=object(),  # pyright: ignore[reportArgumentType]
        find_related=service,
    )
    return TestClient(app), service, backend


def compute(service: FindRelatedItems, backend: InMemorySearchBackend, key: int) -> None:
    job = ComputeRelatedItems(ItemKind.PULL_REQUEST, backend, service._store, service)  # pyright: ignore[reportArgumentType]
    asyncio.run(job.compute(key))


def test_before_the_job_the_answer_is_computed_now() -> None:
    client, _, _ = cached_client()

    response = client.get("/find-related/gitsudo-io/indexer/1")

    assert response.status_code == 200
    assert response.json()["cached"] is False


def test_after_the_job_the_default_request_is_answered_from_the_stored_list() -> None:
    client, service, backend = cached_client()
    compute(service, backend, 1)

    response = client.get("/find-related/gitsudo-io/indexer/1?limit=2")

    assert response.json()["cached"] is True
    assert numbers(response)[0] == 2
    assert len(numbers(response)) <= 2
    assert response.json()["results"][0]["rerank_score"] is not None


def test_another_request_is_not_answered_from_the_stored_list() -> None:
    client, service, backend = cached_client()
    compute(service, backend, 1)

    for query in (
        "any_repository=true",
        "state=open",
        "rerank=false",
        "candidates=5",
        "limit=11",
    ):
        response = client.get(f"/find-related/gitsudo-io/indexer/1?{query}")
        assert response.json()["cached"] is False, query


def test_a_stored_list_of_an_old_text_is_not_used() -> None:
    client, service, backend = cached_client()
    compute(service, backend, 1)
    backend.documents[0].title = "Something else"

    assert client.get("/find-related/gitsudo-io/indexer/1").json()["cached"] is False


def test_an_issue_is_a_source_and_kind_limits_the_results() -> None:
    issue = document(5, "Retry the webhook")
    issue.kind = ItemKind.ISSUE
    backend = InMemorySearchBackend([document(1, "Retry the webhook handler"), issue])
    app = create_app(
        Settings(github_webhook_secret=SecretStr("s"), database_url=None),
        delivery_store=object(),  # pyright: ignore[reportArgumentType]
        find_related=FindRelatedItems(backend, FakeReranker()),
    )
    client = TestClient(app)

    [hit] = client.get("/find-related/gitsudo-io/indexer/5").json()["results"]
    assert (hit["kind"], hit["number"]) == ("pull_request", 1)
    [hit] = client.get("/find-related/gitsudo-io/indexer/1").json()["results"]
    assert hit["url"] == "https://github.com/gitsudo-io/indexer/issues/5"
    assert numbers(client.get("/find-related/gitsudo-io/indexer/1?kind=pull_request")) == []


def test_a_recorded_link_comes_first_whatever_the_similarity() -> None:
    issue = document(5, "Retry the webhook")
    issue.kind = ItemKind.ISSUE
    backend = InMemorySearchBackend(
        [issue, document(1, "Retry the webhook handler"), document(2, "Update the build image")]
    )
    repository = "gitsudo-io/indexer"
    links = InMemoryItemLinks(backend, [(repository, 2, "closes", repository, 5)])
    store = InMemoryRelatedItemsStore()
    service = FindRelatedItems(backend, FakeReranker(), store, links)
    app = create_app(
        Settings(github_webhook_secret=SecretStr("s"), database_url=None),
        delivery_store=object(),  # pyright: ignore[reportArgumentType]
        find_related=service,
    )
    client = TestClient(app)

    def results(query: str = "") -> list[tuple[int, str | None]]:
        response = client.get(f"/find-related/gitsudo-io/indexer/5{query}")
        return [(r["number"], r["link"]) for r in response.json()["results"]]

    assert results() == [(2, "closed_by"), (1, None)]
    assert results("?limit=1") == [(2, "closed_by")]
    assert results("?kind=issue") == []
    job = ComputeRelatedItems(ItemKind.ISSUE, backend, store, service)
    asyncio.run(job.compute(5))
    assert results() == [(2, "closed_by"), (1, None)]  # the stored list too
