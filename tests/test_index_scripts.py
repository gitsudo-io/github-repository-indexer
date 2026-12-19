"""The `--item` option of `scripts/index-pull-requests.py` and `scripts/index-issues.py`."""

import argparse

import pytest
from postgres_support import load_script

pull_requests = load_script("index-pull-requests.py")
issues = load_script("index-issues.py")


def test_an_item_is_a_kind_and_an_id_of_the_kind_of_the_script() -> None:
    assert pull_requests.parse_item("pull_request:5918758250") == 5918758250
    assert issues.parse_item("issue:7") == 7


@pytest.mark.parametrize("text", ["pull_request", "pull_request:one", "commit:1", ":1", "1"])
def test_the_pull_request_script_refuses_a_text_that_is_not_an_item(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        pull_requests.parse_item(text)


@pytest.mark.parametrize("text", ["issue", "issue:one", "commit:1", ":1", "1"])
def test_the_issue_script_refuses_a_text_that_is_not_an_item(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        issues.parse_item(text)


def test_a_script_refuses_the_other_kind_and_says_which_script_to_use() -> None:
    with pytest.raises(argparse.ArgumentTypeError, match=r"index-issues\.py"):
        pull_requests.parse_item("issue:7")
    with pytest.raises(argparse.ArgumentTypeError, match=r"index-pull-requests\.py"):
        issues.parse_item("pull_request:7")


@pytest.mark.parametrize(
    "arguments",
    [
        ["--rebuild", "--item", "pull_request:1"],
        ["--item", "issue:1"],
        ["--item", "pull_request"],
    ],
)
def test_wrong_arguments_stop_the_script_with_code_2(
    arguments: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INDEXER_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")

    with pytest.raises(SystemExit) as stop:
        pull_requests.main(arguments)

    assert stop.value.code == 2
