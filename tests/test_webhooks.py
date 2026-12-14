import pytest
from fastapi.testclient import TestClient

from indexer.app import create_app
from indexer.config import Settings


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(settings=Settings()))


def test_prints_json_delivery(client: TestClient, capsys: pytest.CaptureFixture[str]) -> None:
    response = client.post(
        "/webhooks/github",
        json={"zen": "Keep it logically awesome.", "hook_id": 1},
        headers={"X-GitHub-Event": "ping", "X-GitHub-Delivery": "abc-123"},
    )

    assert response.status_code == 202
    assert response.json() == {"status": "received"}
    out = capsys.readouterr().out
    assert "x-github-event: ping" in out
    assert "x-github-delivery: abc-123" in out
    assert '"zen": "Keep it logically awesome."' in out


def test_prints_non_json_body(client: TestClient, capsys: pytest.CaptureFixture[str]) -> None:
    response = client.post("/webhooks/github", content=b"payload=%7B%7D")

    assert response.status_code == 202
    assert "payload=%7B%7D" in capsys.readouterr().out
