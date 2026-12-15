"""Tests of the webhook when the service runs jobs: it saves a job and does not project."""

import json
from typing import Any

import pytest
from fakes import InMemoryDeliveryStore, InMemoryPullRequestProjection
from fastapi.testclient import TestClient
from payloads import pr_payload
from pydantic import SecretStr

from indexer.app import JobsNeedAJobStoreError, create_app
from indexer.config import Settings
from indexer.domain.delivery import Delivery
from indexer.domain.job import job_key
from indexer.services.delivery_projector import DeliveryProjector
from indexer.webhooks import sign

SECRET = "It's a Secret to Everybody"


class RecordingRunner:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def start(self) -> None:
        self.calls.append("start")

    def notify(self) -> None:
        self.calls.append("notify")

    def stop(self) -> None:
        self.calls.append("stop")


def delivery(body: object, event: str = "pull_request") -> Delivery:
    headers = {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": "d-1",
        "X-GitHub-Hook-Installation-Target-ID": "10",
    }
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return Delivery(headers=headers, body=raw)


def post(client: TestClient, payload: object, event: str = "pull_request") -> Any:
    body = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": "d-1",
        "X-GitHub-Hook-Installation-Target-ID": "10",
        "X-Hub-Signature-256": sign(SECRET.encode(), body),
    }
    return client.post("/webhooks/github", content=body, headers=headers)


class Setup:
    def __init__(self) -> None:
        self.store = InMemoryDeliveryStore()
        self.runner = RecordingRunner()
        self.projection = InMemoryPullRequestProjection()
        app = create_app(
            settings=Settings(github_webhook_secret=SecretStr(SECRET)),
            delivery_store=self.store,
            projector=DeliveryProjector(self.projection),
            job_runner=self.runner,
        )
        self.client = TestClient(app)


@pytest.fixture
def setup() -> Setup:
    return Setup()


def test_a_pull_request_event_saves_a_job_and_wakes_the_runner(setup: Setup) -> None:
    with setup.client:
        response = post(setup.client, pr_payload(pr_id=5))

    assert response.status_code == 202
    assert setup.store.job_keys == [5]
    assert len(setup.store.deliveries) == 1
    assert setup.runner.calls == ["start", "notify", "stop"]


def test_the_request_does_not_project_when_a_job_does(setup: Setup) -> None:
    with setup.client:
        post(setup.client, pr_payload(pr_id=5))

    assert setup.projection.pull_requests == {}


def test_another_event_is_saved_and_gets_no_job(setup: Setup) -> None:
    with setup.client:
        response = post(setup.client, {"ref": "refs/heads/main"}, event="push")

    assert response.status_code == 202
    assert setup.store.job_keys == []
    assert len(setup.store.deliveries) == 1
    assert setup.runner.calls == ["start", "stop"]


def test_without_a_runner_the_request_projects_as_before() -> None:
    store = InMemoryDeliveryStore()
    projection = InMemoryPullRequestProjection()
    app = create_app(
        settings=Settings(github_webhook_secret=SecretStr(SECRET)),
        delivery_store=store,
        projector=DeliveryProjector(projection),
    )

    with TestClient(app) as client:
        post(client, pr_payload(pr_id=5))

    assert 5 in projection.pull_requests
    assert store.job_keys == []


def test_the_key_of_a_job_is_the_id_of_the_pull_request() -> None:
    assert job_key(delivery(pr_payload(pr_id=42))) == 42


@pytest.mark.parametrize(
    "value",
    [
        delivery(pr_payload(), event="push"),
        delivery(b"not json"),
        delivery({"pull_request": {}}),
        delivery({"pull_request": {"id": "5"}}),
        delivery({"pull_request": {"id": True}}),
        delivery([1, 2]),
    ],
)
def test_other_deliveries_have_no_key(value: Delivery) -> None:
    assert job_key(value) is None


def test_the_service_does_not_start_if_its_store_cannot_save_a_job() -> None:
    class PlainStore:
        async def save(self, delivery: Delivery) -> list[str]:
            return []

    app = create_app(
        settings=Settings(github_webhook_secret=SecretStr(SECRET)),
        delivery_store=PlainStore(),
        job_runner=RecordingRunner(),
    )

    with pytest.raises(JobsNeedAJobStoreError), TestClient(app):
        pass
