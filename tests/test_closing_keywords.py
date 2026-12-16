"""The closing keywords in the body of a pull request."""

import pytest
from payloads import pr_payload

from indexer.domain.closing_keywords import closing_references
from indexer.domain.pull_request_snapshot import parse_pull_request_event


def found(body: str | None) -> list[tuple[str, int]]:
    return list(closing_references(body, "Owner/Repo"))


@pytest.mark.parametrize(
    "keyword",
    ["close", "closes", "closed", "fix", "fixes", "fixed", "resolve", "resolves", "resolved"],
)
def test_each_keyword_in_each_form(keyword: str) -> None:
    for body in (f"{keyword} #10", f"{keyword.upper()} #10", f"{keyword.title()}: #10"):
        assert found(body) == [("owner/repo", 10)], body


def test_other_repository_and_many_issues() -> None:
    body = "Resolves #10, resolves #123, resolves Octo-Org/octo-repo#100. Fixes #10"

    assert found(body) == [("owner/repo", 10), ("owner/repo", 123), ("octo-org/octo-repo", 100)]


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        "See #10",
        "prefix-fixes #10",
        "Closes#10",
        "Closes #10abc",
        "<!-- Fixes #123 -->",
        "<!--\nFixes #123\n",
        "Use `Fixes #1` here",
        "```\nFixes #1\n```",
        "~~~\nFixes #1\n~~~",
    ],
)
def test_what_is_not_a_link(body: str | None) -> None:
    assert found(body) == []


def test_the_second_number_needs_its_own_keyword() -> None:
    assert found("Closes #10, #11") == [("owner/repo", 10)]


def test_only_a_pull_request_to_the_default_branch_closes_issues() -> None:
    payload = pr_payload()
    payload["pull_request"]["body"] = "Closes #4"
    payload["repository"]["default_branch"] = payload["pull_request"]["base"]["ref"]
    assert parse_pull_request_event(payload).closes == (("gitsudo-io/indexer", 4),)

    payload["repository"]["default_branch"] = "another"
    assert parse_pull_request_event(payload).closes == ()
