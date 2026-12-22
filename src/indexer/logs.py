"""Logging setup for the `indexer` loggers."""

import copy
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from uvicorn.config import LOGGING_CONFIG

from indexer.config import LogLevel, get_settings

LEVELS: dict[LogLevel, int] = {
    "critical": logging.CRITICAL,
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "info": logging.INFO,
    "debug": logging.DEBUG,
    "trace": logging.DEBUG,
}


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
"""The format of each log line of the application and of the libraries, with the local time."""

UVICORN_DEFAULT_FORMAT = "%(asctime)s %(levelprefix)s %(message)s"
UVICORN_ACCESS_FORMAT = (
    '%(asctime)s %(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s'
)

_HANDLER_MARK = "_indexer_root_handler"


def configure_logging(level: LogLevel) -> None:
    """Send the logs to stderr with the time. Safe to call more than once.

    The root logger gets one handler, so a library that uses `logging` (for example
    `psycopg_pool`) also shows the time. The root logger keeps the level `warning`. The
    `indexer` loggers use `level` and send their lines to the root handler.
    """
    root = logging.getLogger()
    if root.level == logging.NOTSET or root.level > logging.WARNING:
        root.setLevel(logging.WARNING)
    if not any(getattr(handler, _HANDLER_MARK, False) for handler in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        setattr(handler, _HANDLER_MARK, True)
        root.addHandler(handler)
    logging.getLogger("indexer").setLevel(LEVELS[level])


def uvicorn_log_config() -> dict[str, Any]:
    """The log configuration of uvicorn, with the time at the start of each line.

    It is `uvicorn.config.LOGGING_CONFIG` with two format strings changed.
    `scripts/uvicorn-log.json` is a copy, for the option `--log-config`.
    """
    config = copy.deepcopy(LOGGING_CONFIG)
    config["formatters"]["default"]["fmt"] = UVICORN_DEFAULT_FORMAT
    config["formatters"]["access"]["fmt"] = UVICORN_ACCESS_FORMAT
    return config


ERRORS_FILE = "errors.jsonl"
"""The file in `INDEXER_TMP_DIR` that keeps the errors: one JSON object on each line."""


class JsonLinesFormatter(logging.Formatter):
    """One log record as one line of JSON, with the traceback of its exception."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info and record.exc_info[0] is not None:
            entry["exception"] = record.exc_info[0].__name__
            entry["traceback"] = self.formatException(record.exc_info)
        return json.dumps(entry)


@contextmanager
def errors_to_file(directory: Path) -> Iterator[None]:
    """Also add each error of the `indexer` loggers to `errors.jsonl` in `directory`.

    The file stays when the service stops, so the cause of a failed job is not lost with the
    terminal. The file is made on the first error.
    """
    directory.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(directory / ERRORS_FILE, encoding="utf-8", delay=True)
    handler.setLevel(logging.ERROR)
    handler.setFormatter(JsonLinesFormatter())
    logger = logging.getLogger("indexer")
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        handler.close()


@contextmanager
def script_errors(script: str) -> Iterator[None]:
    """For one run of a script: add its errors to `errors.jsonl`, also the one that stops it.

    The exception goes on to the caller, which reports it to the user.
    """
    with errors_to_file(get_settings().tmp_dir):
        try:
            yield
        except Exception:
            logging.getLogger("indexer.scripts").exception("%s failed", script)
            raise
