"""`DeliveryStore` adapter that saves to one main store and also to some copy stores."""

import logging
from collections.abc import Sequence

from indexer.domain.delivery import Delivery
from indexer.ports.delivery_store import DeliveryStore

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
        locations = await self._primary.save(delivery)
        for copy in self._copies:
            try:
                locations += await copy.save(delivery)
            except Exception:
                logger.exception("Could not save a copy of delivery %s", delivery.delivery_id)
        return locations
