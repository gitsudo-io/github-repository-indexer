"""The `DeliveryStore` port: where the service keeps the deliveries that it receives."""

from typing import Protocol, runtime_checkable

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


@runtime_checkable
class DeliveryStoreWithJobs(DeliveryStore, Protocol):
    """A store that can save a delivery and a job for it in one transaction (see ADR 0007)."""

    async def save_with_job(self, delivery: Delivery, kind: str, key: int) -> list[str]:
        """Save the delivery and a pending job of this kind and key, or neither.

        It returns the locations.

        A redelivery adds no job while the job of the first delivery waits. After that job
        started, it makes one more job. This is harmless: the job reads the saved event, and
        the projection ignores an event that is older than the data.
        """
        ...
