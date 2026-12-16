"""Payloads of `pull_request` and `issues` events for tests, made from trimmed real data."""

import copy
import json
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures"
PAYLOAD = json.loads((FIXTURES / "pull_request_opened.json").read_text())
ISSUE_PAYLOAD = json.loads((FIXTURES / "issues_opened.json").read_text())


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
    labels: list[str] | None = None,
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
    if labels is not None:
        payload["pull_request"]["labels"] = [label_payload(name) for name in labels]
    return payload


def label_payload(name: str, *, description: str | None = None, color: str = "d73a4a") -> dict:
    """A label as GitHub sends it. The ID comes from the name: the same name is the same label."""
    label_id = 1000 + sum(ord(char) for char in name)
    return {
        "id": label_id,
        "node_id": f"LA_{label_id}",
        "url": f"https://api.github.com/repos/gitsudo-io/indexer/labels/{name}",
        "name": name,
        "color": color,
        "default": False,
        "description": description,
    }


def rest_pull_request(**kwargs: Any) -> dict[str, Any]:
    """An item of `GET /repos/{owner}/{repo}/pulls`: a pull request with `base.repo`, and no
    `repository` object. The arguments are the ones of `pr_payload`."""
    payload = pr_payload(**kwargs)
    item = payload["pull_request"]
    item["base"] = {"ref": "main", "repo": payload["repository"]}
    return item


def issue_payload(
    *,
    issue_id: int = 1,
    number: int = 1,
    title: str = "Title",
    state: str = "open",
    updated_at: str = "2026-12-14T10:00:00Z",
    repo_id: int = 10,
    repo_name: str = "indexer",
    owner_login: str = "gitsudo-io",
    labels: list[str] | None = None,
) -> dict[str, Any]:
    """The payload of an `issues` event. The arguments are the ones of `pr_payload`."""
    payload = copy.deepcopy(ISSUE_PAYLOAD)
    payload["issue"].update(
        id=issue_id,
        number=number,
        title=title,
        state=state,
        updated_at=updated_at,
        created_at="2026-12-14T09:00:00Z",
        closed_at=updated_at if state == "closed" else None,
        state_reason="completed" if state == "closed" else None,
    )
    payload["repository"].update(id=repo_id, name=repo_name)
    payload["repository"]["owner"]["login"] = owner_login
    if labels is not None:
        payload["issue"]["labels"] = [label_payload(name) for name in labels]
    return payload


def rest_issue(**kwargs: Any) -> dict[str, Any]:
    """An item of `GET /repos/{owner}/{repo}/issues`: an issue with no `repository` object.
    The arguments are the ones of `issue_payload`."""
    return issue_payload(**kwargs)["issue"]


def rest_repository(**kwargs: Any) -> dict[str, Any]:
    """The object of `GET /repos/{owner}/{repo}`. The arguments are the ones of `issue_payload`."""
    return issue_payload(**kwargs)["repository"]
