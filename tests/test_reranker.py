"""The contract of the `Reranker` port, run against each adapter.

`FakeReranker` runs in every test run. The real model runs only with `pytest -m slow`.
"""

import asyncio

import pytest
from fakes import FakeReranker

from indexer.ports.reranker import Reranker

QUERY = "Fix the login bug in the OAuth flow"
DOCUMENTS = [
    "Fix the login bug in the OAuth flow",
    "Add a dark mode to the settings page",
    "Repair the OAuth login bug",
    "",
]


def make_fake_reranker() -> Reranker:
    return FakeReranker()


def make_qwen3_reranker() -> Reranker:
    pytest.importorskip("transformers")
    from indexer.adapters.outbound.reranker_qwen3_adapter import RerankerQwen3Adapter

    return RerankerQwen3Adapter(device="cpu")


def make_mlx_reranker() -> Reranker:
    pytest.importorskip("mlx_lm")
    from indexer.adapters.outbound.reranker_mlx_adapter import RerankerMlxAdapter

    return RerankerMlxAdapter()


@pytest.fixture(
    params=[
        pytest.param(make_fake_reranker, id="fake"),
        pytest.param(make_qwen3_reranker, id="qwen3", marks=pytest.mark.slow),
        pytest.param(make_mlx_reranker, id="mlx", marks=pytest.mark.slow),
    ]
)
def reranker(request: pytest.FixtureRequest) -> Reranker:
    return request.param()


def score(reranker: Reranker, query: str, documents: list[str]) -> list[float]:
    return asyncio.run(reranker.score(query, documents))


def test_one_score_for_each_document_in_order(reranker: Reranker) -> None:
    scores = score(reranker, QUERY, DOCUMENTS)
    assert len(scores) == len(DOCUMENTS)
    assert scores[0] > scores[1]


def test_an_empty_batch_gives_an_empty_list(reranker: Reranker) -> None:
    assert score(reranker, QUERY, []) == []


def test_scores_are_from_0_to_1(reranker: Reranker) -> None:
    assert all(0.0 <= value <= 1.0 for value in score(reranker, QUERY, DOCUMENTS))


def test_a_score_does_not_depend_on_the_batch(reranker: Reranker) -> None:
    alone = score(reranker, QUERY, [DOCUMENTS[2]])[0]
    in_batch = score(reranker, QUERY, DOCUMENTS)[2]
    assert alone == pytest.approx(in_batch, abs=1e-3)


def test_the_same_input_gives_the_same_score(reranker: Reranker) -> None:
    assert score(reranker, QUERY, DOCUMENTS) == pytest.approx(
        score(reranker, QUERY, DOCUMENTS), abs=1e-6
    )


REAL_RERANKERS = [
    pytest.param(make_qwen3_reranker, id="qwen3"),
    pytest.param(make_mlx_reranker, id="mlx"),
]


@pytest.mark.slow
@pytest.mark.parametrize("make", REAL_RERANKERS)
def test_a_duplicate_scores_higher_than_an_unrelated_pull_request(make) -> None:
    reranker = make()
    duplicate, unrelated = score(
        reranker,
        "Retry failed webhook deliveries with a back-off",
        [
            "Add a back-off when a webhook delivery fails, and retry it",
            "Update the README with the new logo",
        ],
    )
    assert duplicate > 0.5 > unrelated


@pytest.mark.slow
@pytest.mark.parametrize("make", REAL_RERANKERS)
def test_a_long_document_does_not_fail(make) -> None:
    reranker = make()
    [value] = score(reranker, QUERY, ["login bug " * 3000])
    assert 0.0 <= value <= 1.0
