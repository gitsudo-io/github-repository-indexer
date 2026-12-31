"""Tests of the measures of a search and of the use case that runs them."""

import asyncio

import pytest
from fakes import HashEmbedder, InMemorySearchBackend, SearchDocument

from indexer.domain.evaluation import (
    InvalidQuerySetError,
    LabelledQuery,
    format_table,
    parse_query_set,
    percentile,
    recall_at_k,
    reciprocal_rank,
    sample_queries,
)
from indexer.domain.search import SearchMode
from indexer.services.evaluate_search import EvaluateSearch, Variant

# ---- the measures ----


def test_recall_is_the_share_of_the_relevant_results_in_the_first_k() -> None:
    ranked = ["a", "b", "c", "d"]

    assert recall_at_k(ranked, frozenset({"a", "d"}), 2) == 0.5
    assert recall_at_k(ranked, frozenset({"a", "d"}), 4) == 1.0
    assert recall_at_k(ranked, frozenset({"x"}), 4) == 0.0


def test_the_reciprocal_rank_is_one_over_the_rank_of_the_first_relevant_result() -> None:
    assert reciprocal_rank(["a", "b", "c"], frozenset({"c", "b"})) == 0.5
    assert reciprocal_rank(["a"], frozenset({"a"})) == 1.0
    assert reciprocal_rank(["a"], frozenset({"x"})) == 0.0
    assert reciprocal_rank([], frozenset({"x"})) == 0.0


def test_the_percentile_is_the_nearest_rank() -> None:
    values = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]

    assert percentile(values, 0.5) == 50.0
    assert percentile(values, 0.95) == 100.0
    assert percentile([7.0], 0.95) == 7.0
    with pytest.raises(ValueError, match="no values"):
        percentile([], 0.5)


# ---- the query set ----


def test_a_query_set_gives_the_plain_numbers_the_default_repository() -> None:
    queries = parse_query_set(
        {
            "repository": "o/r",
            "queries": [{"query": "a webhook", "relevant": [1, "x/y#2"]}],
        }
    )

    assert queries == [LabelledQuery("a webhook", frozenset({"o/r#1", "x/y#2"}))]


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"queries": []},
        {"queries": [{"query": "", "relevant": ["o/r#1"]}]},
        {"queries": [{"query": "x", "relevant": []}]},
        {"queries": [{"query": "x", "relevant": [1]}]},  # a number, and no repository
        {"queries": [{"query": "x", "relevant": ["not a key"]}]},
        {"queries": [{"query": "x", "relevant": [True]}], "repository": "o/r"},
    ],
)
def test_a_query_set_that_is_not_valid_is_refused(data: object) -> None:
    with pytest.raises(InvalidQuerySetError):
        parse_query_set(data)


def test_the_query_set_of_the_repository_is_valid() -> None:
    import yaml
    from postgres_support import ROOT

    path = ROOT / "eval" / "queries" / "github-repository-indexer.yaml"

    assert len(parse_query_set(yaml.safe_load(path.read_text()))) >= 10


# ---- the use case ----

EMBEDDER = HashEmbedder(64)


def document(number: int, title: str) -> SearchDocument:
    vector = asyncio.run(EMBEDDER.embed_documents([title]))[0]
    return SearchDocument(number, number, title, None, "open", "o/r", (), vector)


def test_each_variant_is_measured_on_each_query() -> None:
    backend = InMemorySearchBackend(
        [document(1, "Add a webhook"), document(2, "Fix the cache"), document(3, "Clear cache")]
    )
    ticks = iter(float(i) / 1000 for i in range(100))  # each search takes 1 ms
    queries = [
        LabelledQuery("webhook", frozenset({"o/r#1"})),
        LabelledQuery("cache", frozenset({"o/r#2", "o/r#3"})),
        LabelledQuery("missing", frozenset({"o/r#1"})),
    ]
    variants = [
        Variant("lexical", backend, SearchMode.LEXICAL),
        Variant("hybrid", backend, SearchMode.HYBRID),
    ]

    reports = asyncio.run(EvaluateSearch(EMBEDDER, lambda: next(ticks)).run(variants, queries, k=2))

    lexical, hybrid = reports
    assert (lexical.name, lexical.k, len(lexical.results)) == ("lexical", 2, 3)
    assert lexical.results[0].ranked == ("o/r#1",)
    assert lexical.recall == pytest.approx((1.0 + 1.0 + 0.0) / 3)
    assert lexical.mrr == pytest.approx((1.0 + 1.0 + 0.0) / 3)
    assert lexical.p50_ms == pytest.approx(1.0)
    assert hybrid.recall >= lexical.recall  # the dense part can only find more


def test_the_table_has_a_row_for_each_variant() -> None:
    backend = InMemorySearchBackend([document(1, "Add a webhook")])
    queries = [LabelledQuery("webhook", frozenset({"o/r#1"}))]
    variants = [
        Variant("lexical", backend, SearchMode.LEXICAL),
        Variant("dense", backend, SearchMode.DENSE),
    ]

    table = format_table(asyncio.run(EvaluateSearch(EMBEDDER).run(variants, queries, k=5)))

    lines = table.splitlines()
    assert lines[0].startswith("| Variant | Queries | Recall@5 | MRR |")
    assert [line.split("|")[1].strip() for line in lines[2:]] == ["lexical", "dense"]
    assert format_table([]) == ""


# ---- a sample of the queries ----


def test_a_sample_has_the_given_number_of_queries_in_their_order_and_repeats_with_the_seed() -> (
    None
):
    queries = [LabelledQuery(f"q{n}", frozenset({"o/r#1"})) for n in range(20)]

    first = sample_queries(queries, 5, seed=3)

    assert len(first) == 5
    assert first == sorted(first, key=queries.index)
    assert first == sample_queries(queries, 5, seed=3)
    assert first != sample_queries(queries, 5, seed=4)


def test_a_sample_of_more_queries_than_there_are_gives_all_of_them() -> None:
    queries = [LabelledQuery("q", frozenset({"o/r#1"}))]

    assert sample_queries(queries, 10) == queries
    with pytest.raises(ValueError, match="1 or more"):
        sample_queries(queries, 0)
