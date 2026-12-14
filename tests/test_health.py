from fastapi.testclient import TestClient

from indexer.app import create_app
from indexer.config import Settings


def make_client(**checks) -> TestClient:
    return TestClient(create_app(settings=Settings(), readiness_checks=checks))


def test_healthz_returns_ok() -> None:
    response = make_client().get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_is_ready_with_no_checks() -> None:
    response = make_client().get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {}}


def test_readyz_reports_each_check() -> None:
    async def up() -> bool:
        return True

    async def down() -> bool:
        return False

    response = make_client(postgres=up, qdrant=down).get("/readyz")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"postgres": True, "qdrant": False},
    }


def test_readyz_treats_a_failing_check_as_not_ready() -> None:
    async def broken() -> bool:
        raise ConnectionError("refused")

    response = make_client(postgres=broken).get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"] == {"postgres": False}
