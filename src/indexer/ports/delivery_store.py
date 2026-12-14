"""The `DeliveryStore` port: where the service keeps the deliveries that it receives."""

from typing import Protocol

from indexer.domain.delivery import Delivery


class DeliveryStore(Protocol):
    """Keeps webhook deliveries.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def save(self, delivery: Delivery) -> list[str]:
        """Save the delivery and return where it is now (for the log).

        GitHub sends a redelivery with the same IDs, so a second `save` of the same
        `target_id` and `delivery_id` replaces the first one.
        """
        ...
