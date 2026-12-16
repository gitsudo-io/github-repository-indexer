"""The `ItemLinks` port: the issues and pull requests that are linked to one of them."""

from typing import Protocol

from indexer.domain.search import ItemKind, SearchHit


class ItemLinks(Protocol):
    """Reads the recorded links. An adapter matches this port by its shape."""

    async def linked(self, kind: ItemKind, item_id: int) -> list[SearchHit]:
        """Give the items that are linked to the item (`kind`, `id`), in both directions.

        Each hit has `link`, seen from the given item: `closes`, `closed_by` or `relates_to`. An
        item can be in the list once for each link. `closes` and `closed_by` come first. A link
        to an item that we do not have is left out. The `score` of a hit is 0.
        """
        ...
