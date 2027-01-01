"""Tests of `parse_issue_event`, with a trimmed real issue (yaml-schema #35) in an event."""

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from indexer.domain.issue_snapshot import InvalidIssueEventError, parse_issue_event

FIXTURE = Path(__file__).parent / "fixtures" / "issues_opened.json"


@pytest.fixture
def payload() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


def test_it_reads_the_issue_the_repository_and_the_owner(payload: dict[str, Any]) -> None:
    snapshot = parse_issue_event(payload)

    assert (snapshot.owner_id, snapshot.owner_name, snapshot.owner_type) == (
        174069561,
        "yaml-schema",
        "Organization",
    )
    assert (snapshot.repository_id, snapshot.repository_name, snapshot.repository_visibility) == (
        807908635,
        "yaml-schema",
        "public",
    )
    assert snapshot.repository_description == "Validate YAML documents using a YAML schema"
    assert (snapshot.issue_id, snapshot.number, snapshot.state) == (4016585472, 35, "closed")
    assert snapshot.title.startswith("Behavior conflict between")
    assert snapshot.body is not None
    assert snapshot.created_at == datetime(2026, 3, 3, 13, 7, 31, tzinfo=UTC)
    assert snapshot.updated_at == datetime(2026, 3, 10, 9, 12, 32, tzinfo=UTC)


def test_it_reads_the_reason_the_author_the_close_time_and_the_address(
    payload: dict[str, Any],
) -> None:
    snapshot = parse_issue_event(payload)

    assert snapshot.state_reason == "completed"
    assert snapshot.author_login == "qay21"
    assert snapshot.closed_at == datetime(2026, 3, 10, 9, 12, 32, tzinfo=UTC)
    assert snapshot.html_url == "https://github.com/yaml-schema/yaml-schema/issues/35"


def test_it_reads_the_labels(payload: dict[str, Any]) -> None:
    [label] = parse_issue_event(payload).labels

    assert (label.id, label.name, label.color) == (7016135312, "bug", "d73a4a")
    assert label.description == "Something isn't working"


def test_an_open_issue_has_no_reason_and_no_close_time(payload: dict[str, Any]) -> None:
    payload["issue"].update(state="open", state_reason=None, closed_at=None)

    snapshot = parse_issue_event(payload)

    assert (snapshot.state_reason, snapshot.closed_at) == (None, None)


def test_a_new_reason_is_accepted(payload: dict[str, Any]) -> None:
    """GitHub can add reasons. We do not check the value."""
    payload["issue"]["state_reason"] = "duplicate"

    assert parse_issue_event(payload).state_reason == "duplicate"


def test_a_deleted_account_has_no_author(payload: dict[str, Any]) -> None:
    payload["issue"]["user"] = None

    assert parse_issue_event(payload).author_login is None


def test_a_body_and_a_description_can_be_null(payload: dict[str, Any]) -> None:
    payload["issue"]["body"] = None
    payload["repository"]["description"] = None

    snapshot = parse_issue_event(payload)

    assert snapshot.body is None
    assert snapshot.repository_description is None


def test_a_payload_without_labels_has_none(payload: dict[str, Any]) -> None:
    payload["issue"].pop("labels")

    assert parse_issue_event(payload).labels == ()


def test_a_label_that_is_listed_twice_counts_once(payload: dict[str, Any]) -> None:
    payload["issue"]["labels"] *= 2

    assert len(parse_issue_event(payload).labels) == 1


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
        ("issue", ...),
        ("repository", ...),
        ("repository.owner", ...),
        ("issue.id", ...),
        ("issue.id", "4016585472"),
        ("issue.id", True),
        ("issue.number", None),
        ("issue.title", None),
        ("issue.state", "merged"),
        ("issue.state", ...),
        ("issue.state_reason", 5),
        ("issue.created_at", ...),
        ("issue.updated_at", "yesterday"),
        ("issue.updated_at", "2026-03-10T09:12:32"),  # no time zone
        ("issue.closed_at", "2026-03-10T09:12:32"),  # no time zone
        ("issue.user", "qay21"),
        ("issue.user.login", None),
        ("issue.html_url", 7),
        ("issue.labels", "bug"),
        ("issue.labels", ["bug"]),
        ("repository.id", ...),
        ("repository.visibility", "secret"),
        ("repository.owner.login", ...),
    ],
)
def test_it_rejects_a_payload_with_a_missing_or_wrong_field(
    payload: dict[str, Any], path: str, value: object
) -> None:
    with pytest.raises(InvalidIssueEventError):
        parse_issue_event(break_payload(payload, path, value))


@pytest.mark.parametrize("payload", [None, [], "text", 7, {}])
def test_it_rejects_a_payload_that_is_not_an_event(payload: object) -> None:
    with pytest.raises(InvalidIssueEventError):
        parse_issue_event(payload)


def test_a_pull_request_event_is_not_an_issue_event() -> None:
    """A `pull_request` payload has no `issue`: the two parsers do not read each other's events."""
    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "pull_request_opened.json").read_text()
    )

    with pytest.raises(InvalidIssueEventError):
        parse_issue_event(payload)


def test_a_nul_character_in_the_title_or_the_body_is_escaped(payload: dict[str, Any]) -> None:
    """Postgres cannot store U+0000 in a text column."""
    payload["issue"].update(title="a\x00b", body="\x00c\x00\x00")

    snapshot = parse_issue_event(payload)

    assert (snapshot.title, snapshot.body) == (r"a\x00b", r"\x00c\x00\x00")
