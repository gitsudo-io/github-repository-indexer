"""GitHub webhook receiver.

Each delivery must carry a valid `X-Hub-Signature-256` header (HMAC-SHA256 of the raw
body, with the webhook secret as key). The endpoint logs the event and answers it.
Nothing is stored yet. That comes in stage 2.
"""

import hashlib
import hmac
import json
import logging
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel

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


def log_request(request: Request, body: bytes) -> None:
    """Log the whole request: request line, headers and body (JSON is pretty printed)."""
    try:
        text = json.dumps(json.loads(body), indent=2)
    except ValueError:
        text = body.decode("utf-8", errors="replace")
    headers = "\n".join(f"{name}: {value}" for name, value in request.headers.items())
    logger.info(
        "Received %s %s\n%s\n\n%s\n--- end of request ---",
        request.method,
        request.url.path,
        headers,
        text,
    )


@router.post("/webhooks/github", status_code=status.HTTP_202_ACCEPTED)
async def github_webhook(
    request: Request,
    x_hub_signature_256: Annotated[str | None, Header()] = None,
    x_github_event: Annotated[str | None, Header()] = None,
    x_github_delivery: Annotated[str | None, Header()] = None,
) -> Received:
    """Verify the delivery, log it, and acknowledge it."""
    body = await request.body()
    log_request(request, body)
    secret = request.app.state.settings.github_webhook_secret
    if secret is None:
        logger.error("INDEXER_GITHUB_WEBHOOK_SECRET is not set. Rejecting the delivery.")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Webhook secret is not set")

    if not signature_is_valid(secret.get_secret_value().encode(), body, x_hub_signature_256):
        logger.warning("Rejected delivery %s: bad or missing signature", x_github_delivery)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")

    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Body is not JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Body is not a JSON object")

    repository = payload.get("repository")
    repo = repository.get("full_name") if isinstance(repository, dict) else None
    logger.info(
        "Delivery %s: event=%s action=%s repo=%s",
        x_github_delivery,
        x_github_event,
        payload.get("action"),
        repo,
    )
    if x_github_event == "ping":
        return Received(status="pong")
    return Received()
