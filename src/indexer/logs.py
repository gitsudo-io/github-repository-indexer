"""Logging setup for the `indexer` loggers."""

import logging

from indexer.config import LogLevel

LEVELS: dict[LogLevel, int] = {
    "critical": logging.CRITICAL,
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "info": logging.INFO,
    "debug": logging.DEBUG,
    "trace": logging.DEBUG,
}


def configure_logging(level: LogLevel) -> None:
    """Send the `indexer` logs to stderr at `level`. Safe to call more than once."""
    logger = logging.getLogger("indexer")
    logger.setLevel(LEVELS[level])
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
        logger.addHandler(handler)
