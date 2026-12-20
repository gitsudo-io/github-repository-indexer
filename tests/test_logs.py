import json
import logging
from pathlib import Path

from indexer.logs import errors_to_file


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
