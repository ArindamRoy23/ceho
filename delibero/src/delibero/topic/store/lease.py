"""One writer at a time. The lock is a Postgres advisory lock held across the model call."""
# TODO:: This is policy, might need revisit when scaled

from __future__ import annotations

import hashlib

from sqlalchemy import text
from sqlalchemy.engine import Connection


class AdvisoryLease:
    """Hold a session lock until the block exits. The transaction is not held."""

    def __init__(self, connection: Connection, name: str) -> None:
        self._connection = connection
        self._key = _lock_key(name)
        self._held = False

    def __enter__(self) -> AdvisoryLease:
        self._connection.execute(
            text("SELECT pg_advisory_lock(:key)"),
            {"key": self._key},
        )
        self._connection.commit()
        self._held = True
        return self

    def __exit__(self, *args: object) -> None:
        if not self._held:
            return
        self._connection.execute(
            text("SELECT pg_advisory_unlock(:key)"),
            {"key": self._key},
        )
        self._connection.commit()
        self._held = False


def _lock_key(name: str) -> int:
    digest = hashlib.sha256(name.encode()).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFFFFFFFFFFFFFF
