"""The handler of the `links` jobs."""

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime

from indexer.domain.event_fields import InvalidEventError
from indexer.domain.job import BatchResult, Job, describe
from indexer.domain.link_event import parse_link_event
from indexer.ports.delivery_reader import DeliveryReader
from indexer.ports.link_projection import LinkProjection

logger = logging.getLogger("indexer.links")


class ProcessLinkEvents:
    """Records the links of `issue_relates_to` and `links` events, in the order of the jobs.

    The time of a change is the time when the service received its event. A redelivery keeps the
    first time, so an old change cannot undo a newer one.
    """

    def __init__(self, deliveries: DeliveryReader, projection: LinkProjection) -> None:
        self._deliveries = deliveries
        self._projection = projection

    async def process(self, jobs: Sequence[Job]) -> BatchResult:
        done: list[int] = []
        failed: list[int] = []
        error: str | None = None
        for job in sorted(jobs, key=lambda job: job.id):
            try:
                await self._record(job)
            except Exception as failure:
                logger.exception("Job %s: cannot record the links", job.id)
                error = describe(failure)
                failed.append(job.id)
            else:
                done.append(job.id)
        return BatchResult(done=tuple(done), failed=tuple(failed), error=error)

    async def _record(self, job: Job) -> None:
        delivery = await self._deliveries.get(job.delivery_id) if job.delivery_id else None
        if delivery is None:
            logger.warning("Job %s: it has no delivery in the store", job.id)
            return
        try:
            change = parse_link_event(delivery.event or "", json.loads(delivery.body))
        except (ValueError, InvalidEventError) as error:
            logger.warning("Job %s: cannot read delivery %s: %s", job.id, job.delivery_id, error)
            return
        if change is not None:
            await self._projection.apply(change, delivery.received_at or datetime.now(UTC))
