"""The golden dataset of links: pairs of items that GitHub records as related.

The file is YAML (see `eval/links/`). A target is a number (of the same repository) or
`owner/name#number`.

```yaml
repository: yaml-schema/yaml-schema
links:
  - {source: 34, type: closes, target: 28, origin: body}
```
"""

from collections.abc import Mapping
from dataclasses import dataclass

from indexer.domain.evaluation import InvalidQuerySetError
from indexer.domain.search import LinkType


@dataclass(frozen=True, order=True)
class GoldenLink:
    """One link. `source` and `target` are `owner/name#number`."""

    source: str
    type: LinkType
    target: str
    origin: str


def parse_golden_links(data: object) -> list[GoldenLink]:
    """Read the content of the YAML file. Raises `InvalidQuerySetError` if it is not valid."""
    if not isinstance(data, Mapping):
        raise InvalidQuerySetError("the dataset must be a mapping")
    repository, links = data.get("repository"), data.get("links")
    if not isinstance(repository, str) or not isinstance(links, list):
        raise InvalidQuerySetError("the dataset needs `repository` and a list of `links`")

    def key(value: object) -> str:
        if isinstance(value, int):
            return f"{repository}#{value}"
        if isinstance(value, str) and "#" in value:
            return value
        raise InvalidQuerySetError(f"{value!r} is not a number or owner/name#number")

    try:
        return [
            GoldenLink(
                key(link["source"]),
                LinkType(link["type"]),
                key(link["target"]),
                str(link["origin"]),
            )
            for link in links
        ]
    except (KeyError, TypeError, ValueError) as error:
        raise InvalidQuerySetError(f"a link is not valid: {error}") from None
