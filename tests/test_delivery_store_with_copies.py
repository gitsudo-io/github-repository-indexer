"""Tests of `DeliveryStoreWithCopiesAdapter`."""

import asyncio
import logging

import pytest
from fakes import InMemoryDeliveryStore

from indexer.adapters.outbound.delivery_store_with_copies_adapter import (
    DeliveryStoreWithCopiesAdapter,
)
from indexer.domain.delivery import Delivery

DELIVERY = Delivery(
    headers={"X-GitHub-Delivery": "d-1", "X-GitHub-Hook-Installation-Target-ID": "42"},
    body=b"{}",
)


class FailingStore:
    async def save(self, delivery: Delivery) -> list[str]:
        raise OSError("disk full")


def test_it_saves_to_the_primary_store_and_to_every_copy() -> None:
    primary, first, second = (
        InMemoryDeliveryStore(),
        InMemoryDeliveryStore(),
        InMemoryDeliveryStore(),
    )
    store = DeliveryStoreWithCopiesAdapter(primary, [first, second])

    asyncio.run(store.save(DELIVERY))

    assert [len(s.deliveries) for s in (primary, first, second)] == [1, 1, 1]


def test_it_returns_the_locations_of_the_primary_store_first() -> None:
    store = DeliveryStoreWithCopiesAdapter(InMemoryDeliveryStore(), [InMemoryDeliveryStore()])

    assert asyncio.run(store.save(DELIVERY)) == ["memory:42/1", "memory:42/1"]


def test_a_failing_copy_is_logged_and_does_not_fail_the_save(
    caplog: pytest.LogCaptureFixture,
) -> None:
    primary, after = InMemoryDeliveryStore(), InMemoryDeliveryStore()
    store = DeliveryStoreWithCopiesAdapter(primary, [FailingStore(), after])

    with caplog.at_level(logging.ERROR):
        locations = asyncio.run(store.save(DELIVERY))

    assert locations == ["memory:42/1", "memory:42/1"]  # the primary and the copy that worked
    assert len(after.deliveries) == 1  # the copy after the failing one still ran
    assert "Could not save a copy of delivery d-1" in caplog.text


def test_a_failing_primary_store_fails_the_save_and_no_copy_runs() -> None:
    copy = InMemoryDeliveryStore()
    store = DeliveryStoreWithCopiesAdapter(FailingStore(), [copy])

    with pytest.raises(OSError, match="disk full"):
        asyncio.run(store.save(DELIVERY))

    assert copy.deliveries == []
