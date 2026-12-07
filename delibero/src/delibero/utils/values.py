"""Parsers for an id, an instant, and a number.

Accept, vectorize, and memory share this module. It does not open a connection
and it does not log.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime


def identifier(value: object) -> str | None:
    """Return a non-empty id string, or None. A bool is not an id."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def instant(value: object) -> datetime | None:
    """Return a datetime from a datetime or an ISO-8601 string, or None."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
    return None


def number(value: object) -> int | float | None:
    """Return an int or a float. A bool is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def named_id(
    payload: Mapping[str, object],
    message: Mapping[str, object],
    key: str,
) -> str | None:
    """Read ``key`` from the payload when the payload has it, otherwise from the message."""
    if key in payload:
        return identifier(payload.get(key))
    return identifier(message.get(key))


def time_text(value: object) -> str | None:
    """Return a timestamp as text. A number becomes its decimal text."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    parsed = number(value)
    if parsed is None:
        return None
    return str(parsed)
