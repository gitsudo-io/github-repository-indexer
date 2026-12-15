"""The `DeliveryReader` port: reads back a delivery that the store saved."""

from typing import Protocol

from indexer.domain.delivery import Delivery


class DeliveryReader(Protocol):
    """Reads saved deliveries by their ID.

    An adapter matches this port by its shape: it does not need to inherit from it.
    """

    async def get(self, delivery_id: str) -> Delivery | None:
        """Give the delivery with this ID (`X-GitHub-Delivery`), or None if it is not saved."""
        ...
