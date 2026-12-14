"""Settings of pytest for all the tests."""

import os

import pytest


@pytest.fixture(autouse=True)
def isolate_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove the `INDEXER_*` variables of the developer, so that a test uses only its settings.

    The `.envrc` of a developer can set, for example, `INDEXER_DATABASE_URL` or
    `INDEXER_SAVE_DELIVERY_FILES=true`. A test that makes `Settings()` would then write to the
    real database or to the real `tmp/` folder. A test that needs a variable sets it itself.
    """
    for name in [name for name in os.environ if name.startswith("INDEXER_")]:
        monkeypatch.delenv(name)
