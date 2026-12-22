import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from uvicorn.config import LOGGING_CONFIG

from indexer.config import get_settings
from indexer.logs import configure_logging, errors_to_file, script_errors, uvicorn_log_config


def test_an_exception_goes_to_the_errors_file(tmp_path: Path) -> None:
    logger = logging.getLogger("indexer.worker")
    with errors_to_file(tmp_path):
        logger.warning("not an error")
        try:
            raise RuntimeError("no model")
        except RuntimeError:
            logger.exception("Pull request %s: the embedding failed", 7)
    logger.error("after the end")

    [line] = (tmp_path / "errors.jsonl").read_text().splitlines()
    entry = json.loads(line)
    assert entry["logger"] == "indexer.worker"
    assert entry["message"] == "Pull request 7: the embedding failed"
    assert entry["exception"] == "RuntimeError"
    assert "no model" in entry["traceback"]


def test_no_error_makes_no_file(tmp_path: Path) -> None:
    with errors_to_file(tmp_path):
        logging.getLogger("indexer.worker").warning("not an error")

    assert not (tmp_path / "errors.jsonl").exists()


def test_the_error_that_stops_a_script_goes_to_the_errors_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INDEXER_TMP_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        with pytest.raises(ValueError), script_errors("index-issues.py"):
            raise ValueError("bad vector")
    finally:
        get_settings.cache_clear()

    entry = json.loads((tmp_path / "errors.jsonl").read_text())
    assert entry["message"] == "index-issues.py failed"
    assert entry["exception"] == "ValueError"


@pytest.fixture
def clean_logging() -> Iterator[None]:
    """Give the test a root logger without the handler of an earlier test. Restore it after."""
    root = logging.getLogger()
    indexer = logging.getLogger("indexer")
    handlers, level, indexer_level = list(root.handlers), root.level, indexer.level
    root.handlers = []
    yield
    root.handlers = handlers
    root.setLevel(level)
    indexer.setLevel(indexer_level)


@pytest.mark.usefixtures("clean_logging")
def test_a_library_line_and_an_indexer_line_have_the_time(
    capfd: pytest.CaptureFixture[str],
) -> None:
    configure_logging("info")
    logging.getLogger("psycopg.pool").warning("error connecting in 'pool-1'")
    logging.getLogger("indexer.webhooks").info("Delivery 1 saved")
    logging.getLogger("indexer.webhooks").debug("not shown at info")

    lines = capfd.readouterr().err.splitlines()
    time = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}"
    assert re.fullmatch(time + r" WARNING psycopg.pool: error connecting in 'pool-1'", lines[0])
    assert re.fullmatch(time + r" INFO indexer.webhooks: Delivery 1 saved", lines[1])
    assert len(lines) == 2


@pytest.mark.usefixtures("clean_logging")
def test_configure_logging_adds_one_handler_only() -> None:
    configure_logging("info")
    configure_logging("debug")

    marked = [h for h in logging.getLogger().handlers if getattr(h, "_indexer_root_handler", False)]
    assert len(marked) == 1
    assert logging.getLogger("indexer").level == logging.DEBUG


def test_uvicorn_log_config_starts_each_line_with_the_time() -> None:
    config = uvicorn_log_config()

    assert config["formatters"]["default"]["fmt"].startswith("%(asctime)s ")
    assert config["formatters"]["access"]["fmt"].startswith("%(asctime)s ")
    assert config["loggers"].keys() == LOGGING_CONFIG["loggers"].keys()
    assert LOGGING_CONFIG["formatters"]["default"]["fmt"] == "%(levelprefix)s %(message)s"


def test_the_uvicorn_log_file_is_the_same_as_the_config() -> None:
    path = Path(__file__).parents[1] / "scripts" / "uvicorn-log.json"

    assert json.loads(path.read_text()) == uvicorn_log_config()
