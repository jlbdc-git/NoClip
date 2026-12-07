"""Logging setup for the engine.

Protocol rules: stdout is reserved exclusively for JSON-RPC messages.
All human-readable logging goes to stderr and to a rotating file inside
<data_root>/logs/.
"""
from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from typing import Optional

LOGGER_NAME = "engine"
LOG_FILENAME = "engine.log"
MAX_LOG_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3

_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}


def level_from_name(name: str) -> int:
    return _LEVELS.get((name or "INFO").upper(), logging.INFO)


def setup_logging(log_dir: Optional[str], level_name: str = "INFO") -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level_from_name(level_name))
    logger.propagate = False

    # Reset handlers so settings-driven reconfiguration works cleanly.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)-7s %(threadName)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream = logging.StreamHandler()  # stderr
    stream.setFormatter(formatter)
    logger.addHandler(stream)

    if log_dir:
        try:
            os.makedirs(log_dir, exist_ok=True)
            file_handler = RotatingFileHandler(
                os.path.join(log_dir, LOG_FILENAME),
                maxBytes=MAX_LOG_BYTES,
                backupCount=BACKUP_COUNT,
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except OSError as exc:
            logger.warning("Could not attach file handler at %s: %s", log_dir, exc)

    return logger


def set_level(logger: logging.Logger, level_name: str) -> None:
    logger.setLevel(level_from_name(level_name))
