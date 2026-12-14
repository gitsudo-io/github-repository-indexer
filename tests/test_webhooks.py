import json
from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import SecretStr

from indexer.app import create_app
from indexer.config import Settings
from indexer.webhooks import format_request, sign

SECRET = "It's a Secret to Everybody"
PING = {"zen": "Keep it logically awesome.", "hook_id": 1, "repository": {"full_name": "o/r"}}
ISSUE = {"action": "opened", "issue": {"number": 7}, "repository": {"full_name": "o/r"}}


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    settings = Settings(github_webhook_secret=SecretStr(SECRET), tmp_dir=tmp_path)
    return TestClient(create_app(settings=settings))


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

    response = post(client, ISSUE, "issues")

    assert response.status_code == 202
    assert response.json() == {"status": "received"}
    assert "Delivery abc-123: event=issues action=opened repo=o/r" in caplog.text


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


def test_body_that_is_not_json_is_rejected(client: TestClient) -> None:
    body = b"not json"
    response = client.post(
        "/webhooks/github",
        content=body,
        headers={"X-Hub-Signature-256": sign(SECRET.encode(), body)},
    )

    assert response.status_code == 400


def test_body_that_is_not_an_object_is_rejected(client: TestClient) -> None:
    assert post(client, [1, 2], "ping").status_code == 400


def test_delivery_is_rejected_when_no_secret_is_set() -> None:
    client = TestClient(create_app(settings=Settings(github_webhook_secret=None)))

    assert post(client, PING, "ping").status_code == 503


def test_delivery_is_saved(client: TestClient, tmp_path: Path) -> None:
    response = post(client, ISSUE, "issues")

    assert response.status_code == 202
    text = (tmp_path / "9876" / "deliveries" / "abc-123").read_text()
    request_line, _, rest = text.partition("\n")
    headers, _, body = rest.partition("\n\n")
    assert request_line == "POST /webhooks/github"
    assert "x-github-event: issues" in headers
    assert "x-github-delivery: abc-123" in headers
    assert "x-github-hook-installation-target-id: 9876" in headers
    assert "x-hub-signature-256: sha256=" in headers
    assert json.loads(body) == ISSUE
    assert '"action": "opened"' in body  # pretty printed


def test_body_that_is_not_json_is_saved_as_received() -> None:
    # A signed body that is not JSON gets 400 and is not saved, so test the text alone.
    request = Request({"type": "http", "method": "POST", "path": "/x", "headers": []})

    assert format_request(request, b"a=1&b=2") == "POST /x\n\n\na=1&b=2\n"


def test_redelivery_replaces_the_saved_file(client: TestClient, tmp_path: Path) -> None:
    post(client, ISSUE, "issues")
    post(client, {**ISSUE, "action": "closed"}, "issues")

    text = (tmp_path / "9876" / "deliveries" / "abc-123").read_text()
    assert '"action": "closed"' in text
    assert '"action": "opened"' not in text


def test_payload_is_not_logged(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")

    post(client, ISSUE, "issues")

    assert "issue" not in caplog.text.replace("event=issues", "")
    assert "x-hub-signature-256" not in caplog.text


@pytest.mark.parametrize("signature", [None, "sha256=" + "0" * 64])
def test_rejected_delivery_is_not_saved(
    client: TestClient, tmp_path: Path, signature: str | None
) -> None:
    assert post(client, ISSUE, "issues", signature=signature).status_code == 401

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
    response = post(client, ISSUE, "issues", delivery=delivery, target_id=target_id)

    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []
