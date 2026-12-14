"""The `DeliveryStore` port: where the service keeps the deliveries that it receives."""

from typing import Protocol

from indexer.domain.delivery import Delivery


class DeliveryStore(Protocol):
    """Keeps webhook deliveries.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def save(self, delivery: Delivery) -> list[str]:
        """Save the delivery and return where it is now (for the log).

        GitHub sends a redelivery with the same delivery ID. What `save` does with it is a
        choice of the adapter: the file adapter and the in-memory fake keep it as another
        entry, and the Postgres adapter is idempotent (it keeps the first one).
        """
        ...
