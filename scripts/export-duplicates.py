"""Write the golden dataset of the duplicates of a public repository, from GitHub.

Usage: uv run scripts/export-duplicates.py OWNER/REPO [--output eval/duplicates/OWNER--REPO.parquet]

The script searches GitHub for the items that are closed as duplicates, that have the label
`duplicate`, or that have the word "duplicate" or "dupe" in the body or a comment. A pair comes
from GitHub's mark, or from a text such as "duplicate of #12" or (for an issue only) "this is
the same as #12". An item that GitHub does not find
with these searches is not in the file.

The script reads INDEXER_GITHUB_TOKEN and never prints it. It refuses a private repository,
because the file goes into this repository.

The file is Parquet. The repository is in the metadata (`repository`), with a `note`. The rows
have the text columns `source`, `target`, `origin` and `certainty`. A source or a target is a
number (of the same repository) or `owner/name#number`.

Exit code: 0 when the file is written, 1 on an error, 2 when the arguments or the settings are
not valid.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.domain.golden_duplicates import (
    GoldenDuplicate,
    duplicate_references,
    merge_duplicates,
    same_as_references,
)
from indexer.ports.github_client import GitHubError

FOLDER = Path(__file__).resolve().parent.parent / "eval" / "duplicates"

# GitHub needs `is:issue` or `is:pr` for some tokens, so each search has one.
SEARCHES = (
    "is:issue reason:duplicate",
    *(
        f"is:{kind} {what}"
        for what in ("label:duplicate", "duplicate in:body,comments", "dupe in:body,comments")
        for kind in ("issue", "pr")
    ),
    *(f'is:issue "same {word}" in:body,comments' for word in ("as", "issue", "problem")),
)
SEARCH_LIMIT = 1000  # GitHub gives no more results than this for one search

_FIELDS = """
number
body
comments(first: 100) { nodes { body } }
timelineItems(first: 20, itemTypes: [MARKED_AS_DUPLICATE_EVENT]) {
  nodes { ... on MarkedAsDuplicateEvent {
    canonical {
      ... on Issue { number repository { nameWithOwner } }
      ... on PullRequest { number repository { nameWithOwner } }
    }
    duplicate {
      ... on Issue { number repository { nameWithOwner } }
      ... on PullRequest { number repository { nameWithOwner } }
    }
  } }
}
"""

QUERY = f"""
query($q: String!, $after: String) {{
  search(query: $q, type: ISSUE, first: 50, after: $after) {{
    issueCount
    pageInfo {{ hasNextPage endCursor }}
    nodes {{
      ... on Issue {{ {_FIELDS} duplicateOf {{ number repository {{ nameWithOwner }} }} }}
      ... on PullRequest {{ {_FIELDS} }}
    }}
  }}
}}
"""

Run = Callable[[str, Mapping[str, Any]], Awaitable[dict[str, Any]]]


class PrivateRepositoryError(ValueError):
    """The repository is private."""


def pairs_of(node: Mapping[str, Any], repository: str) -> Iterator[GoldenDuplicate]:
    """Give the duplicates that one item of the search shows."""

    def key(item: Mapping[str, Any]) -> str:
        name = item["repository"]["nameWithOwner"]
        return f"{repository if name.lower() == repository.lower() else name}#{item['number']}"

    source = f"{repository}#{node['number']}"
    if original := node.get("duplicateOf"):
        yield GoldenDuplicate(source, key(original), "github", "confirmed")
    for event in node["timelineItems"]["nodes"]:
        canonical, duplicate = event.get("canonical"), event.get("duplicate")
        # A mark that someone removed has an event too: trust `duplicateOf` for an issue.
        if canonical and duplicate and "duplicateOf" not in node:
            yield GoldenDuplicate(key(duplicate), key(canonical), "github", "confirmed")
    texts = [("body", node["body"])]
    texts += [("comment", comment["body"]) for comment in node["comments"]["nodes"]]
    for origin, text in texts:
        references = duplicate_references(text or "", repository)
        if "duplicateOf" in node:  # an issue
            references += same_as_references(text or "", repository)
        for target, certainty in references:
            yield GoldenDuplicate(source, target, origin, certainty)


async def read_duplicates(run: Run, repository: str) -> list[GoldenDuplicate]:
    found: list[GoldenDuplicate] = []
    for search in SEARCHES:
        after: str | None = None
        while True:
            answer = await run(QUERY, {"q": f"repo:{repository} {search}", "after": after})
            page = answer["search"]
            if after is None:
                print(f"{search}: {page['issueCount']} items")
                if page["issueCount"] > SEARCH_LIMIT:
                    print(f"warning: GitHub gives only the first {SEARCH_LIMIT} of them")
            for node in page["nodes"]:
                if node:
                    found.extend(pairs_of(node, repository))
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
    return merge_duplicates(found)


NOTE = "Made by scripts/export-duplicates.py. `source` is a duplicate of `target`."
COLUMNS = ("source", "target", "origin", "certainty")


def write_parquet(path: Path, repository: str, duplicates: list[GoldenDuplicate]) -> None:
    def short(key: str) -> str:
        name, _, number = key.rpartition("#")
        return number if name.lower() == repository.lower() else key

    rows = [
        {
            "source": short(item.source),
            "target": short(item.target),
            "origin": item.origin,
            "certainty": item.certainty,
        }
        for item in duplicates
    ]
    schema = pa.schema([(column, pa.string()) for column in COLUMNS])
    schema = schema.with_metadata({"repository": repository, "note": NOTE})
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path, compression="zstd")


def read_parquet(path: Path) -> dict[str, Any]:
    """Read a file back, as the mapping that `parse_golden_duplicates` takes."""
    table = pq.read_table(path)
    repository = (table.schema.metadata or {}).get(b"repository")
    if repository is None:
        raise ValueError(f"{path} has no `repository` in its metadata")

    def value(text: str) -> int | str:
        return int(text) if text.isdigit() else text

    rows = [
        {**row, "source": value(row["source"]), "target": value(row["target"])}
        for row in table.to_pylist()
    ]
    return {"repository": repository.decode(), "duplicates": rows}


async def export(token: str, owner: str, name: str) -> tuple[str, list[GoldenDuplicate]]:
    github = GitHubClientHttpxAdapter(token)
    try:
        data = await github.get_repository(owner, name)
        if data.get("private") is not False:
            raise PrivateRepositoryError("only a public repository can be in the dataset")
        return data["full_name"], await read_duplicates(github.graphql, data["full_name"])
    finally:
        await github.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("repository", metavar="OWNER/REPO")
    parser.add_argument("--output", type=Path, help="default: eval/duplicates/OWNER--REPO.parquet")
    args = parser.parse_args(argv)
    owner, _, name = args.repository.partition("/")
    if not owner or not name or "/" in name:
        parser.error("the repository must be OWNER/REPO")
    token = os.environ.get("INDEXER_GITHUB_TOKEN")
    if not token:
        print("error: INDEXER_GITHUB_TOKEN is not set", file=sys.stderr)
        return 2
    try:
        repository, duplicates = asyncio.run(export(token, owner, name))
    except (GitHubError, PrivateRepositoryError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    output = args.output or FOLDER / f"{repository.replace('/', '--')}.parquet"
    output.parent.mkdir(parents=True, exist_ok=True)
    write_parquet(output, repository, duplicates)
    print(f"wrote {len(duplicates)} duplicates to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
