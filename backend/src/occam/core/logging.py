"""Structured logging.

One JSON object per line on stdout, with redaction applied in the formatter so
no call site can forget it, and request context attached automatically.

A note on the timestamp: `strftime` has no millisecond directive. Writing
`%Y-%m-%dT%H:%M:%S.%03dZ` looks right and raises `ValueError` on every single
line on Windows, which is a spectacular way to take down a service with a
logging change. The milliseconds are formatted separately from `record.msecs`.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from .config import Settings, get_settings
from .context import context_fields
from .redaction import redact_mapping, redact_text

# Attributes LogRecord always carries. Anything else a caller attached via
# `extra=` is application data and belongs in the output.
_STANDARD_ATTRIBUTES = frozenset(
    {
        "args", "asctime", "created", "exc_info", "exc_text", "filename",
        "funcName", "levelname", "levelno", "lineno", "module", "msecs",
        "message", "msg", "name", "pathname", "process", "processName",
        "relativeCreated", "stack_info", "thread", "threadName", "taskName",
    }
)


def _iso_timestamp(record: logging.LogRecord) -> str:
    moment = datetime.fromtimestamp(record.created, tz=UTC)
    return f"{moment.strftime('%Y-%m-%dT%H:%M:%S')}.{int(record.msecs):03d}Z"


def _extra_fields(record: logging.LogRecord) -> dict[str, Any]:
    return {
        key: value
        for key, value in record.__dict__.items()
        if key not in _STANDARD_ATTRIBUTES and not key.startswith("_")
    }


class JsonFormatter(logging.Formatter):
    """Machine-readable output for anything that ships logs."""

    def __init__(self, service_name: str, environment: str) -> None:
        super().__init__()
        self.service_name = service_name
        self.environment = environment

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": _iso_timestamp(record),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact_text(record.getMessage()),
            "service": self.service_name,
            "env": self.environment,
        }
        payload.update(context_fields())
        payload.update(redact_mapping(_extra_fields(record)))

        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))

        # `default=str` so an unexpected type in a log field degrades to its
        # repr rather than taking down the logging call that was trying to
        # report a problem.
        return json.dumps(payload, default=str, separators=(",", ":"))


class ConsoleFormatter(logging.Formatter):
    """Human-readable output for local development."""

    def format(self, record: logging.LogRecord) -> str:
        head = f"{_iso_timestamp(record)} {record.levelname:<5} {record.name}"
        line = f"{head}  {redact_text(record.getMessage())}"

        extras = {**context_fields(), **redact_mapping(_extra_fields(record))}
        extras.pop("actor_kind", None)
        if extras:
            rendered = " ".join(f"{key}={value}" for key, value in sorted(extras.items()))
            line = f"{line}  [{rendered}]"

        if record.exc_info:
            line = f"{line}\n{redact_text(self.formatException(record.exc_info))}"
        return line


def configure_logging(settings: Settings | None = None) -> None:
    """Install our handler as the only one on the root logger.

    Replacing rather than adding, because uvicorn and SQLAlchemy install their
    own handlers; leaving them attached produces every line twice, once
    redacted and once not.
    """
    settings = settings or get_settings()

    formatter: logging.Formatter
    if settings.log_format == "json":
        formatter = JsonFormatter(settings.service_name, settings.environment.value)
    else:
        formatter = ConsoleFormatter()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(settings.log_level.upper())

    # These three are noisy at INFO and say nothing we do not already log.
    for name in ("uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)

    # Let uvicorn's own loggers propagate to our handler instead of their
    # default one, so startup lines are JSON too.
    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True

    if settings.db_echo:
        logging.getLogger("sqlalchemy.engine").setLevel(logging.INFO)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
