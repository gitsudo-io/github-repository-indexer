"""The use case that turns a saved delivery into rows of the data model."""

import json
import logging
from enum import StrEnum

from indexer.domain.delivery import Delivery
from indexer.domain.pull_request_snapshot import (
    InvalidPullRequestEventError,
    parse_pull_request_event,
)
from indexer.ports.pull_request_projection import PullRequestProjection

logger = logging.getLogger("indexer.projector")


class Outcome(StrEnum):
    APPLIED = "applied"  # the tables have the new data
    STALE = "stale"  # the table has a newer version of the pull request: nothing changed
    IGNORED = "ignored"  # an event that no projection uses
    INVALID = "invalid"  # a `pull_request` event with a payload that we cannot read


class DeliveryProjector:
    """Projects a delivery into the tables that are made from the events.

    The delivery is already saved. It is the source of truth, and `scripts/rebuild-tables.py`
    can make the tables again from it. So an event that we cannot read is not an error here: the
    projector logs it and returns `Outcome.INVALID`.
    """

    def __init__(self, pull_requests: PullRequestProjection) -> None:
        self._pull_requests = pull_requests

    async def project(self, delivery: Delivery) -> Outcome:
        name = ".".join(part for part in (delivery.event, delivery.action) if part)
        if delivery.event != "pull_request":
            logger.info("Delivery %s: ignoring %s", delivery.delivery_id, name)
            return Outcome.IGNORED
        logger.info("Delivery %s: projecting %s", delivery.delivery_id, name)
        try:
            snapshot = parse_pull_request_event(json.loads(delivery.body))
        except (ValueError, InvalidPullRequestEventError) as error:
            logger.warning("Delivery %s: cannot project it: %s", delivery.delivery_id, error)
            return Outcome.INVALID
        applied = await self._pull_requests.apply(snapshot)
        return Outcome.APPLIED if applied else Outcome.STALE
