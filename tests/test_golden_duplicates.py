import asyncio
from pathlib import Path
from typing import Any

import pytest
from postgres_support import load_script

from indexer.domain.golden_duplicates import (
    GoldenDuplicate,
    duplicate_references,
    parse_golden_duplicates,
    same_as_references,
)

script = load_script("export-duplicates.py")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Duplicate of #12", [("o/r#12", "confirmed")]),
        ("Closing as a duplicate of O/R#12.", [("o/r#12", "confirmed")]),
        ("dupe of https://github.com/a/b/issues/3", [("a/b#3", "confirmed")]),
        ("Possibly duplicate of #12", [("o/r#12", "possible")]),
        ("Is this a duplicate of #12?", [("o/r#12", "possible")]),
        ("This is not a duplicate of #12", []),
        ("> duplicate of #12\n`duplicate of #13`", []),
        ("I see a duplicate package", []),
    ],
)
def test_references(text: str, expected: list[tuple[str, str]]) -> None:
    assert duplicate_references(text, "o/r") == expected


def node(number: int, *comments: str, **extra: Any) -> dict[str, Any]:
    return {
        "number": number,
        "body": "",
        "comments": {"nodes": [{"body": text} for text in comments]},
        "timelineItems": {"nodes": []},
        **extra,
    }


def test_export_merges_the_searches_and_reads_back(tmp_path: Path) -> None:
    original = {"number": 1, "repository": {"nameWithOwner": "o/r"}}
    marked = node(2, "Possibly a duplicate of #1", duplicateOf=original)

    async def run(query: str, variables: Any) -> dict[str, Any]:
        return {
            "search": {
                "issueCount": 1,
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [marked],
            }
        }

    found = asyncio.run(script.read_duplicates(run, "o/r"))

    assert found == [GoldenDuplicate("o/r#2", "o/r#1", "github", "confirmed")]
    script.write_parquet(tmp_path / "o--r.parquet", "o/r", found)
    assert parse_golden_duplicates(script.read_parquet(tmp_path / "o--r.parquet")) == found


def test_parquet_keeps_the_pairs_of_other_repositories(tmp_path: Path) -> None:
    pairs = [
        GoldenDuplicate("o/r#2", "o/r#1", "github", "confirmed"),
        GoldenDuplicate("o/r#3", "a/b#7", "comment", "possible"),
    ]
    path = tmp_path / "o--r.parquet"

    script.write_parquet(path, "o/r", pairs)

    data = script.read_parquet(path)
    assert data["repository"] == "o/r"
    assert [(row["source"], row["target"]) for row in data["duplicates"]] == [
        (2, 1),
        (3, "a/b#7"),
    ]
    assert parse_golden_duplicates(data) == pairs


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I think this is the same as #12.", [("o/r#12", "possible")]),
        ("Thanks! This is the same issue as #12.", [("o/r#12", "confirmed")]),
        ("Same as #12.", [("o/r#12", "confirmed")]),
        ("Is this the same as #12?", [("o/r#12", "possible")]),
        ("Same as #12 but for Windows.", []),
        ("This is not quite the same as #12.", []),
        ("I don't agree it was the same as #12", []),
        ("The error is the same as in #12.", []),
        ("This is the same as https://github.com/o/r/pull/12", []),
    ],
)
def test_same_as(text: str, expected: list[tuple[str, str]]) -> None:
    assert same_as_references(text, "o/r") == expected
