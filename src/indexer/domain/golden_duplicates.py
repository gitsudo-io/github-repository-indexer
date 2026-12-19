"""The golden dataset of duplicates: an item, and the item that it repeats.

The file is Parquet (see `eval/duplicates/`). The repository is in the metadata of the file
(the key `repository`). Each row has `source`, `target`, `origin` and `certainty`. A source or a
target is a number (of the same repository) or `owner/name#number`. The code that reads the file
gives `parse_golden_duplicates` a mapping like this one:

```python
{
    "repository": "astral-sh/uv",
    "duplicates": [
        {"source": 23733, "target": 23732, "origin": "github", "certainty": "confirmed"},
    ],
}
```

`origin` says where the pair comes from: GitHub's mark (`github`), or the text of the `body` or
of a `comment`. `certainty` is `possible` when the text is not sure ("possibly duplicate of").
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from indexer.domain.evaluation import InvalidQuerySetError

ORIGINS = ("github", "body", "comment")
CERTAINTIES = ("confirmed", "possible")


@dataclass(frozen=True, order=True)
class GoldenDuplicate:
    """`source` is a duplicate of `target`. Both are `owner/name#number`."""

    source: str
    target: str
    origin: str
    certainty: str


_IGNORED = re.compile(r"<!--.*?-->|```.*?```|`[^`\n]*`|^[ \t]*>[^\n]*", re.DOTALL | re.MULTILINE)
_REFERENCE = (
    r"(?:https?://github\.com/(?P<url_repo>[\w.-]+/[\w.-]+)/(?:issues|pull)/(?P<url_number>\d+)"
    r"|(?P<repo>[\w.-]+/[\w.-]+)?#(?P<number>\d+))"
)
_DUPLICATE = re.compile(
    r"(?P<before>[^.!?\n]{0,40}?)\b(?:duplicate|dupe)(?:\s+of)?\s*:?\s+" + _REFERENCE,
    re.IGNORECASE,
)
_NEGATED = re.compile(r"\b(?:not|isn't|isn\u2019t|no)\b[^,;]{0,15}$", re.IGNORECASE)
_HEDGED = re.compile(
    r"\b(?:possibl[ey]|potential(?:ly)?|probabl[ey]|likely|maybe|might|may|could|seems?|"
    r"looks like|i think)\b|\?",
    re.IGNORECASE,
)


def duplicate_references(text: str, repository: str) -> list[tuple[str, str]]:
    """Give `(owner/name#number, certainty)` for each "duplicate of" in a Markdown text.

    Quotes, code and HTML comments are ignored. "Not a duplicate of" is not a reference.
    """
    found: list[tuple[str, str]] = []
    cleaned = _IGNORED.sub(" ", text)
    for match in _DUPLICATE.finditer(cleaned):
        before = match["before"]
        if _NEGATED.search(before):
            continue
        other = match["url_repo"] or match["repo"] or repository
        if other.lower() == repository.lower():
            other = repository
        number = int(match["url_number"] or match["number"])
        question = cleaned[match.end() :].lstrip().startswith("?")
        certainty = "possible" if question or _HEDGED.search(before) else "confirmed"
        found.append((f"{other}#{number}", certainty))
    return found


_SAME = re.compile(
    r"(?:^[ \t(]*(?:(?:thanks|yeah|yes)\b[^.!?\n]{0,10}[.!?,]\s*)?(?=same\b)|"
    r"\b(?P<subject>is this|could this be|(?:this|it|that)\b[^.!?\n]{0,35}?))"
    r"\s*\bsame(?: (?:issue|problem|bug|request|thing))? (?:as|with) " + _REFERENCE,
    re.IGNORECASE | re.MULTILINE,
)
_DIFFERENT = re.compile(r"^[^.!?\n]{0,15}\b(?:but|except)\b|^ for\b", re.IGNORECASE)


def same_as_references(text: str, repository: str) -> list[tuple[str, str]]:
    """Like `duplicate_references`, for "this is the same as #12". Use it for issues only.

    The words are less clear than "duplicate of", so a comparison ("the same as #12, but for
    Windows") and a link to a pull request are not references.
    """
    found: list[tuple[str, str]] = []
    cleaned = _IGNORED.sub(" ", text)
    for match in _SAME.finditer(cleaned):
        # The start of the sentence counts too: "I think this is", "I don't agree it was".
        start = re.split(r"[.!?\n]", cleaned[: match.start()])[-1]
        sentence = start + (match["subject"] or "")
        rest = cleaned[match.end() :]
        if re.search(r"\bnot\b|n't\b|n\u2019t\b", sentence, re.IGNORECASE) or _DIFFERENT.search(
            rest
        ):
            continue
        if "/pull/" in match[0]:
            continue
        other = match["url_repo"] or match["repo"] or repository
        if other.lower() == repository.lower():
            other = repository
        number = int(match["url_number"] or match["number"])
        question = re.match(
            r"\s*(?:is|could)\b", sentence, re.IGNORECASE
        ) or rest.lstrip().startswith("?")
        certainty = "possible" if question or _HEDGED.search(sentence) else "confirmed"
        found.append((f"{other}#{number}", certainty))
    return found


def merge_duplicates(duplicates: Iterable[GoldenDuplicate]) -> list[GoldenDuplicate]:
    """Keep one entry for each pair: the best certainty, then the best origin."""

    def rank(item: GoldenDuplicate) -> tuple[int, int]:
        return CERTAINTIES.index(item.certainty), ORIGINS.index(item.origin)

    best: dict[tuple[str, str], GoldenDuplicate] = {}
    for item in duplicates:
        if item.source.lower() == item.target.lower():
            continue
        pair = (item.source, item.target)
        if pair not in best or rank(item) < rank(best[pair]):
            best[pair] = item

    def order(item: GoldenDuplicate) -> tuple[str, int, str]:
        name, _, number = item.source.rpartition("#")
        return name, int(number), item.target

    return sorted(best.values(), key=order)


def parse_golden_duplicates(data: object) -> list[GoldenDuplicate]:
    """Read the content of the file, as a mapping. Raises `InvalidQuerySetError` if not valid."""
    if not isinstance(data, Mapping):
        raise InvalidQuerySetError("the dataset must be a mapping")
    repository, entries = data.get("repository"), data.get("duplicates")
    if not isinstance(repository, str) or not isinstance(entries, list):
        raise InvalidQuerySetError("the dataset needs `repository` and a list of `duplicates`")

    def key(value: object) -> str:
        if isinstance(value, int):
            return f"{repository}#{value}"
        if isinstance(value, str) and "#" in value:
            return value
        raise InvalidQuerySetError(f"{value!r} is not a number or owner/name#number")

    result: list[GoldenDuplicate] = []
    for entry in entries:
        if (
            not isinstance(entry, Mapping)
            or entry.get("origin") not in ORIGINS
            or entry.get("certainty") not in CERTAINTIES
        ):
            raise InvalidQuerySetError(f"a duplicate is not valid: {entry!r}")
        result.append(
            GoldenDuplicate(
                key(entry.get("source")),
                key(entry.get("target")),
                entry["origin"],
                entry["certainty"],
            )
        )
    return result
