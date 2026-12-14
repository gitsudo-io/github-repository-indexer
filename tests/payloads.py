"""Payloads of `pull_request` events for tests. They are made from a trimmed real payload."""

import copy
import json
from pathlib import Path
from typing import Any

PAYLOAD = json.loads((Path(__file__).parent / "fixtures" / "pull_request_opened.json").read_text())


def pr_payload(
    *,
    pr_id: int = 1,
    number: int = 1,
    title: str = "Title",
    state: str = "open",
    updated_at: str = "2026-12-14T10:00:00Z",
    repo_id: int = 10,
    repo_name: str = "indexer",
    owner_login: str = "gitsudo-io",
) -> dict[str, Any]:
    payload = copy.deepcopy(PAYLOAD)
    payload["pull_request"].update(
        id=pr_id,
        number=number,
        title=title,
        state=state,
        updated_at=updated_at,
        created_at="2026-12-14T09:00:00Z",
    )
    payload["repository"].update(id=repo_id, name=repo_name)
    payload["repository"]["owner"]["login"] = owner_login
    return payload
