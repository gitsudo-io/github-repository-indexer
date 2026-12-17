"""Write the golden dataset of the links of a public repository, from GitHub.

Usage: uv run scripts/export-links.py OWNER/REPO [--output eval/links/OWNER--REPO.yaml]

The links are the ones that GitHub records: a pull request closes an issue (from a closing
keyword: origin `body`; or made by hand: origin `github`), and an issue "relates to" another.

The script reads INDEXER_GITHUB_TOKEN (GitHub needs a token for these links) and never prints
it. It refuses a private repository, because the file goes into this repository.

Exit code: 0 when the file is written, 1 on an error, 2 when the arguments or the settings are
not valid.
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

import yaml

from indexer.adapters.outbound.github_client_httpx_adapter import GitHubClientHttpxAdapter
from indexer.domain.golden_links import GoldenLink
from indexer.domain.search import LinkType
from indexer.ports.github_client import GitHubClient, GitHubError

FOLDER = Path(__file__).resolve().parent.parent / "eval" / "links"


class PrivateRepositoryError(ValueError):
    """The repository is private."""


async def read_links(github: GitHubClient, owner: str, repository: str) -> list[GoldenLink]:
    data = await github.get_repository(owner, repository)
    if data.get("private") is not False:
        raise PrivateRepositoryError("only a public repository can be in the dataset")
    name = data["full_name"]

    def key(other: str, number: int) -> str:
        return f"{name if other.lower() == name.lower() else other}#{number}"

    manual: set[tuple[str, str]] = set()
    async for number, targets in github.list_closing_links(owner, repository, manual_only=True):
        manual.update((key(name, number), key(*target)) for target in targets)
    links: set[GoldenLink] = set()
    async for number, targets in github.list_closing_links(owner, repository):
        source = key(name, number)
        for target in targets:
            origin = "github" if (source, key(*target)) in manual else "body"
            links.add(GoldenLink(source, LinkType.CLOSES, key(*target), origin))
    pairs: set[tuple[str, str]] = set()
    async for issue in github.list_issues(owner, repository):
        source = key(name, issue["number"])
        for target in await github.list_related_issues(owner, repository, issue["number"]):
            pairs.add(tuple(sorted((source, key(*target)))))  # pyright: ignore[reportArgumentType]
    links.update(GoldenLink(a, LinkType.RELATES_TO, b, "github") for a, b in pairs)
    return sorted(links, key=lambda link: (link.type, _number(link.source), link))


def _number(key: str) -> int:
    return int(key.rsplit("#", 1)[1])


def to_yaml(repository: str, links: list[GoldenLink]) -> str:
    def short(key: str) -> int | str:
        return _number(key) if key.rsplit("#", 1)[0].lower() == repository.lower() else key

    lines = [
        "# Made by scripts/export-links.py. The links that GitHub records.",
        f"repository: {repository}",
        "links:",
    ]
    for link in links:
        entry = {
            "source": short(link.source),
            "type": link.type.value,
            "target": short(link.target),
            "origin": link.origin,
        }
        text = yaml.safe_dump(entry, default_flow_style=True, sort_keys=False, width=200)
        lines.append(f"  - {text.strip()}")
    if not links:
        lines[-1] = "links: []"
    return "\n".join(lines) + "\n"


async def export(token: str, owner: str, repository: str) -> list[GoldenLink]:
    github = GitHubClientHttpxAdapter(token)
    try:
        return await read_links(github, owner, repository)
    finally:
        await github.aclose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("repository", metavar="OWNER/REPO")
    parser.add_argument("--output", type=Path, help="default: eval/links/OWNER--REPO.yaml")
    args = parser.parse_args(argv)
    owner, _, name = args.repository.partition("/")
    if not owner or not name or "/" in name:
        parser.error("the repository must be OWNER/REPO")
    token = os.environ.get("INDEXER_GITHUB_TOKEN")
    if not token:
        print("error: INDEXER_GITHUB_TOKEN is not set", file=sys.stderr)
        return 2
    try:
        links = asyncio.run(export(token, owner, name))
    except (GitHubError, PrivateRepositoryError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    output = args.output or FOLDER / f"{owner}--{name}.yaml"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(to_yaml(args.repository, links))
    print(f"wrote {len(links)} links to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
