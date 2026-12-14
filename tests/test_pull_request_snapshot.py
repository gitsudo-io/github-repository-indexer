"""Tests of `parse_pull_request_event`, with a trimmed payload of a real GitHub delivery."""

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from indexer.domain.pull_request_snapshot import (
    InvalidPullRequestEventError,
    parse_pull_request_event,
)

FIXTURE = Path(__file__).parent / "fixtures" / "pull_request_opened.json"


@pytest.fixture
def payload() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


def test_it_reads_the_pull_request_the_repository_and_the_owner(payload: dict[str, Any]) -> None:
    snapshot = parse_pull_request_event(payload)

    assert (snapshot.owner_id, snapshot.owner_name, snapshot.owner_type) == (
        121780924,
        "gitsudo-io",
        "Organization",
    )
    assert (snapshot.repository_id, snapshot.repository_name, snapshot.repository_visibility) == (
        1495490916,
        "github-repository-indexer",
        "public",
    )
    assert snapshot.repository_description == "Index your GitHub repository code, issues, and PRs"
    assert (snapshot.pull_request_id, snapshot.number, snapshot.state) == (5823593406, 9, "open")
    assert snapshot.title.startswith("Add the GitHub data model")
    assert snapshot.body is not None
    assert snapshot.created_at == datetime(2026, 12, 14, 14, 31, 33, tzinfo=UTC)
    assert snapshot.updated_at == snapshot.created_at


def test_a_body_and_a_description_can_be_null(payload: dict[str, Any]) -> None:
    payload["pull_request"]["body"] = None
    payload["repository"]["description"] = None

    snapshot = parse_pull_request_event(payload)

    assert snapshot.body is None
    assert snapshot.repository_description is None


@pytest.mark.parametrize(("flag", "visibility"), [(True, "private"), (False, "public")])
def test_an_old_payload_without_visibility_uses_the_private_flag(
    payload: dict[str, Any], flag: bool, visibility: str
) -> None:
    del payload["repository"]["visibility"]
    payload["repository"]["private"] = flag

    assert parse_pull_request_event(payload).repository_visibility == visibility


def break_payload(payload: dict[str, Any], path: str, value: object) -> dict[str, Any]:
    broken = copy.deepcopy(payload)
    *parents, last = path.split(".")
    target = broken
    for key in parents:
        target = target[key]
    if value is ...:
        del target[last]
    else:
        target[last] = value
    return broken


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("pull_request", ...),
        ("repository", ...),
        ("repository.owner", ...),
        ("pull_request.id", ...),
        ("pull_request.id", "5823593406"),
        ("pull_request.id", True),
        ("pull_request.number", None),
        ("pull_request.title", None),
        ("pull_request.state", "merged"),
        ("pull_request.state", ...),
        ("pull_request.created_at", ...),
        ("pull_request.updated_at", "yesterday"),
        ("pull_request.updated_at", "2026-12-14T14:31:33"),  # no time zone
        ("repository.id", ...),
        ("repository.name", 7),
        ("repository.visibility", "secret"),
        ("repository.owner.login", ...),
        ("repository.owner.type", None),
    ],
)
def test_it_rejects_a_payload_with_a_missing_or_wrong_field(
    payload: dict[str, Any], path: str, value: object
) -> None:
    with pytest.raises(InvalidPullRequestEventError):
        parse_pull_request_event(break_payload(payload, path, value))


@pytest.mark.parametrize("payload", [None, [], "text", 7, {}])
def test_it_rejects_a_payload_that_is_not_an_event(payload: object) -> None:
    with pytest.raises(InvalidPullRequestEventError):
        parse_pull_request_event(payload)
