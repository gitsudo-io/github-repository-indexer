"""Contract tests of the `DeliveryStore` port. Every adapter and every fake must pass them."""

import asyncio
import json
import time
from pathlib import Path

import pytest
from fakes import InMemoryDeliveryStore

from indexer.adapters.outbound.delivery_store_filesystem_adapter import (
    DeliveryStoreFileSystemAdapter,
)
from indexer.domain.delivery import Delivery, InvalidDeliveryError
from indexer.ports.delivery_store import DeliveryStore

HEADERS = {"X-GitHub-Event": "push", "X-GitHub-Delivery": "d-1"}
TARGET = {"X-GitHub-Hook-Installation-Target-ID": "42"}
HEADERS_TEXT = (
    "x-github-event: push\nx-github-delivery: d-1\nx-github-hook-installation-target-id: 42\n"
)
BODY = b'{"zen": "Keep it logically awesome."}'


def make_delivery(body: bytes = BODY, delivery_id: str = "d-1") -> Delivery:
    headers = {**HEADERS, **TARGET, "X-GitHub-Delivery": delivery_id}
    return Delivery(headers=headers, body=body)


@pytest.fixture(params=["memory", "filesystem"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> DeliveryStore:
    if request.param == "memory":
        return InMemoryDeliveryStore()
    return DeliveryStoreFileSystemAdapter(tmp_path)


def test_save_returns_where_the_delivery_is(store: DeliveryStore) -> None:
    locations = asyncio.run(store.save(make_delivery()))

    assert locations
    assert all(isinstance(location, str) and location for location in locations)


def test_save_again_with_the_same_ids_adds_another_entry(store: DeliveryStore) -> None:
    first = asyncio.run(store.save(make_delivery()))
    second = asyncio.run(store.save(make_delivery(b'{"zen": "Another."}')))

    assert first != second


def test_save_accepts_a_body_that_is_not_json(store: DeliveryStore) -> None:
    assert asyncio.run(store.save(make_delivery(b"payload=%7B%7D")))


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

    assert (delivery.delivery_id, delivery.target_id, delivery.event) == ("d-1", "42", "push")
    assert delivery.headers["x-github-event"] == "push"  # names are in lower case


# Tests of the file layout, only for the filesystem adapter.

MS = 1_700_000_000_123


def make_store(tmp_path: Path, *times: int) -> DeliveryStoreFileSystemAdapter:
    """A file adapter with a clock that returns `times` one after the other."""
    ticks = iter(times)
    return DeliveryStoreFileSystemAdapter(tmp_path, clock=lambda: next(ticks))


def test_filesystem_saves_the_headers_and_the_json_body(tmp_path: Path) -> None:
    store = make_store(tmp_path, MS)

    locations = asyncio.run(store.save(make_delivery()))

    folder = tmp_path / "42" / "deliveries"
    assert locations == [str(folder / str(MS)), str(folder / f"{MS}.json")]
    assert (folder / str(MS)).read_text() == HEADERS_TEXT
    assert json.loads((folder / f"{MS}.json").read_text()) == json.loads(BODY)


def test_filesystem_saves_a_body_that_is_not_json_in_one_file(tmp_path: Path) -> None:
    store = make_store(tmp_path, MS)

    locations = asyncio.run(store.save(make_delivery(b"payload=%7B%7D")))

    folder = tmp_path / "42" / "deliveries"
    assert locations == [str(folder / str(MS))]
    assert (folder / str(MS)).read_text() == f"{HEADERS_TEXT}\npayload=%7B%7D\n"
    assert not (folder / f"{MS}.json").exists()


def test_filesystem_keeps_a_redelivery_as_a_new_entry(tmp_path: Path) -> None:
    store = make_store(tmp_path, MS, MS + 5000)

    asyncio.run(store.save(make_delivery()))
    asyncio.run(store.save(make_delivery(b'{"zen": "Another."}')))

    folder = tmp_path / "42" / "deliveries"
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

    folder = tmp_path / "42" / "deliveries"
    assert first == [str(folder / str(MS)), str(folder / f"{MS}.json")]
    assert second == [str(folder / str(MS + 1)), str(folder / f"{MS + 1}.json")]
    assert "x-github-delivery: a" in (folder / str(MS)).read_text()
    assert "x-github-delivery: b" in (folder / str(MS + 1)).read_text()


def test_filesystem_names_files_with_the_current_time_by_default(tmp_path: Path) -> None:
    before = time.time_ns() // 1_000_000

    [path, _] = asyncio.run(DeliveryStoreFileSystemAdapter(tmp_path).save(make_delivery()))

    after = time.time_ns() // 1_000_000
    assert before <= int(Path(path).name) <= after
