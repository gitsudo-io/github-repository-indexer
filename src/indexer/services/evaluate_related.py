"""The use case that measures how well the similarity search finds the recorded links."""

from collections.abc import Sequence
from dataclasses import dataclass

from indexer.domain.golden_links import GoldenLink
from indexer.services.find_related_items import FindRelatedItems

LIMIT = 10


@dataclass(frozen=True)
class Direction:
    """One side of a link: the rank of `target` in the list of `source` (None: not in it)."""

    source: str
    target: str
    rank: int | None


@dataclass(frozen=True)
class RelatedReport:
    directions: tuple[Direction, ...]

    @property
    def recall(self) -> float:
        return sum(d.rank is not None for d in self.directions) / len(self.directions)

    @property
    def mrr(self) -> float:
        return sum(1.0 / d.rank for d in self.directions if d.rank) / len(self.directions)


async def evaluate_related(
    finder: FindRelatedItems, links: Sequence[GoldenLink], *, rerank: bool
) -> RelatedReport:
    """Ask for the related items of both ends of each link.

    `finder` must have no `ItemLinks`: then the recorded links do not move an item up, and the
    measure is of the similarity only. An item that we do not have counts as not found.
    """
    directions: list[Direction] = []
    for link in links:
        # `/find-related` searches the repository of the source. A link between two repositories
        # can only be found by a search of all of them.
        across = link.source.rsplit("#", 1)[0].lower() != link.target.rsplit("#", 1)[0].lower()
        for source, target in ((link.source, link.target), (link.target, link.source)):
            repository, number = source.rsplit("#", 1)
            hits = await finder.find(
                repository, int(number), any_repository=across, limit=LIMIT, rerank=rerank
            )
            keys = [f"{h.repository}#{h.number}".lower() for h in hits or []]
            rank = keys.index(target.lower()) + 1 if target.lower() in keys else None
            directions.append(Direction(source, target, rank))
    return RelatedReport(tuple(directions))
