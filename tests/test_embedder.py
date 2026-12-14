"""The contract of the `Embedder` port, run against each adapter.

`HashEmbedder` runs in every test run. The real model runs only with `pytest -m slow`.
"""

import asyncio
import math

import pytest
from fakes import HashEmbedder

from indexer.ports.embedder import Embedder

TEXTS = [
    "Fix the login bug in the OAuth flow",
    "Add a dark mode to the settings page",
    "",
    "Fix the login bug in the OAuth flow",
]


def make_hash_embedder() -> Embedder:
    return HashEmbedder()


def make_qwen3_embedder() -> Embedder:
    pytest.importorskip("sentence_transformers")
    from indexer.adapters.outbound.embedder_qwen3_adapter import EmbedderQwen3Adapter

    return EmbedderQwen3Adapter(device="cpu")


@pytest.fixture(
    params=[
        pytest.param(make_hash_embedder, id="hash"),
        pytest.param(make_qwen3_embedder, id="qwen3", marks=pytest.mark.slow),
    ]
)
def embedder(request: pytest.FixtureRequest) -> Embedder:
    return request.param()


def run(embedder: Embedder, method: str, texts: list[str]) -> list[list[float]]:
    return asyncio.run(getattr(embedder, method)(texts))


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


@pytest.mark.parametrize("method", ["embed_documents", "embed_queries"])
def test_one_vector_for_each_text_in_order(embedder: Embedder, method: str) -> None:
    vectors = run(embedder, method, TEXTS)
    assert len(vectors) == len(TEXTS)
    assert all(len(vector) == embedder.dimensions for vector in vectors)
    assert vectors[0] == pytest.approx(vectors[3], abs=1e-4)
    assert vectors[0] != pytest.approx(vectors[1], abs=1e-2)


@pytest.mark.parametrize("method", ["embed_documents", "embed_queries"])
def test_an_empty_batch_gives_an_empty_list(embedder: Embedder, method: str) -> None:
    assert run(embedder, method, []) == []


@pytest.mark.parametrize("method", ["embed_documents", "embed_queries"])
def test_vectors_are_normalized(embedder: Embedder, method: str) -> None:
    for vector in run(embedder, method, TEXTS):
        assert math.sqrt(dot(vector, vector)) == pytest.approx(1.0, abs=1e-4)


@pytest.mark.parametrize("method", ["embed_documents", "embed_queries"])
def test_a_vector_does_not_depend_on_the_batch(embedder: Embedder, method: str) -> None:
    alone = (run(embedder, method, [TEXTS[0]]))[0]
    in_batch = (run(embedder, method, TEXTS))[0]
    assert alone == pytest.approx(in_batch, abs=1e-3)


def test_a_query_is_closer_to_a_matching_document(embedder: Embedder) -> None:
    documents = asyncio.run(
        embedder.embed_documents(
            ["Fix the login bug in the OAuth flow", "Add a dark mode to the settings page"]
        )
    )
    [query] = asyncio.run(embedder.embed_queries(["login bug"]))
    assert dot(query, documents[0]) > dot(query, documents[1])
