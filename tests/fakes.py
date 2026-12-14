"""Fakes of the ports, for tests. They keep everything in memory."""

from indexer.domain.delivery import Delivery
from indexer.domain.pull_request_snapshot import PullRequestSnapshot


class InMemoryDeliveryStore:
    """A `DeliveryStore` that keeps the deliveries in a list."""

    def __init__(self) -> None:
        self.deliveries: list[Delivery] = []

    async def save(self, delivery: Delivery) -> list[str]:
        self.deliveries.append(delivery)
        return [f"memory:{delivery.target_id}/{len(self.deliveries)}"]


class InMemoryPullRequestProjection:
    """A `PullRequestProjection` that keeps the newest snapshot of each pull request."""

    def __init__(self) -> None:
        self.pull_requests: dict[int, PullRequestSnapshot] = {}

    async def apply(self, snapshot: PullRequestSnapshot) -> bool:
        current = self.pull_requests.get(snapshot.pull_request_id)
        if current is not None and current.updated_at > snapshot.updated_at:
            return False
        self.pull_requests[snapshot.pull_request_id] = snapshot
        return True
