"""GitHub webhook receiver.

For now this endpoint only prints each delivery to stdout, so the tunnel and the
webhook setup can be tested. Signature checks and storage come later.
"""

import json

from fastapi import APIRouter, Request, status
from pydantic import BaseModel

router = APIRouter(tags=["webhooks"])


class Received(BaseModel):
    status: str = "received"


@router.post("/webhooks/github", status_code=status.HTTP_202_ACCEPTED)
async def github_webhook(request: Request) -> Received:
    """Print the delivery (headers and body) to stdout and acknowledge it."""
    body = await request.body()
    try:
        payload = json.dumps(json.loads(body), indent=2)
    except ValueError:
        payload = body.decode("utf-8", errors="replace")
    headers = "\n".join(f"{name}: {value}" for name, value in request.headers.items())
    print(f"--- GitHub webhook ---\n{headers}\n\n{payload}\n--- end ---", flush=True)
    return Received()
