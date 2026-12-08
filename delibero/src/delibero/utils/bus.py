"""Read one visible pgmq message and mark it accepted.

The reader never archives or deletes a row. It does not claim a step and it
does not accept a message into an ingest run.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Protocol
from urllib.parse import urlparse

from sqlalchemy import Engine, text

from delibero.logging import get_logger
from delibero.utils.db import create_database_engine

logger = get_logger(__name__)

_DEFAULT_VISIBILITY_TIMEOUT_SECONDS = 30
_QUEUE_NAME = re.compile(r"[A-Za-z0-9_]{1,47}")
_READ_SQL = """
WITH candidate AS (
    SELECT msg_id
    FROM {table}
    WHERE vt <= clock_timestamp()
      AND (message->>'delibero_accepted') IS DISTINCT FROM 'true'
    ORDER BY msg_id
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
UPDATE {table} AS queued
SET vt = clock_timestamp() + (:vt * interval '1 second'),
    read_ct = read_ct + 1
FROM candidate
WHERE queued.msg_id = candidate.msg_id
RETURNING queued.msg_id, queued.message
"""
_MARK_SQL = """
UPDATE {table}
SET message = message || '{{"delibero_accepted": true}}'::jsonb
WHERE msg_id = :msg_id
"""
_FETCH_SQL = """
SELECT msg_id, message
FROM {table}
WHERE msg_id = :msg_id
"""
_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS {index}
ON {table} (msg_id)
WHERE (message->>'delibero_accepted') IS DISTINCT FROM 'true'
"""


class BusReader(Protocol):
    """Read at most one visible unaccepted message without archiving or deleting it."""

    def read_one(self) -> Mapping[str, object] | None:
        """Return one message mapping, or None when the queue has no visible message."""

    def fetch(self, bus_msg_id: int) -> Mapping[str, object] | None:
        """Return one stored message, including a row already marked accepted."""

    def mark_recorded(self, bus_msg_id: int) -> None:
        """Set ``delibero_accepted`` so a later read skips this message."""


class PgmqBusReader:
    """Read one unaccepted pgmq message and never archive it.

    ``pgmq.read`` cannot skip a missing ``delibero_accepted`` flag, so this reads
    ``pgmq.q_<queue>`` directly. The oldest visible row whose flag is not true
    is hidden for the visibility timeout. ``mark_recorded`` sets the flag and
    leaves the row for retention.
    """

    def __init__(
        self,
        *,
        bus_url: str,
        database_url: str,
        visibility_timeout_seconds: int = _DEFAULT_VISIBILITY_TIMEOUT_SECONDS,
    ) -> None:
        queue_name, engine_url = _parse_bus_url(bus_url, database_url)
        if _QUEUE_NAME.fullmatch(queue_name) is None:
            raise ValueError("DELIBERO_BUS_URL must name a pgmq queue")
        table = f"pgmq.q_{queue_name}"
        self._vt = visibility_timeout_seconds
        self._engine: Engine = create_database_engine(engine_url)
        self._read_sql = _READ_SQL.format(table=table)
        self._fetch_sql = _FETCH_SQL.format(table=table)
        self._mark_sql = _MARK_SQL.format(table=table)
        self._index_sql = _INDEX_SQL.format(table=table, index=f"q_{queue_name}_unaccepted")
        self._indexed = False

    def read_one(self) -> Mapping[str, object] | None:
        """Read the oldest visible message that is not marked accepted."""
        with self._engine.begin() as connection:
            if not self._indexed:
                connection.execute(text(self._index_sql))
            row = connection.execute(text(self._read_sql), {"vt": self._vt}).mappings().first()
        self._indexed = True
        if row is None:
            return None
        raw = row["message"]
        if not isinstance(raw, Mapping):
            return {"bus_msg_id": int(row["msg_id"]), "payload": None}
        message = dict(raw)
        message["bus_msg_id"] = int(row["msg_id"])
        return message

    def fetch(self, bus_msg_id: int) -> Mapping[str, object] | None:
        """Return one stored message, including a row already marked accepted."""
        with self._engine.begin() as connection:
            row = (
                connection.execute(text(self._fetch_sql), {"msg_id": bus_msg_id}).mappings().first()
            )
        if row is None:
            logger.debug("bus message missing", bus_msg_id=bus_msg_id)
            return None
        raw = row["message"]
        if not isinstance(raw, Mapping):
            return {"bus_msg_id": int(row["msg_id"]), "payload": None}
        message = dict(raw)
        message["bus_msg_id"] = int(row["msg_id"])
        logger.debug("bus message fetched", bus_msg_id=bus_msg_id)
        return message

    def mark_recorded(self, bus_msg_id: int) -> None:
        """Set ``delibero_accepted`` on one queue row without archiving it."""
        with self._engine.begin() as connection:
            result = connection.execute(text(self._mark_sql), {"msg_id": bus_msg_id})
        if int(result.rowcount or 0):
            logger.debug("bus message recorded", bus_msg_id=bus_msg_id)
        else:
            logger.debug("bus message missing", bus_msg_id=bus_msg_id)

    def close(self) -> None:
        """Dispose the bus engine."""
        self._engine.dispose()


def _parse_bus_url(bus_url: str, database_url: str) -> tuple[str, str]:
    parsed = urlparse(bus_url)
    if parsed.scheme == "pgmq":
        queue = (parsed.netloc or parsed.path.lstrip("/")).strip()
        if not queue:
            raise ValueError("DELIBERO_BUS_URL must name a pgmq queue")
        return queue, database_url
    queue = parsed.path.lstrip("/").split("/")[-1].strip() or "ceho"
    return queue, bus_url
