"""Logging setup. One rotating file handler plus console output."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
ROOT_NAME = "etl"


def setup_logging(log_dir: Path | str, level: int = logging.INFO, console: bool = True) -> logging.Logger:
    """Configure the 'etl' logger. Safe to call more than once (handlers are replaced)."""
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(ROOT_NAME)
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    formatter = logging.Formatter(LOG_FORMAT)
    file_handler = RotatingFileHandler(log_dir / "etl.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        logger.addHandler(stream)
    return logger


def get_logger(name: str) -> logging.Logger:
    """Child logger, e.g. get_logger('extract') -> 'etl.extract'."""
    return logging.getLogger(f"{ROOT_NAME}.{name}")
