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


def test_it_reads_the_draft_flag_the_author_the_branches_and_the_address(
    payload: dict[str, Any],
) -> None:
    snapshot = parse_pull_request_event(payload)

    assert snapshot.draft is True
    assert snapshot.author_login == "aisrael"
    assert (snapshot.base_ref, snapshot.head_ref) == ("main", "data-model")
    assert snapshot.html_url == "https://github.com/gitsudo-io/github-repository-indexer/pull/9"
    assert (snapshot.merged_at, snapshot.closed_at) == (None, None)


def test_it_reads_the_times_of_a_merged_pull_request(payload: dict[str, Any]) -> None:
    payload["pull_request"]["merged_at"] = "2026-12-15T08:00:00Z"
    payload["pull_request"]["closed_at"] = "2026-12-15T08:00:01Z"

    snapshot = parse_pull_request_event(payload)

    assert snapshot.merged_at == datetime(2026, 12, 15, 8, 0, 0, tzinfo=UTC)
    assert snapshot.closed_at == datetime(2026, 12, 15, 8, 0, 1, tzinfo=UTC)


def test_a_missing_draft_flag_means_not_draft(payload: dict[str, Any]) -> None:
    del payload["pull_request"]["draft"]

    assert parse_pull_request_event(payload).draft is False


def test_a_deleted_account_has_no_author(payload: dict[str, Any]) -> None:
    payload["pull_request"]["user"] = None

    assert parse_pull_request_event(payload).author_login is None


def test_a_body_and_a_description_can_be_null(payload: dict[str, Any]) -> None:
    payload["pull_request"]["body"] = None
    payload["repository"]["description"] = None

    snapshot = parse_pull_request_event(payload)

    assert snapshot.body is None
    assert snapshot.repository_description is None


def test_a_payload_without_labels_has_none(payload: dict[str, Any]) -> None:
    payload["pull_request"].pop("labels", None)

    assert parse_pull_request_event(payload).labels == ()


def test_it_reads_the_labels(payload: dict[str, Any]) -> None:
    payload["pull_request"]["labels"] = [
        {"id": 208045946, "name": "bug", "color": "d73a4a", "description": "Broken"},
        {"id": 208045947, "name": "docs", "color": "0075ca", "description": None},
    ]

    labels = parse_pull_request_event(payload).labels

    assert [(x.id, x.name, x.color, x.description) for x in labels] == [
        (208045946, "bug", "d73a4a", "Broken"),
        (208045947, "docs", "0075ca", None),
    ]


def test_a_label_that_is_listed_twice_counts_once(payload: dict[str, Any]) -> None:
    label = {"id": 1, "name": "bug", "color": "d73a4a", "description": None}
    payload["pull_request"]["labels"] = [label, label]

    assert len(parse_pull_request_event(payload).labels) == 1


@pytest.mark.parametrize(
    "labels",
    [
        "bug",
        ["bug"],
        [{"name": "bug", "color": "d73a4a"}],
        [{"id": "1", "name": "bug", "color": "d73a4a"}],
        [{"id": 1, "name": 5, "color": "d73a4a"}],
        [{"id": 1, "name": "bug", "color": None}],
    ],
)
def test_it_rejects_labels_that_are_not_valid(payload: dict[str, Any], labels: object) -> None:
    payload["pull_request"]["labels"] = labels

    with pytest.raises(InvalidPullRequestEventError):
        parse_pull_request_event(payload)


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
        ("pull_request.draft", "yes"),
        ("pull_request.user", "aisrael"),
        ("pull_request.user.login", None),
        ("pull_request.merged_at", "yesterday"),
        ("pull_request.closed_at", "2026-12-14T14:31:33"),  # no time zone
        ("pull_request.base", ...),
        ("pull_request.base.ref", 7),
        ("pull_request.head.ref", ...),
        ("pull_request.html_url", ...),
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


def test_a_nul_character_in_the_title_or_the_body_is_escaped(payload: dict[str, Any]) -> None:
    """Postgres cannot store U+0000 in a text column."""
    payload["pull_request"].update(title="a\x00b", body="\x00c\x00\x00")

    snapshot = parse_pull_request_event(payload)

    assert (snapshot.title, snapshot.body) == (r"a\x00b", r"\x00c\x00\x00")
