"""A webhook delivery, as the core sees it."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType

# The IDs can become folder names or file names, and anyone who can sign a body controls them.
# Allow only letters, digits, `_` and `-`, so a value can never leave its folder.
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")


class InvalidDeliveryError(ValueError):
    """An ID header of the delivery is missing or has characters that are not allowed."""


@dataclass(frozen=True)
class Delivery:
    """One verified webhook delivery: the headers and the body, as received.

    The names of the headers are in lower case. The IDs come from the headers:
    `delivery_id` is `X-GitHub-Delivery`, and `target_id` is
    `X-GitHub-Hook-Installation-Target-ID` (the repository ID). GitHub sends a redelivery
    with the same `delivery_id`.

    This is the base class. A later change can add a subclass for each event type (for
    example one for `issues`) that reads its own fields from the body.
    """

    headers: Mapping[str, str]
    body: bytes
    received_at: datetime | None = field(default=None, compare=False)
    """When the service received it. Only a delivery that was read from the store has it."""

    def __post_init__(self) -> None:
        lower = {name.lower(): value for name, value in self.headers.items()}
        object.__setattr__(self, "headers", MappingProxyType(lower))
        for name in ("delivery_id", "target_id"):
            if not SAFE_ID.fullmatch(getattr(self, name)):
                raise InvalidDeliveryError(f"Missing or invalid {name}")

    @property
    def delivery_id(self) -> str:
        return self.headers.get("x-github-delivery", "")

    @property
    def target_id(self) -> str:
        return self.headers.get("x-github-hook-installation-target-id", "")

    @property
    def event(self) -> str | None:
        return self.headers.get("x-github-event")

    @property
    def action(self) -> str | None:
        """The `"action"` of the payload, for example `opened` or `synchronize`.

        It is None when the body is not a JSON object, when it has no `"action"`, or when the
        value is not a safe name (see `SAFE_ID`): a caller can use it as a folder name.
        """
        try:
            payload = json.loads(self.body)
        except ValueError:
            return None
        action = payload.get("action") if isinstance(payload, dict) else None
        if isinstance(action, str) and SAFE_ID.fullmatch(action):
            return action
        return None
