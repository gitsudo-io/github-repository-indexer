"""GitHub webhook receiver.

Each delivery must carry a valid `X-Hub-Signature-256` header (HMAC-SHA256 of the raw
body, with the webhook secret as key). The endpoint saves each valid delivery with the
`DeliveryStore` port (see `indexer.ports.delivery_store`), logs a short line and answers it.
This module is an inbound adapter: it turns the HTTP request into a call. The composition
root, `create_app`, picks the adapter of the port.
"""

import hashlib
import hmac
import json
import logging
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel

from indexer.domain.delivery import Delivery, InvalidDeliveryError
from indexer.domain.job import job_key
from indexer.ports.delivery_store import DeliveryStore, DeliveryStoreWithJobs
from indexer.ports.job_runner import JobRunner
from indexer.services.delivery_projector import DeliveryProjector, Outcome

logger = logging.getLogger("indexer.webhooks")

router = APIRouter(tags=["webhooks"])

SIGNATURE_PREFIX = "sha256="


class Received(BaseModel):
    status: str = "received"


def sign(secret: bytes, body: bytes) -> str:
    """Return the `X-Hub-Signature-256` value for `body`."""
    return SIGNATURE_PREFIX + hmac.new(secret, body, hashlib.sha256).hexdigest()


def signature_is_valid(secret: bytes, body: bytes, signature: str | None) -> bool:
    """Compare the signature with the expected one, in constant time."""
    if signature is None:
        return False
    return hmac.compare_digest(sign(secret, body), signature)


async def project(request: Request, delivery: Delivery) -> None:
    """Update the tables of the data model. The delivery is saved already, so never fail.

    If the projection fails, GitHub gets 202 all the same, because a new try would not help and
    the event is safe. The error is in the log, and `scripts/rebuild-tables.py` repairs the table.
    """
    projector: DeliveryProjector | None = request.app.state.projector
    if projector is None:
        return
    try:
        outcome = await projector.project(delivery)
    except Exception:
        logger.exception(
            "Delivery %s: the projection failed. The delivery is saved. "
            "Run scripts/rebuild-tables.py to repair the table.",
            delivery.delivery_id,
        )
        return
    if outcome is not Outcome.IGNORED:  # the projector already logged "ignoring ..."
        logger.info("Delivery %s: projection %s", delivery.delivery_id, outcome)


@router.post("/webhooks/github", status_code=status.HTTP_202_ACCEPTED)
async def github_webhook(
    request: Request,
    x_hub_signature_256: Annotated[str | None, Header()] = None,
    x_github_event: Annotated[str | None, Header()] = None,
    x_github_delivery: Annotated[str | None, Header()] = None,
    x_github_hook_installation_target_id: Annotated[str | None, Header()] = None,
) -> Received:
    """Verify the delivery, save it, log it, and acknowledge it."""
    body = await request.body()
    settings = request.app.state.settings
    secret = (
        settings.github_webhook_secret.get_secret_value()
        if settings.github_webhook_secret is not None
        else ""
    )
    if not secret:
        # An empty secret is the same as no secret. An empty key lets anyone sign a delivery.
        logger.error("INDEXER_GITHUB_WEBHOOK_SECRET is not set. Rejecting the delivery.")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Webhook secret is not set")

    if not signature_is_valid(secret.encode(), body, x_hub_signature_256):
        logger.warning("Rejected delivery %s: bad or missing signature", x_github_delivery)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")

    try:
        delivery = Delivery(headers=dict(request.headers), body=body)
    except InvalidDeliveryError:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Missing or invalid X-GitHub-Delivery or X-GitHub-Hook-Installation-Target-ID",
        ) from None
    store: DeliveryStore = request.app.state.delivery_store
    runner: JobRunner | None = request.app.state.job_runner
    key = job_key(delivery) if runner is not None else None
    if key is not None and isinstance(store, DeliveryStoreWithJobs):
        # The job does the projection and the indexing (ADR 0007). The event and the job are
        # saved in one transaction, so a job never exists without its event.
        locations = await store.save_with_job(delivery, key)
    else:
        locations = await store.save(delivery)
        key = None

    try:
        payload = json.loads(body)
    except ValueError:
        logger.warning(
            "Delivery %s: the body is not JSON. Saved to %s", x_github_delivery, locations
        )
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Body is not JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Body is not a JSON object")

    repository = payload.get("repository")
    repo = repository.get("full_name") if isinstance(repository, dict) else None
    logger.info(
        "Delivery %s: event=%s action=%s repo=%s saved to %s",
        x_github_delivery,
        x_github_event,
        payload.get("action"),
        repo,
        ", ".join(locations),
    )
    if key is not None and runner is not None:
        logger.info("Delivery %s: job queued for pull request %s", x_github_delivery, key)
        runner.notify()
    elif runner is None:
        await project(request, delivery)
    if x_github_event == "ping":
        return Received(status="pong")
    return Received()
