"""Fakes of the ports, for tests. They keep everything in memory."""

from indexer.domain.delivery import Delivery


class InMemoryDeliveryStore:
    """A `DeliveryStore` that keeps the deliveries in a dict."""

    def __init__(self) -> None:
        self.deliveries: dict[tuple[str, str], Delivery] = {}

    async def save(self, delivery: Delivery) -> list[str]:
        self.deliveries[(delivery.target_id, delivery.delivery_id)] = delivery
        return [f"memory:{delivery.target_id}/{delivery.delivery_id}"]
