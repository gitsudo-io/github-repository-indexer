"""Tests of the queries that scripts/benchmark.py sends."""

from postgres_support import load_script

script = load_script("make-benchmark-queries.py")

DOCUMENTS = [
    "Rebuild tables from events",
    "Search endpoint with ranking",
    "Fix",
]


def test_words_are_lower_case_distinct_and_long_enough():
    assert script.words_of("Fix the Fix of tables, TABLES and a bug") == ["tables"]
    assert script.words_of("Rebuild tables") == ["rebuild", "tables"]


def test_all_words_of_a_query_come_from_one_document():
    queries = script.make_queries(DOCUMENTS, 50, 3, 1)
    assert queries
    document_words = [set(script.words_of(document)) for document in DOCUMENTS]
    for query in queries:
        assert any(set(query.split()) <= words for words in document_words)


def test_the_same_seed_gives_the_same_queries():
    assert script.make_queries(DOCUMENTS, 10, 2, 5) == script.make_queries(DOCUMENTS, 10, 2, 5)


def test_queries_are_distinct_and_not_more_than_possible():
    queries = script.make_queries(["alpha beta gamma delta"], 100, 2, 1)
    assert len(queries) == len(set(queries)) == 12


def test_documents_with_too_few_words_are_not_used():
    assert script.make_queries(["tiny"], 5, 2, 1) == []
