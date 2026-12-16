"""`DeliveryStore` adapter that saves to one main store and also to some copy stores."""

import logging
from collections.abc import Sequence

from indexer.domain.delivery import Delivery
from indexer.ports.delivery_store import DeliveryStore, DeliveryStoreWithJobs

logger = logging.getLogger(__name__)


class DeliveryStoreWithCopiesAdapter:
    """Saves each delivery to `primary`, and then to every store in `copies`.

    The primary store is the one that counts. If it fails, `save` fails, and GitHub can send
    the delivery again. A copy is for the developer (for example the files in `tmp/`): if a
    copy fails, the adapter logs the error and goes on, so a full disk does not lose a
    delivery. `save` returns the locations of the primary store and then those of the copies
    that worked.
    """

    def __init__(self, primary: DeliveryStore, copies: Sequence[DeliveryStore]) -> None:
        self._primary = primary
        self._copies = tuple(copies)

    async def save(self, delivery: Delivery) -> list[str]:
        return await self._copy_to_all(delivery, await self._primary.save(delivery))

    async def save_with_job(self, delivery: Delivery, kind: str, key: int) -> list[str]:
        """Save the delivery and its job in the primary store, and the delivery in the copies."""
        if not isinstance(self._primary, DeliveryStoreWithJobs):
            raise TypeError("The primary store cannot save a job.")
        locations = await self._primary.save_with_job(delivery, kind, key)
        return await self._copy_to_all(delivery, locations)

    async def _copy_to_all(self, delivery: Delivery, locations: list[str]) -> list[str]:
        for copy in self._copies:
            try:
                locations += await copy.save(delivery)
            except Exception:
                logger.exception("Could not save a copy of delivery %s", delivery.delivery_id)
        return locations
