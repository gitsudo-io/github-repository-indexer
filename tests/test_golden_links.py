"""The golden dataset of links: the export and the evaluation."""

import asyncio

import pytest
import yaml
from fakes import FakeGitHubClient, FakeReranker, InMemorySearchBackend
from postgres_support import load_script
from test_find_related_api import document

from indexer.domain.golden_links import parse_golden_links
from indexer.services.evaluate_related import evaluate_related
from indexer.services.find_related_items import FindRelatedItems

export = load_script("export-links.py")
NAME = "gitsudo-io/indexer"


def github(private: bool = False) -> FakeGitHubClient:
    client = FakeGitHubClient(
        issues=[{"number": 4}, {"number": 5}],
        repository={"id": 10, "full_name": NAME, "private": private},
    )
    client.body_links = {7: [("Gitsudo-IO/Indexer", 4)]}
    client.manual_links = {8: [("o/other", 1)]}
    client.related = {4: [(NAME, 5)], 5: [(NAME, 4)]}
    return client


def test_the_export_is_read_back() -> None:
    links = asyncio.run(export.read_links(github(), "gitsudo-io", "indexer"))

    text = export.to_yaml(NAME, links)

    assert parse_golden_links(yaml.safe_load(text)) == links
    assert yaml.safe_load(text)["links"] == [
        {"source": 7, "type": "closes", "target": 4, "origin": "body"},
        {"source": 8, "type": "closes", "target": "o/other#1", "origin": "github"},
        {"source": 4, "type": "relates_to", "target": 5, "origin": "github"},
    ]


def test_an_empty_export_is_a_valid_file() -> None:
    assert yaml.safe_load(export.to_yaml(NAME, []))["links"] == []


def test_a_private_repository_is_refused() -> None:
    with pytest.raises(export.PrivateRepositoryError):
        asyncio.run(export.read_links(github(private=True), "gitsudo-io", "indexer"))


def test_each_pair_is_measured_in_both_directions() -> None:
    backend = InMemorySearchBackend(
        [
            document(1, "Retry the webhook"),
            document(2, "Retry the webhook handler"),
            document(3, "Retry the webhook now", repository="o/other"),
        ]
    )
    links = parse_golden_links(
        {
            "repository": NAME,
            "links": [
                {"source": 1, "type": "closes", "target": 2, "origin": "body"},
                {"source": 1, "type": "closes", "target": 99, "origin": "body"},
                {"source": 1, "type": "closes", "target": "o/other#3", "origin": "body"},
            ],
        }
    )
    finder = FindRelatedItems(backend, FakeReranker())

    report = asyncio.run(evaluate_related(finder, links, rerank=False))

    ranks = [d.rank for d in report.directions]
    assert ranks[:4] == [1, 1, None, None]
    assert None not in ranks[4:]  # the link to the other repository is found
