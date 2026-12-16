"""Tests of the webhook when the service runs jobs: it saves a job and does not project."""

import json
from typing import Any

import pytest
from fakes import InMemoryDeliveryStore, RecordingRunner
from fastapi.testclient import TestClient
from payloads import issue_payload, pr_payload
from pydantic import SecretStr

from indexer.app import JobsNeedAJobStoreError, MissingDatabaseUrlError, create_app
from indexer.config import Settings
from indexer.domain.delivery import Delivery
from indexer.domain.job import ISSUE_JOB, PULL_REQUEST_JOB, job_for
from indexer.webhooks import sign

SECRET = "It's a Secret to Everybody"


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
        app = create_app(
            settings=Settings(github_webhook_secret=SecretStr(SECRET)),
            delivery_store=self.store,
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


def test_an_issue_event_saves_an_issue_job_and_wakes_the_runner(setup: Setup) -> None:
    with setup.client:
        response = post(setup.client, issue_payload(issue_id=7), event="issues")

    assert response.status_code == 202
    assert setup.store.jobs == [(ISSUE_JOB, 7)]
    assert setup.runner.calls == ["start", "notify", "stop"]


def test_the_job_of_an_issue_event_has_the_id_of_the_issue() -> None:
    assert job_for(delivery(issue_payload(issue_id=42), event="issues")) == (ISSUE_JOB, 42)
    assert job_for(delivery({"issue": {}}, event="issues")) is None
    assert job_for(delivery(issue_payload(), event="pull_request")) is None


def test_another_event_is_saved_and_gets_no_job(setup: Setup) -> None:
    with setup.client:
        response = post(setup.client, {"ref": "refs/heads/main"}, event="push")

    assert response.status_code == 202
    assert setup.store.job_keys == []
    assert len(setup.store.deliveries) == 1
    assert setup.runner.calls == ["start", "stop"]


def test_the_service_does_not_start_without_a_job_runner_or_a_database() -> None:
    app = create_app(
        settings=Settings(github_webhook_secret=SecretStr(SECRET)),
        delivery_store=InMemoryDeliveryStore(),
    )

    with pytest.raises(MissingDatabaseUrlError, match="job_runner"), TestClient(app):
        pass


def test_the_job_of_a_pull_request_event_has_the_id_of_the_pull_request() -> None:
    assert job_for(delivery(pr_payload(pr_id=42))) == (PULL_REQUEST_JOB, 42)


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
def test_other_deliveries_have_no_job(value: Delivery) -> None:
    assert job_for(value) is None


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
