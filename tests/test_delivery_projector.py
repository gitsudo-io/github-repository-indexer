"""Tests of `DeliveryProjector`, with the in-memory fake of the port. No database."""

import asyncio
import json
import logging

import pytest
from fakes import InMemoryPullRequestProjection
from payloads import pr_payload

from indexer.domain.delivery import Delivery
from indexer.services.delivery_projector import DeliveryProjector, Outcome


def delivery(body: object, event: str = "pull_request", delivery_id: str = "d-1") -> Delivery:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    headers = {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery_id,
        "X-GitHub-Hook-Installation-Target-ID": "10",
    }
    return Delivery(headers=headers, body=raw)


def project(projector: DeliveryProjector, value: Delivery) -> Outcome:
    return asyncio.run(projector.project(value))


def test_a_pull_request_event_is_applied() -> None:
    projection = InMemoryPullRequestProjection()

    outcome = project(DeliveryProjector(projection), delivery(pr_payload(pr_id=5, title="New")))

    assert outcome is Outcome.APPLIED
    assert projection.pull_requests[5].title == "New"


def test_an_older_event_is_stale_and_changes_nothing() -> None:
    projection = InMemoryPullRequestProjection()
    projector = DeliveryProjector(projection)
    project(projector, delivery(pr_payload(title="New", updated_at="2026-12-14T11:00:00Z")))

    outcome = project(
        projector, delivery(pr_payload(title="Old", updated_at="2026-12-14T10:00:00Z"))
    )

    assert outcome is Outcome.STALE
    assert projection.pull_requests[1].title == "New"


@pytest.mark.parametrize("event", ["push", "create", "ping", "issues"])
def test_an_event_that_no_projection_uses_is_ignored(event: str) -> None:
    projection = InMemoryPullRequestProjection()

    outcome = project(DeliveryProjector(projection), delivery(pr_payload(), event=event))

    assert outcome is Outcome.IGNORED
    assert projection.pull_requests == {}


@pytest.mark.parametrize(
    "body",
    [b"payload=%7B%7D", b'["not", "an", "object"]', b'{"action": "opened"}', b""],
)
def test_a_pull_request_event_that_cannot_be_read_is_invalid(
    body: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    projection = InMemoryPullRequestProjection()

    with caplog.at_level(logging.WARNING):
        outcome = project(DeliveryProjector(projection), delivery(body))

    assert outcome is Outcome.INVALID
    assert projection.pull_requests == {}
    assert "Delivery d-1: cannot project it" in caplog.text


def test_an_error_of_the_port_is_not_hidden() -> None:
    class Broken:
        async def apply(self, snapshot: object) -> bool:
            raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        project(DeliveryProjector(Broken()), delivery(pr_payload()))


def test_the_log_says_what_it_projects_and_what_it_ignores(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="indexer.projector")
    projector = DeliveryProjector(InMemoryPullRequestProjection())

    project(projector, delivery(pr_payload(), event="create"))
    project(projector, delivery(pr_payload(pr_id=5)))

    assert "ignoring create" in caplog.text
    assert "projecting pull_request.opened" in caplog.text
