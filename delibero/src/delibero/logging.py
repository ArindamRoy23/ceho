"""Process logging: one level, one stderr handler, one JSON line.

This logger belongs to Delibero. It does not import the hot path and it does
not load ``.env``. ``configure`` reads ``LOG_LEVEL`` and sets the process level.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import traceback
from collections.abc import Mapping
from datetime import datetime, timezone
from types import TracebackType

INVALID_LOG_LEVEL = "LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL"
_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}
_RESERVED_FIELDS = frozenset({"ts", "level", "logger", "msg", "exc"})
_OWNERS = ("delibero", "sqlalchemy", "LiteLLM")
_CHILDREN = ("sqlalchemy.engine", "sqlalchemy.pool")

_handler: logging.Handler | None = None


class LoggingConfigurationError(ValueError):
    """Raised when the level passed to :func:`configure` is not a standard level."""


class _Logger:
    """Standard-library logger whose keyword arguments become JSON fields."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def debug(self, msg: str, **fields: object) -> None:
        self._emit(logging.DEBUG, msg, fields)

    def info(self, msg: str, **fields: object) -> None:
        self._emit(logging.INFO, msg, fields)

    def warning(self, msg: str, **fields: object) -> None:
        self._emit(logging.WARNING, msg, fields)

    def error(self, msg: str, **fields: object) -> None:
        self._emit(logging.ERROR, msg, fields)

    def critical(self, msg: str, **fields: object) -> None:
        self._emit(logging.CRITICAL, msg, fields)

    def exception(self, msg: str, **fields: object) -> None:
        self._emit(logging.ERROR, msg, fields, exc_info=True)

    def _emit(
        self,
        level: int,
        msg: str,
        fields: Mapping[str, object],
        *,
        exc_info: bool = False,
    ) -> None:
        if not self._logger.isEnabledFor(level):
            return
        extra = dict(fields)
        requested = extra.pop("exc_info", None)
        self._logger.log(
            level,
            msg,
            extra={"delibero_fields": extra},
            exc_info=exc_info or requested is True,
        )


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = getattr(record, "delibero_fields", None)
        return _json_line(
            record.created,
            record.levelname,
            record.name,
            record.getMessage(),
            fields if isinstance(fields, dict) else None,
            record.exc_info,
        )


def get_logger(name: str) -> _Logger:
    """Return the process logger for ``name``. Bind it once at module scope."""
    return _Logger(logging.getLogger(name))


def configure(environment: Mapping[str, str] | None = None) -> None:
    """Set the process-global level from ``LOG_LEVEL`` and write JSON to stderr.

    An explicit mapping is used as given. With no mapping, read the process
    environment. This does not load ``.env``. An unknown level is written to
    stderr and raised before the handler is installed.
    """
    source = os.environ if environment is None else environment
    _install(_accepted_level(source))


def reset_logging() -> None:
    """Remove the handler installed by :func:`configure`."""
    global _handler
    handler = _handler
    _handler = None
    if handler is None:
        return
    for name in (*_OWNERS, *_CHILDREN):
        lib = logging.getLogger(name)
        lib.removeHandler(handler)
        lib.setLevel(logging.NOTSET)
        lib.propagate = True


def _accepted_level(environment: Mapping[str, str]) -> str:
    name = environment.get("LOG_LEVEL", "INFO").strip()
    if name not in _LEVELS:
        sys.stderr.write(INVALID_LOG_LEVEL + "\n")
        raise LoggingConfigurationError(INVALID_LOG_LEVEL)
    return name


def _install(level_name: str) -> None:
    """Attach the stderr handler at ``level_name`` for the rest of the process."""
    global _handler
    numeric = _LEVELS[level_name]
    if _handler is None:
        _handler = logging.StreamHandler(sys.stderr)
        _handler.setFormatter(_JsonFormatter())
    _handler.setLevel(numeric)
    _attach_owners(numeric)
    _release_children()


def _attach_owners(level: int) -> None:
    handler = _handler
    if handler is None:
        return
    for name in _OWNERS:
        lib = logging.getLogger(name)
        lib.setLevel(level)
        lib.propagate = False
        if handler not in lib.handlers:
            lib.addHandler(handler)


def _release_children() -> None:
    handler = _handler
    if handler is None:
        return
    for name in _CHILDREN:
        lib = logging.getLogger(name)
        lib.setLevel(logging.NOTSET)
        lib.propagate = True
        if handler in lib.handlers:
            lib.removeHandler(handler)


def _timestamp(created: float) -> str:
    moment = datetime.fromtimestamp(created, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _exc_payload(
    exc_info: tuple[type[BaseException] | None, BaseException | None, TracebackType | None]
    | tuple[None, None, None]
    | None,
) -> dict[str, str] | None:
    if not exc_info:
        return None
    exc_type, exc_value, exc_tb = exc_info
    if exc_type is None:
        return None
    return {
        "type": exc_type.__name__,
        "msg": "" if exc_value is None else str(exc_value),
        "trace": "".join(traceback.format_exception(exc_type, exc_value, exc_tb)),
    }


def _json_line(
    created: float,
    level: str,
    logger_name: str,
    msg: str,
    fields: Mapping[str, object] | None,
    exc_info: tuple[type[BaseException] | None, BaseException | None, TracebackType | None]
    | tuple[None, None, None]
    | None,
) -> str:
    payload: dict[str, object] = {
        "ts": _timestamp(created),
        "level": level,
        "logger": logger_name,
        "msg": msg,
    }
    if fields:
        for key in sorted(fields):
            if key not in _RESERVED_FIELDS:
                payload[key] = fields[key]
    exc = _exc_payload(exc_info)
    if exc is not None:
        payload["exc"] = exc
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
