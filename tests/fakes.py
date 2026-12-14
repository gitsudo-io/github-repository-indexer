"""Fakes of the ports, for tests. They keep everything in memory."""

from indexer.domain.delivery import Delivery


class InMemoryDeliveryStore:
    """A `DeliveryStore` that keeps the deliveries in a list."""

    def __init__(self) -> None:
        self.deliveries: list[Delivery] = []

    async def save(self, delivery: Delivery) -> list[str]:
        self.deliveries.append(delivery)
        return [f"memory:{delivery.target_id}/{len(self.deliveries)}"]
