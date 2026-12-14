"""The `DeliveryStore` port: where the service keeps the deliveries that it receives."""

from typing import Protocol

from indexer.domain.delivery import Delivery


class DeliveryStore(Protocol):
    """Keeps webhook deliveries.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def save(self, delivery: Delivery) -> list[str]:
        """Save the delivery and return where it is now (for the log).

        Each call keeps the delivery. GitHub sends a redelivery with the same IDs, and a
        second `save` of it adds another entry. It does not replace the first one.
        """
        ...
