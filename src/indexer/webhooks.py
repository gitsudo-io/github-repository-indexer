"""GitHub webhook receiver.

Each delivery must carry a valid `X-Hub-Signature-256` header (HMAC-SHA256 of the raw
body, with the webhook secret as key). The endpoint saves each valid delivery to
`{tmp_dir}/{target id}/deliveries/` (see `save_delivery`), logs a short line
and answers it. The database comes in stage 2.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel

logger = logging.getLogger("indexer.webhooks")

router = APIRouter(tags=["webhooks"])

SIGNATURE_PREFIX = "sha256="

# The ID headers become folder names, and anyone who can sign a body controls them.
# Allow only letters, digits, `_` and `-`, so a value can never leave the folder.
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")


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


def format_preamble(request: Request) -> str:
    """Return the HTTP preamble as text: the request line, then the headers."""
    headers = "\n".join(f"{name}: {value}" for name, value in request.headers.items())
    return f"{request.method} {request.url.path}\n{headers}\n"


def save_delivery(
    tmp_dir: Path, target_id: str, delivery_id: str, preamble: str, body: bytes
) -> list[Path]:
    """Save a delivery to `{tmp_dir}/{target_id}/deliveries/` and return the files.

    A body that is JSON is split off. `{delivery_id}` then has the preamble only, and
    `{delivery_id}.json` has the body, pretty printed. If the body is not JSON, `{delivery_id}`
    has everything: the preamble, a blank line, and the body as received.

    GitHub sends a redelivery with the same delivery ID, so it replaces the files.
    """
    folder = tmp_dir / target_id / "deliveries"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / delivery_id
    json_path = folder / f"{delivery_id}.json"
    try:
        text = json.dumps(json.loads(body), indent=2)
    except ValueError:
        path.write_text(f"{preamble}\n{body.decode('utf-8', errors='replace')}\n")
        json_path.unlink(missing_ok=True)  # an earlier delivery with this ID had JSON
        return [path]
    path.write_text(preamble)
    json_path.write_text(text + "\n")
    return [path, json_path]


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

    target_id = x_github_hook_installation_target_id
    if not (
        target_id
        and x_github_delivery
        and SAFE_ID.fullmatch(target_id)
        and SAFE_ID.fullmatch(x_github_delivery)
    ):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Missing or invalid X-GitHub-Delivery or X-GitHub-Hook-Installation-Target-ID",
        )
    paths = await asyncio.to_thread(
        save_delivery,
        settings.tmp_dir,
        target_id,
        x_github_delivery,
        format_preamble(request),
        body,
    )

    try:
        payload = json.loads(body)
    except ValueError:
        logger.warning("Delivery %s: the body is not JSON. Saved to %s", x_github_delivery, paths)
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
        ", ".join(str(path) for path in paths),
    )
    if x_github_event == "ping":
        return Received(status="pong")
    return Received()
