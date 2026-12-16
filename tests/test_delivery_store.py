"""Contract tests of the `DeliveryStore` port. Every adapter and every fake must pass them."""

import asyncio
import json
import time
from collections.abc import Callable, Coroutine, Generator
from pathlib import Path
from typing import Any

import pytest
from fakes import InMemoryDeliveryStore
from postgres_support import apply_migrations, fresh_database, needs_postgres
from psycopg_pool import AsyncConnectionPool

from indexer.adapters.outbound.delivery_store_filesystem_adapter import (
    DeliveryStoreFileSystemAdapter,
)
from indexer.adapters.outbound.delivery_store_postgres_adapter import DeliveryStorePostgresAdapter
from indexer.domain.delivery import Delivery, InvalidDeliveryError
from indexer.ports.delivery_store import DeliveryStore

Runner = Callable[[Coroutine[Any, Any, Any]], Any]

HEADERS = {"X-GitHub-Event": "ping", "X-GitHub-Delivery": "d-1"}
TARGET = {"X-GitHub-Hook-Installation-Target-ID": "42"}
HEADERS_TEXT = (
    "x-github-event: ping\nx-github-delivery: d-1\nx-github-hook-installation-target-id: 42\n"
)
BODY = b'{"zen": "Keep it logically awesome."}'


def make_delivery(body: bytes = BODY, delivery_id: str = "d-1", event: str = "ping") -> Delivery:
    headers = {**HEADERS, **TARGET, "X-GitHub-Delivery": delivery_id, "X-GitHub-Event": event}
    return Delivery(headers=headers, body=body)


@pytest.fixture
def run() -> Generator[Callable[[Coroutine[Any, Any, Any]], Any]]:
    """Run coroutines on one event loop: the Postgres pool belongs to the loop that opened it."""
    with asyncio.Runner() as runner:
        yield runner.run


@pytest.fixture(params=["memory", "filesystem", pytest.param("postgres", marks=needs_postgres)])
def kind(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def store(kind: str, tmp_path: Path, run: Runner) -> Generator[DeliveryStore]:
    if kind == "memory":
        yield InMemoryDeliveryStore()
    elif kind == "filesystem":
        yield DeliveryStoreFileSystemAdapter(tmp_path)
    else:
        with fresh_database() as url:
            apply_migrations(url)
            pool: AsyncConnectionPool = AsyncConnectionPool(url, open=False)
            run(pool.open())
            yield DeliveryStorePostgresAdapter(pool)
            run(pool.close())


def test_save_returns_where_the_delivery_is(store: DeliveryStore, run: Runner) -> None:
    locations = run(store.save(make_delivery()))

    assert locations
    assert all(isinstance(location, str) and location for location in locations)


def test_save_again_with_the_same_ids(store: DeliveryStore, kind: str, run: Runner) -> None:
    """A redelivery is a choice of the adapter: Postgres is idempotent, the others add."""
    first = run(store.save(make_delivery()))
    second = run(store.save(make_delivery(b'{"zen": "Another."}')))

    assert (first == second) is (kind == "postgres")


def test_save_accepts_a_body_that_is_not_json(store: DeliveryStore, run: Runner) -> None:
    assert run(store.save(make_delivery(b"payload=%7B%7D")))


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "a b", "x" * 101])
@pytest.mark.parametrize("field", ["target_id", "delivery_id"])
def test_delivery_rejects_an_unsafe_id(field: str, bad: str) -> None:
    header = {
        "target_id": "X-GitHub-Hook-Installation-Target-ID",
        "delivery_id": "X-GitHub-Delivery",
    }[field]
    headers = {**HEADERS, **TARGET, header: bad}

    with pytest.raises(InvalidDeliveryError):
        Delivery(headers=headers, body=BODY)


def test_delivery_rejects_a_missing_id_header() -> None:
    with pytest.raises(InvalidDeliveryError):
        Delivery(headers=TARGET, body=BODY)


def test_delivery_reads_its_fields_from_the_headers() -> None:
    delivery = make_delivery()

    assert (delivery.delivery_id, delivery.target_id, delivery.event) == ("d-1", "42", "ping")
    assert delivery.headers["x-github-event"] == "ping"  # names are in lower case


# Tests of the file layout, only for the filesystem adapter.

MS = 1_700_000_000_123


def make_store(tmp_path: Path, *times: int) -> DeliveryStoreFileSystemAdapter:
    """A file adapter with a clock that returns `times` one after the other."""
    ticks = iter(times)
    return DeliveryStoreFileSystemAdapter(tmp_path, clock=lambda: next(ticks))


def test_filesystem_saves_the_headers_and_the_json_body(tmp_path: Path) -> None:
    store = make_store(tmp_path, MS)

    locations = asyncio.run(store.save(make_delivery()))

    folder = tmp_path / "42" / "deliveries" / "other"
    assert locations == [str(folder / str(MS)), str(folder / f"{MS}.json")]
    assert (folder / str(MS)).read_text() == HEADERS_TEXT
    assert json.loads((folder / f"{MS}.json").read_text()) == json.loads(BODY)


def test_filesystem_saves_a_body_that_is_not_json_in_one_file(tmp_path: Path) -> None:
    store = make_store(tmp_path, MS)

    locations = asyncio.run(store.save(make_delivery(b"payload=%7B%7D")))

    folder = tmp_path / "42" / "deliveries" / "other"
    assert locations == [str(folder / str(MS))]
    assert (folder / str(MS)).read_text() == f"{HEADERS_TEXT}\npayload=%7B%7D\n"
    assert not (folder / f"{MS}.json").exists()


def test_filesystem_keeps_a_redelivery_as_a_new_entry(tmp_path: Path) -> None:
    store = make_store(tmp_path, MS, MS + 5000)

    asyncio.run(store.save(make_delivery()))
    asyncio.run(store.save(make_delivery(b'{"zen": "Another."}')))

    folder = tmp_path / "42" / "deliveries" / "other"
    assert sorted(path.name for path in folder.iterdir()) == [
        str(MS),
        f"{MS}.json",
        str(MS + 5000),
        f"{MS + 5000}.json",
    ]
    assert "d-1" in (folder / str(MS)).read_text()  # the delivery ID is in the headers
    assert "d-1" in (folder / str(MS + 5000)).read_text()


def test_filesystem_uses_the_next_millisecond_when_the_name_is_taken(tmp_path: Path) -> None:
    store = make_store(tmp_path, MS, MS, MS)

    first = asyncio.run(store.save(make_delivery(delivery_id="a")))
    second = asyncio.run(store.save(make_delivery(delivery_id="b")))

    folder = tmp_path / "42" / "deliveries" / "other"
    assert first == [str(folder / str(MS)), str(folder / f"{MS}.json")]
    assert second == [str(folder / str(MS + 1)), str(folder / f"{MS + 1}.json")]
    assert "x-github-delivery: a" in (folder / str(MS)).read_text()
    assert "x-github-delivery: b" in (folder / str(MS + 1)).read_text()


def test_filesystem_names_files_with_the_current_time_by_default(tmp_path: Path) -> None:
    before = time.time_ns() // 1_000_000

    [path, _] = asyncio.run(DeliveryStoreFileSystemAdapter(tmp_path).save(make_delivery()))

    after = time.time_ns() // 1_000_000
    assert before <= int(Path(path).name) <= after


# Tests of the classification: `Delivery.action` and the folders of the file adapter.


@pytest.mark.parametrize(
    ("body", "action"),
    [
        (b'{"action": "opened"}', "opened"),
        (b'{"action": "ready_for_review"}', "ready_for_review"),
        (b'{"ref": "refs/heads/main"}', None),  # a push has no action
        (b'{"action": null}', None),
        (b'{"action": 7}', None),
        (b'{"action": "../x"}', None),  # not a safe name
        (b'{"action": ""}', None),
        (b'["opened"]', None),
        (b"payload=%7B%7D", None),
    ],
)
def test_delivery_action_comes_from_the_payload(body: bytes, action: str | None) -> None:
    assert make_delivery(body, event="pull_request").action == action


@pytest.mark.parametrize(
    ("event", "body", "folder"),
    [
        ("pull_request", b'{"action": "opened"}', "pull_requests/opened"),
        ("pull_request", b'{"action": "synchronize"}', "pull_requests/synchronize"),
        ("pull_request", b'{"action": "../x"}', "pull_requests"),
        ("pull_request", b"{}", "pull_requests"),
        ("pull_request", b"payload=%7B%7D", "pull_requests"),
        ("issues", b'{"action": "opened"}', "issues/opened"),
        ("issues", b'{"action": "../x"}', "issues"),
        ("issues", b"{}", "issues"),
        ("push", b'{"ref": "refs/heads/main", "commits": []}', "push"),
        (
            "push",
            b'{"action": "opened"}',
            "push",
        ),  # only a pull request and an issue have an action folder
        ("label", b'{"action": "created"}', "labels"),  # the action is not a folder
        ("ping", BODY, "other"),
        ("star", b'{"action": "created"}', "other"),  # not classified
    ],
)
def test_filesystem_puts_each_delivery_in_the_folder_of_its_kind(
    tmp_path: Path, event: str, body: bytes, folder: str
) -> None:
    store = make_store(tmp_path, MS)

    locations = asyncio.run(store.save(make_delivery(body, event=event)))

    expected = tmp_path / "42" / "deliveries" / folder
    assert Path(locations[0]) == expected / str(MS)
    assert (expected / str(MS)).is_file()


def test_filesystem_names_a_classified_json_file_next_to_its_headers(tmp_path: Path) -> None:
    store = make_store(tmp_path, MS)

    locations = asyncio.run(
        store.save(make_delivery(b'{"action": "closed"}', event="pull_request"))
    )

    folder = tmp_path / "42" / "deliveries" / "pull_requests" / "closed"
    assert locations == [str(folder / str(MS)), str(folder / f"{MS}.json")]
    assert "x-github-event: pull_request" in (folder / str(MS)).read_text()


def test_filesystem_keeps_each_kind_in_its_own_folder(tmp_path: Path) -> None:
    store = make_store(tmp_path, MS, MS, MS)

    asyncio.run(store.save(make_delivery(b'{"action": "opened"}', "a", "pull_request")))
    asyncio.run(store.save(make_delivery(b'{"action": "closed"}', "b", "pull_request")))
    asyncio.run(store.save(make_delivery(b'{"commits": []}', "c", "push")))

    # The same millisecond in three folders is fine: no file is taken, so no name moves.
    base = tmp_path / "42" / "deliveries"
    assert (base / "pull_requests" / "opened" / str(MS)).is_file()
    assert (base / "pull_requests" / "closed" / str(MS)).is_file()
    assert (base / "push" / str(MS)).is_file()
