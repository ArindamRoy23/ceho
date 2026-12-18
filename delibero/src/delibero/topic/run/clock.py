"""UTC timestamps stored on document nodes and operations."""

from __future__ import annotations

from datetime import datetime, timezone

_STAMP = "%Y-%m-%dT%H:%M:%S."


def format_timestamp(moment: datetime) -> str:
    """Format ``moment`` as UTC ISO-8601 with millisecond precision and a ``Z`` suffix."""
    utc = moment.astimezone(timezone.utc)
    return utc.strftime(_STAMP) + f"{utc.microsecond // 1000:03d}Z"


def now_timestamp() -> str:
    """Return the current UTC time in the stored form."""
    return format_timestamp(datetime.now(timezone.utc))
