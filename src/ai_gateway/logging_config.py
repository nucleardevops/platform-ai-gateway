"""Structured logging setup (JSON logs via structlog)."""

import logging
import logging.config
import os
from typing import cast

import structlog
from structlog.stdlib import BoundLogger
from structlog.types import Processor


def set_logger() -> None:
    """Configure standard logging and structlog.

    Output is JSON when LOG_FORMAT=json or when stdout is not a terminal, and plain
    text otherwise, so logs are readable locally and parseable in Datadog.
    """
    log_format = os.getenv("LOG_FORMAT")
    log_level = os.getenv("LOG_LEVEL", "INFO").upper()

    formatter = "plain"
    if log_format == "json" or (log_format is None and not os.isatty(1)):
        formatter = "json"

    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "handlers": {
                "default": {
                    "class": "logging.StreamHandler",
                    "formatter": "plain",
                    "stream": "ext://sys.stdout",
                }
            },
            "formatters": {"plain": {"format": "%(message)s"}},
            "root": {"handlers": ["default"], "level": log_level},
            "loggers": {
                "uvicorn.access": {"handlers": ["default"], "level": "WARNING", "propagate": False},
            },
        }
    )

    processors: list[Processor] = [
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.contextvars.merge_contextvars,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
    ]
    if formatter == "json":
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer())

    structlog.configure(
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        processors=processors,
    )

    for library in ["boto3", "botocore", "urllib3", "httpx", "psycopg"]:
        logging.getLogger(library).setLevel(logging.WARNING)


def get_logger(name: str) -> BoundLogger:
    """Return a structlog logger bound to the given name."""
    return cast(BoundLogger, structlog.get_logger(name))
