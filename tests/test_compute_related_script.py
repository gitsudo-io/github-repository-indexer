"""`scripts/compute-related.py`, with fakes."""

import argparse
import asyncio
from datetime import UTC, datetime

import pytest
from fakes import (
    FakeReranker,
    HashEmbedder,
    InMemoryRelatedItemsStore,
    InMemorySearchBackend,
    SearchDocument,
)
from postgres_support import load_script

from indexer.domain.pull_request_search import IndexablePullRequest
from indexer.domain.search import ItemKind
from indexer.ports.related_items_store import PendingSelection

script = load_script("compute-related.py")
EMBEDDER = HashEmbedder(64)


def doc(id_: int, title: str) -> SearchDocument:
    [vector] = asyncio.run(EMBEDDER.embed_documents([title]))
    return SearchDocument(id_, id_, title, "Body", "open", "a/one", (), vector)


def day(number: int) -> datetime:
    return datetime(2026, 1, number, 12, tzinfo=UTC)


class Setup:
    def __init__(self) -> None:
        self.backend = InMemorySearchBackend(
            [doc(1, "Retry the webhook"), doc(2, "Retry webhook handler"), doc(3, "Build image")]
        )
        self.store = InMemoryRelatedItemsStore()
        self.store.current = {
            d.key: IndexablePullRequest(d.id, d.title, d.body).content_hash
            for d in self.backend.documents
        }
        # The pull request 3 is in another repository. Day 1 is the oldest item.
        self.store.created = {
            (ItemKind.PULL_REQUEST, 1): ("a/one", day(1)),
            (ItemKind.PULL_REQUEST, 2): ("a/one", day(2)),
            (ItemKind.PULL_REQUEST, 3): ("a/two", day(3)),
        }
        self.lines: list[str] = []

    def run(
        self, *, rebuild: bool = False, selection: PendingSelection | None = None
    ) -> tuple[int, int]:
        return asyncio.run(
            script.compute_all(
                self.backend,
                self.store,
                FakeReranker(),
                rebuild=rebuild,
                selection=selection,
                write=self.lines.append,
            )
        )

    def computed(self) -> list[int]:
        """The IDs of the lists that the script made, in the order of the work."""
        return [int(line.rsplit(" ", 1)[1]) for line in self.lines if line.startswith("[")]


def test_it_computes_the_lists_that_are_missing_and_then_does_nothing() -> None:
    setup = Setup()

    assert setup.run() == (3, 0)
    assert {id_ for _, id_ in setup.store.lists} == {1, 2, 3}
    assert setup.run() == (0, 0)


def test_it_computes_again_the_list_of_a_pull_request_whose_text_changed() -> None:
    setup = Setup()
    setup.run()
    setup.backend.documents[1].title = "A new title"
    setup.store.current[ItemKind.PULL_REQUEST, 2] = IndexablePullRequest(
        2, "A new title", "Body"
    ).content_hash

    assert setup.run() == (1, 0)
    assert setup.run() == (0, 0)


def test_rebuild_computes_every_list_again() -> None:
    setup = Setup()
    setup.run()

    assert setup.run(rebuild=True) == (3, 0)


def test_one_failure_does_not_stop_the_others() -> None:
    setup = Setup()
    setup.store.indexed = {
        (ItemKind.PULL_REQUEST, 1),
        (ItemKind.PULL_REQUEST, 3),
    }

    assert setup.run() == (2, 1)
    assert any("pull_request 2" in line and line.startswith("error") for line in setup.lines)


def test_it_works_from_the_oldest_item_to_the_newest_by_default() -> None:
    setup = Setup()

    assert setup.run() == (3, 0)
    assert setup.computed() == [1, 2, 3]


def test_backward_works_from_the_newest_item_to_the_oldest() -> None:
    setup = Setup()

    assert setup.run(selection=PendingSelection(direction="backward")) == (3, 0)
    assert setup.computed() == [3, 2, 1]


def test_repository_keeps_the_items_of_one_repository_and_the_rest_wait() -> None:
    setup = Setup()

    assert setup.run(selection=PendingSelection(repository="a/two")) == (1, 0)
    assert setup.computed() == [3]
    assert setup.run() == (2, 0)


def test_item_keeps_only_the_listed_items_and_the_rest_wait() -> None:
    setup = Setup()
    items = ((ItemKind.PULL_REQUEST, 3), (ItemKind.PULL_REQUEST, 1))

    assert setup.run(selection=PendingSelection(items=items)) == (2, 0)
    assert setup.computed() == [1, 3]
    assert setup.run() == (1, 0)
    assert setup.computed()[-1] == 2


def test_an_item_with_a_current_list_is_not_computed_again() -> None:
    setup = Setup()
    setup.run()
    selection = PendingSelection(items=((ItemKind.PULL_REQUEST, 2),))

    assert setup.run(selection=selection) == (0, 0)


def test_force_computes_again_the_lists_that_are_current_and_replaces_them() -> None:
    setup = Setup()
    setup.run()
    before = dict(setup.store.lists)

    assert setup.run() == (0, 0)
    assert setup.run(selection=PendingSelection(force=True)) == (3, 0)
    assert len(setup.computed()) == 6
    assert all(setup.store.lists[key][1] > before[key][1] for key in before)


def test_force_works_with_the_other_limits() -> None:
    setup = Setup()
    setup.run()
    item = ((ItemKind.PULL_REQUEST, 2),)

    assert setup.run(selection=PendingSelection(force=True, items=item)) == (1, 0)
    assert setup.computed()[-1] == 2
    assert setup.run(selection=PendingSelection(force=True, repository="a/two")) == (1, 0)
    assert setup.computed()[-1] == 3


def test_force_does_not_delete_a_list_first_so_a_failed_item_keeps_its_list() -> None:
    setup = Setup()
    setup.run()
    old = setup.store.lists[ItemKind.PULL_REQUEST, 2]
    setup.store.indexed = {(ItemKind.PULL_REQUEST, 1), (ItemKind.PULL_REQUEST, 3)}

    assert setup.run(selection=PendingSelection(force=True)) == (2, 1)
    assert setup.store.lists[ItemKind.PULL_REQUEST, 2] == old


def test_after_and_before_do_not_include_their_times() -> None:
    setup = Setup()

    assert setup.run(selection=PendingSelection(after=day(1), before=day(3))) == (1, 0)
    assert setup.computed() == [2]


def test_first_and_last_keep_the_oldest_or_the_newest_after_the_time_window() -> None:
    setup = Setup()
    assert setup.run(selection=PendingSelection(last=2)) == (2, 0)
    assert setup.computed() == [2, 3]

    setup = Setup()
    assert setup.run(selection=PendingSelection(first=2, after=day(1))) == (2, 0)
    assert setup.computed() == [2, 3]

    setup = Setup()
    selection = PendingSelection(first=2, direction="backward")
    assert setup.run(selection=selection) == (2, 0)
    assert setup.computed() == [2, 1]


def test_an_unknown_repository_is_an_error() -> None:
    setup = Setup()

    with pytest.raises(LookupError, match="a/nothing"):
        setup.run(selection=PendingSelection(repository="a/nothing"))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", datetime(1970, 1, 1, tzinfo=UTC)),
        ("1780000000", datetime.fromtimestamp(1780000000, UTC)),
        ("-86400", datetime(1969, 12, 31, tzinfo=UTC)),
        ("2026-12-01", datetime(2026, 12, 1, tzinfo=UTC)),
        ("2026-12-01T08:30:00", datetime(2026, 12, 1, 8, 30, tzinfo=UTC)),
        ("2026-12-01T08:30:00Z", datetime(2026, 12, 1, 8, 30, tzinfo=UTC)),
        ("2026-12-01T10:30:00+02:00", datetime(2026, 12, 1, 8, 30, tzinfo=UTC)),
    ],
)
def test_a_time_is_whole_seconds_since_the_epoch_or_iso_8601(text: str, expected: datetime) -> None:
    parsed = script.parse_time(text)

    assert parsed == expected
    assert parsed.tzinfo is not None


@pytest.mark.parametrize("text", ["", "yesterday", "2026-13-01", "1.5", "99999999999999999999"])
def test_a_text_that_is_not_a_time_is_refused(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError, match="not a time"):
        script.parse_time(text)


@pytest.mark.parametrize(
    "arguments",
    [
        ["--first", "2", "--last", "1"],
        ["--first", "0"],
        ["--last", "-3"],
        ["--first", "many"],
        ["--after", "2026-12-02", "--before", "2026-12-01"],
        ["--after", "yesterday"],
        ["--direction", "sideways"],
        ["--rebuild", "--repository", "a/one"],
        ["--rebuild", "--first", "5"],
        ["--rebuild", "--item", "pull_request:1"],
        ["--rebuild", "--force"],
        ["--item", "pull_request"],
        ["--item", "pull_request:one"],
        ["--item", "commit:1"],
        ["--item", ":1"],
        ["--item", "pull_request:1", "--item", "pull_request:1"],
    ],
)
def test_wrong_arguments_stop_the_script_with_code_2(
    arguments: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INDEXER_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")

    with pytest.raises(SystemExit) as stop:
        script.main(arguments)

    assert stop.value.code == 2


def test_an_item_is_a_kind_and_an_id() -> None:
    assert script.parse_item("pull_request:5918758250") == (ItemKind.PULL_REQUEST, 5918758250)
    assert script.parse_item("issue:7") == (ItemKind.ISSUE, 7)


def test_rebuild_may_use_a_direction() -> None:
    setup = Setup()
    setup.run()

    assert setup.run(rebuild=True, selection=PendingSelection(direction="backward")) == (3, 0)
    assert setup.computed()[-3:] == [3, 2, 1]
