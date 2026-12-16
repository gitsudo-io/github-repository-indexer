import json
from pathlib import Path

import pytest
from fakes import InMemoryDeliveryStore, RecordingRunner
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import SecretStr

from indexer.adapters.outbound.delivery_store_filesystem_adapter import (
    DeliveryStoreFileSystemAdapter,
)
from indexer.adapters.outbound.delivery_store_with_copies_adapter import (
    DeliveryStoreWithCopiesAdapter,
)
from indexer.app import MissingWebhookSecretError, create_app
from indexer.config import Settings
from indexer.webhooks import sign

SECRET = "It's a Secret to Everybody"
PING = {"zen": "Keep it logically awesome.", "hook_id": 1, "repository": {"full_name": "o/r"}}
STAR = {
    "action": "created",
    "starred_at": "2026-01-01T00:00:00Z",
    "repository": {"full_name": "o/r"},
}
ISSUE = {"action": "opened", "issue": {"number": 7}, "repository": {"full_name": "o/r"}}


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    settings = Settings(github_webhook_secret=SecretStr(SECRET))
    # These tests look at the files. The service needs a store that can save a job too.
    store = DeliveryStoreWithCopiesAdapter(
        InMemoryDeliveryStore(), [DeliveryStoreFileSystemAdapter(tmp_path)]
    )
    return TestClient(
        create_app(settings=settings, delivery_store=store, job_runner=RecordingRunner())
    )


def post(
    client: TestClient,
    payload: object,
    event: str,
    signature: str | None = "",
    delivery: str | None = "abc-123",
    target_id: str | None = "9876",
) -> Response:
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json", "X-GitHub-Event": event}
    if delivery is not None:
        headers["X-GitHub-Delivery"] = delivery
    if target_id is not None:
        headers["X-GitHub-Hook-Installation-Target-ID"] = target_id
    if signature is not None:
        headers["X-Hub-Signature-256"] = signature or sign(SECRET.encode(), body)
    return client.post("/webhooks/github", content=body, headers=headers)


def test_sign_matches_github_documented_example() -> None:
    # Test vector from the GitHub documentation on validating webhook deliveries.
    assert sign(b"It's a Secret to Everybody", b"Hello, World!") == (
        "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    )


def test_ping_is_answered(client: TestClient) -> None:
    response = post(client, PING, "ping")

    assert response.status_code == 202
    assert response.json() == {"status": "pong"}


def test_event_is_accepted_and_logged(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="indexer.webhooks")

    response = post(client, STAR, "star")

    assert response.status_code == 202
    assert response.json() == {"status": "received"}
    assert "Delivery abc-123: event=star action=created repo=o/r" in caplog.text


def test_missing_signature_is_rejected(client: TestClient) -> None:
    assert post(client, PING, "ping", signature=None).status_code == 401


def test_wrong_signature_is_rejected(client: TestClient) -> None:
    assert post(client, PING, "ping", signature="sha256=" + "0" * 64).status_code == 401


def test_signature_with_another_secret_is_rejected(client: TestClient) -> None:
    body = json.dumps(PING).encode()
    response = post(client, PING, "ping", signature=sign(b"other secret", body))

    assert response.status_code == 401


def test_changed_body_is_rejected(client: TestClient) -> None:
    signature = sign(SECRET.encode(), json.dumps(PING).encode())
    response = post(client, {**PING, "hook_id": 2}, "ping", signature=signature)

    assert response.status_code == 401


def test_signature_without_prefix_is_rejected(client: TestClient) -> None:
    signature = sign(SECRET.encode(), json.dumps(PING).encode()).removeprefix("sha256=")

    assert post(client, PING, "ping", signature=signature).status_code == 401


def test_body_that_is_not_an_object_is_rejected(client: TestClient) -> None:
    assert post(client, [1, 2], "ping").status_code == 400


def test_delivery_is_rejected_when_no_secret_is_set() -> None:
    client = TestClient(create_app(settings=Settings(github_webhook_secret=None)))

    assert post(client, PING, "ping").status_code == 503


def test_delivery_signed_with_an_empty_secret_is_rejected() -> None:
    """An empty secret (for example from `.envrc`) must count as not set."""
    client = TestClient(create_app(settings=Settings(github_webhook_secret=SecretStr(""))))
    body = json.dumps(PING).encode()

    response = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "ping",
            "X-GitHub-Delivery": "d-empty",
            "X-GitHub-Hook-Installation-Target-ID": "1",
            "X-Hub-Signature-256": sign(b"", body),
        },
    )

    assert response.status_code == 503


def saved_names(tmp_path: Path) -> list[str]:
    """The names of the saved files for target 9876."""
    folder = tmp_path / "9876" / "deliveries" / "other"
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def test_delivery_is_split_into_headers_and_json_body(client: TestClient, tmp_path: Path) -> None:
    response = post(client, STAR, "star")

    assert response.status_code == 202
    folder = tmp_path / "9876" / "deliveries" / "other"
    [name, json_name] = saved_names(tmp_path)
    assert name.isdigit()  # the time of the save, in milliseconds
    assert json_name == f"{name}.json"
    headers_text = (folder / name).read_text()
    assert "x-github-event: star" in headers_text
    assert "x-github-delivery: abc-123" in headers_text
    assert "x-github-hook-installation-target-id: 9876" in headers_text
    assert "x-hub-signature-256: sha256=" in headers_text
    assert '"action"' not in headers_text  # the body is not in the headers file
    body = (folder / json_name).read_text()
    assert json.loads(body) == STAR
    assert '"action": "created"' in body  # pretty printed


def test_body_that_is_not_json_is_saved_whole_in_one_file(
    client: TestClient, tmp_path: Path
) -> None:
    body = b"payload=%7B%7D"
    response = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-Hub-Signature-256": sign(SECRET.encode(), body),
            "X-GitHub-Delivery": "abc-123",
            "X-GitHub-Hook-Installation-Target-ID": "9876",
        },
    )

    assert response.status_code == 400
    [name] = saved_names(tmp_path)
    text = (tmp_path / "9876" / "deliveries" / "other" / name).read_text()
    assert "x-github-delivery: abc-123" in text
    assert text.endswith("\n\npayload=%7B%7D\n")


def test_redelivery_is_saved_as_another_entry(client: TestClient, tmp_path: Path) -> None:
    post(client, STAR, "star")
    post(client, {**STAR, "action": "deleted"}, "star")

    folder = tmp_path / "9876" / "deliveries" / "other"
    bodies = [
        (folder / name).read_text() for name in saved_names(tmp_path) if name.endswith(".json")
    ]
    assert len(bodies) == 2
    assert any('"action": "created"' in body for body in bodies)
    assert any('"action": "deleted"' in body for body in bodies)


def test_pull_requests_issues_and_pushes_are_saved_in_their_own_folders(
    client: TestClient, tmp_path: Path
) -> None:
    pull_request = {"action": "opened", "pull_request": {"number": 3}, "repository": {}}
    push = {"ref": "refs/heads/main", "commits": [], "repository": {}}

    assert post(client, pull_request, "pull_request", delivery="d-pr").status_code == 202
    assert post(client, push, "push", delivery="d-push").status_code == 202
    assert post(client, ISSUE, "issues", delivery="d-issue").status_code == 202
    assert post(client, STAR, "star", delivery="d-star").status_code == 202

    base = tmp_path / "9876" / "deliveries"
    assert sorted(path.suffix for path in (base / "pull_requests" / "opened").iterdir()) == [
        "",
        ".json",
    ]
    assert sorted(path.suffix for path in (base / "issues" / "opened").iterdir()) == ["", ".json"]
    assert sorted(path.suffix for path in (base / "push").iterdir()) == ["", ".json"]
    assert sorted(path.suffix for path in (base / "other").iterdir()) == ["", ".json"]  # `star`


def test_payload_is_not_logged(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")

    post(client, STAR, "star")

    assert "starred_at" not in caplog.text
    assert "x-hub-signature-256" not in caplog.text


@pytest.mark.parametrize("signature", [None, "sha256=" + "0" * 64])
def test_rejected_delivery_is_not_saved(
    client: TestClient, tmp_path: Path, signature: str | None
) -> None:
    assert post(client, STAR, "star", signature=signature).status_code == 401

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("delivery", "target_id"),
    [
        (None, "9876"),
        ("abc-123", None),
        ("../../escape", "9876"),
        ("abc-123", "../escape"),
        ("a/b", "9876"),
        ("..", "9876"),
        ("abc-123", ""),
    ],
)
def test_bad_id_headers_are_rejected(
    client: TestClient, tmp_path: Path, delivery: str | None, target_id: str | None
) -> None:
    response = post(client, STAR, "star", delivery=delivery, target_id=target_id)

    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_delivery_goes_to_the_delivery_store_port() -> None:
    """The endpoint talks to the `DeliveryStore` port. It needs no files and no adapter."""
    store = InMemoryDeliveryStore()
    settings = Settings(github_webhook_secret=SecretStr(SECRET))
    client = TestClient(
        create_app(settings=settings, delivery_store=store, job_runner=RecordingRunner())
    )

    assert post(client, STAR, "star").status_code == 202

    saved = store.deliveries[0]
    assert json.loads(saved.body) == STAR
    assert saved.event == "star"


@pytest.mark.parametrize("secret", [None, SecretStr("")])
def test_service_does_not_start_without_a_secret(secret: SecretStr | None) -> None:
    app = create_app(settings=Settings(github_webhook_secret=secret))

    with (
        pytest.raises(MissingWebhookSecretError, match="INDEXER_GITHUB_WEBHOOK_SECRET"),
        TestClient(app),
    ):
        pass


def test_service_starts_with_a_secret(client: TestClient) -> None:
    with client:
        assert client.get("/healthz").status_code == 200
